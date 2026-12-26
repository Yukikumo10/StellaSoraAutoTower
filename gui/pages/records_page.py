"""Records Archive, Personalization & Independent Delta Updater page.

Provides:
  1. Independent Delta Auto-Updater card (async QThread -> ``updater.client.UpdateManager``)
  2. Theme, anonymous telemetry (default OFF, zero PII), and custom local wallpaper settings
  3. Local Tower 8 run record scanner, rainbow filter, previewer, and clipboard summary export
"""

from __future__ import annotations

import re
import shutil
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from gui.contracts import LIGHT_TOKENS, ThemeTokens
from gui.widgets.charts import ThinProgressBar, ToggleSwitch

try:
    from gui.theme.stylesheet import apply_card_shadow
except Exception:  # pragma: no cover - standalone fallback

    def apply_card_shadow(widget: QWidget, tokens: ThemeTokens, *, subtle: bool = False) -> None:
        return None


try:
    from tools.version import APP_VERSION
except Exception:  # pragma: no cover - graceful standalone fallback
    APP_VERSION = "2.0.0"


_HEADER_LINE_RE = re.compile(
    r"^\[(?P<ts>\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\]\s*(?P<rest>.+)$"
)
_TEAM_RE = re.compile(r"队伍[:：]\s*(?P<team>[^|]+?)(?:\s*\((?P<elem>[^)]+)\))?\s*(?:\||$)")
_LV_RE = re.compile(r"Lv\.?\s*(?P<lv>\d+)", re.IGNORECASE)
_SCORE_RE = re.compile(r"(?P<score>\d{3,5})\s*分")
_GRABS_RE = re.compile(r"总抓\s*(?P<grabs>\d+)(?:\s*\((?P<split>\d+(?:/\d+)+)\))?")
_TREKKER_GRAB_RE = re.compile(r"^\s*(?!【)[^\n]{1,40}?\((?P<g>\d+)抓\)\s*[:：]", re.MULTILINE)
_POWER_RE = re.compile(r"战力指数\s*(?P<power>-?\d+(?:\.\d+)?)")
_POST_GAP_RE = re.compile(r"(?:改档后核心缺\s*|转后仍缺)(?P<gap>\d+)\s*级")
_UNOPENED_RE = re.compile(r"未开卡[:：]\s*(?P<unop>[^\n|]+)")
_CONC_EDIT_RE = re.compile(r"协奏总级数\s*(?P<before>\d+)\s*[→\-]+>?\s*(?P<after>\d+)")
_CONC_CALC_RE = re.compile(r"(?:底表核对|实测)\((?P<sum>\d+)级\)")
_SEPARATOR_RE = re.compile(r"^\s*={20,}\s*$", re.MULTILINE)
_MAX_SCAN_BYTES = 5 * 1024 * 1024  # 5 MiB guard per file


@dataclass
class RunRecordEntry:
    """Structured local Tower 8 settlement run record parsed from text archives."""

    entry_id: str
    timestamp: str
    team: str
    element: str
    level: int | None
    score: int | None
    grabs: int | None
    is_rainbow: bool
    title: str
    summary_line: str
    full_text: str
    source_path: str
    sort_key: float
    grab_split: str = ""
    power_score: float = 0.0
    core_gap_after_edit: int | None = None
    settlement_action: str = ""


def _parse_record_block(block: str, source: Path, idx: int, mtime: float) -> RunRecordEntry | None:
    cleaned = block.strip()
    if not cleaned or len(cleaned) < 12:
        return None

    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    if not lines:
        return None

    # Find header line carrying timestamp / score / team
    header_line = ""
    ts_str = ""
    for ln in lines[:4]:
        m = _HEADER_LINE_RE.match(ln)
        if m:
            ts_str = m.group("ts")
            header_line = m.group("rest")
            break
    if not header_line:
        header_line = lines[0]

    # Skip generic agent debug logs that aren't run records
    looks_like_record = (
        "完整纪录" in cleaned
        or "【潜能】" in cleaned
        or "【协奏】" in cleaned
        or "【音符】" in cleaned
        or bool(_SCORE_RE.search(header_line))
        or source.parent.name.lower() == "records"
    )
    if not looks_like_record:
        return None

    team = "未知编队"
    element = ""
    m_team = _TEAM_RE.search(cleaned)
    if m_team:
        team = m_team.group("team").strip()
        element = (m_team.group("elem") or "").strip()

    level: int | None = None
    m_lv = _LV_RE.search(header_line) or _LV_RE.search(cleaned)
    if m_lv:
        try:
            level = int(m_lv.group("lv"))
        except ValueError:
            level = None

    score: int | None = None
    m_sc = _SCORE_RE.search(header_line) or _SCORE_RE.search(cleaned)
    if m_sc:
        try:
            score = int(m_sc.group("score"))
        except ValueError:
            score = None

    grabs: int | None = None
    grab_split = ""
    m_gr = _GRABS_RE.search(header_line) or _GRABS_RE.search(cleaned)
    if m_gr:
        try:
            grabs = int(m_gr.group("grabs"))
        except ValueError:
            grabs = None
        grab_split = (m_gr.group("split") or "").strip()

    if not grab_split:
        tk_grabs = [m.group("g") for m in _TREKKER_GRAB_RE.finditer(cleaned)]
        if len(tk_grabs) >= 2:
            grab_split = "/".join(tk_grabs[:3])

    core_gap_after_edit: int | None = None
    m_gap = _POST_GAP_RE.search(cleaned)
    if m_gap:
        try:
            core_gap_after_edit = int(m_gap.group("gap"))
        except ValueError:
            core_gap_after_edit = None

    settlement_action = ""
    if "已自动销毁" in cleaned:
        settlement_action = "decomposed"
    elif "★偏好" in cleaned:
        settlement_action = "favorite"
    elif "自动解锁" in cleaned or "| 已解锁" in header_line:
        settlement_action = "unlocked"

    power_score = 0.0
    m_pow = _POWER_RE.search(cleaned)
    if m_pow:
        try:
            power_score = round(float(m_pow.group("power")), 2)
        except ValueError:
            power_score = 0.0
    else:
        # Backwards-compatible post-edit power estimate for historical logs
        est = 100.0
        if core_gap_after_edit is not None:
            est -= float(core_gap_after_edit) * 1.65
        m_unop = _UNOPENED_RE.search(cleaned)
        if m_unop:
            unop_raw = m_unop.group("unop").strip()
            if unop_raw and unop_raw != "无":
                unop_cnt = len([x for x in re.split(r"[、,，/]+", unop_raw) if x.strip()])
                est -= float(unop_cnt) * 6.50
        h_before = 0
        h_after = 0
        m_ce = _CONC_EDIT_RE.search(cleaned)
        if m_ce:
            h_before = int(m_ce.group("before"))
            h_after = int(m_ce.group("after"))
        else:
            m_cc = _CONC_CALC_RE.search(cleaned)
            if m_cc:
                h_before = h_after = int(m_cc.group("sum"))
        if h_after > 0:
            est += (float(h_after) - 15.0) * 0.65
        ed_sc = (score or 0) + max(0, h_after - h_before) * 120
        if ed_sc >= 9000:
            est += (float(ed_sc - 9000) / 1000.0) * 0.45
        elif ed_sc >= 7080:
            est -= 3.05
        elif ed_sc > 0:
            est -= 8.30
        if grabs is not None and core_gap_after_edit == 0:
            est += max(0.0, float(grabs - 75)) * 0.15
        power_score = round(est, 2)

    is_rainbow = bool((level is not None and level >= 31) or (score is not None and score >= 9000))

    if not ts_str:
        ts_str = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S")

    try:
        sort_key = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S").timestamp()
    except Exception:
        sort_key = mtime + idx * 0.001

    lv_txt = f"Lv.{level}" if level is not None else "Lv.?"
    sc_txt = f"{score}分" if score is not None else "分数未知"
    grab_txt = (
        f"{grabs}抓({grab_split})"
        if (grabs is not None and grab_split)
        else (f"{grabs}抓" if grabs is not None else "")
    )
    head_metrics = " · ".join([p for p in (lv_txt, sc_txt, grab_txt) if p])
    star_prefix = "✦ " if is_rainbow else ""
    act_suffix = (
        " ★偏好"
        if settlement_action == "favorite"
        else (
            " [已销毁]"
            if settlement_action == "decomposed"
            else (" · 已解锁" if settlement_action == "unlocked" else "")
        )
    )
    title = f"{star_prefix}{head_metrics} | {team}{act_suffix}"
    meta_parts = [ts_str[:16]]
    if element:
        meta_parts.append(f"{element}队")
    if core_gap_after_edit is not None:
        meta_parts.append("满核" if core_gap_after_edit == 0 else f"缺{core_gap_after_edit}核")
    if power_score > 0.0:
        meta_parts.append(f"战力 {power_score:.1f}")
    meta_parts.append(source.name)
    summary_line = " · ".join(meta_parts)

    return RunRecordEntry(
        entry_id=f"{source.name}#{idx}",
        timestamp=ts_str,
        team=team,
        element=element,
        level=level,
        score=score,
        grabs=grabs,
        is_rainbow=is_rainbow,
        title=title,
        summary_line=summary_line,
        full_text=cleaned,
        source_path=str(source),
        sort_key=sort_key,
        grab_split=grab_split,
        power_score=power_score,
        core_gap_after_edit=core_gap_after_edit,
        settlement_action=settlement_action,
    )


def scan_local_records(project_root: Path | str, *, max_entries: int = 200) -> list[RunRecordEntry]:
    """Scan ``logs/auto_tower_ex/``, ``user_data/records/``, and ``logs/`` for Tower 8 settlement text records."""
    root = Path(project_root)
    candidate_files: list[Path] = []
    seen_paths: set[Path] = set()

    scan_dirs = [
        root / "logs" / "auto_tower_ex",
        root / "user_data" / "records",
        root / "logs" / "records",
        root / "logs",
    ]
    for folder in scan_dirs:
        if not folder.is_dir():
            continue
        is_top_logs = folder == (root / "logs")
        iterator = folder.iterdir() if is_top_logs else folder.rglob("*")
        for p in iterator:
            if not p.is_file():
                continue
            if p.suffix.lower() not in (".txt", ".md", ".log"):
                continue
            try:
                resolved = p.resolve()
                if resolved in seen_paths:
                    continue
                if p.stat().st_size > _MAX_SCAN_BYTES:
                    continue
                seen_paths.add(resolved)
                candidate_files.append(p)
            except OSError:
                continue

    entries: list[RunRecordEntry] = []
    for path in candidate_files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if not text.strip():
            continue

        blocks = [b for b in _SEPARATOR_RE.split(text) if b.strip()]
        if not blocks:
            blocks = [text]

        for idx, block in enumerate(blocks):
            parsed = _parse_record_block(block, path, idx, mtime)
            if parsed is not None:
                entries.append(parsed)

    entries.sort(key=lambda e: e.sort_key, reverse=True)
    return entries[:max_entries]


class _UpdaterWorkerThread(QThread):
    """Background worker executing UpdateManager calls without blocking the Qt UI."""

    progress_signal = Signal(int, int, str)
    finished_signal = Signal(str, object)
    error_signal = Signal(str, str)

    def __init__(
        self,
        manager: Any,
        action: str,
        *,
        manifest: Any = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._manager = manager
        self._action = action
        self._manifest = manifest

    def run(self) -> None:
        def _cb(done: int, total: int, msg: str) -> None:
            self.progress_signal.emit(int(done), int(total), str(msg))

        try:
            if self._action == "check":
                self.progress_signal.emit(1, 3, "正在检查更新...")
                res = self._manager.check_for_updates(timeout=8.0)
                self.finished_signal.emit("check", res)
            elif self._action == "apply":
                manifest = self._manifest
                if manifest is None:
                    self.progress_signal.emit(1, 5, "正在获取更新信息...")
                    chk = self._manager.check_for_updates(timeout=8.0)
                    if not getattr(chk, "ok", False):
                        self.finished_signal.emit("check", chk)
                        return
                    if not getattr(chk, "update_available", False) or getattr(chk, "manifest", None) is None:
                        self.finished_signal.emit("check", chk)
                        return
                    manifest = chk.manifest
                res = self._manager.download_and_apply_delta(
                    manifest,
                    progress_cb=_cb,
                    timeout=25.0,
                )
                self.finished_signal.emit("apply", res)
            elif self._action == "catalog":
                res = self._manager.update_catalog_only(progress_cb=_cb)
                self.finished_signal.emit("catalog", res)
            else:
                self.error_signal.emit(self._action, f"未知更新动作: {self._action}")
        except Exception as exc:
            self.error_signal.emit(self._action, str(exc))


class RecordsPage(QWidget):
    """Records Archive, Personalization & Independent Delta Updater page."""

    theme_changed = Signal(str)
    wallpaper_changed = Signal(str)
    update_available_signal = Signal(str, float)  # remote_version, delta_size_kb
    auto_update_applied_signal = Signal(str)  # new_version

    def __init__(
        self,
        settings_store: Any = None,
        tokens: ThemeTokens = LIGHT_TOKENS,
        parent: QWidget | None = None,
        *,
        project_root: Path | None = None,
        update_manager: Any = None,
        is_live_run_active_cb: Any = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings_store
        self._tokens: ThemeTokens = tokens
        self._root = (
            Path(project_root).resolve()
            if project_root is not None
            else (
                Path(getattr(settings_store, "project_root")).resolve()
                if settings_store is not None and getattr(settings_store, "project_root", None)
                else Path(__file__).resolve().parents[2]
            )
        )
        self._update_manager = update_manager
        self._is_live_run_active_cb = is_live_run_active_cb
        self._updater_thread: _UpdaterWorkerThread | None = None
        self._pending_manifest: Any = None
        self._auto_triggered_check: bool = False
        self._auto_triggered_apply: bool = False
        self._pending_auto_apply: bool = False
        self._all_records: list[RunRecordEntry] = []
        self._filtered_records: list[RunRecordEntry] = []
        self._cleared_before: float = 0.0
        self._hidden_records_count: int = 0
        self._cards: list[QFrame] = []
        self._syncing_controls: bool = False

        self._build_ui()
        self._sync_from_settings()
        self.refresh_records()
        self.apply_theme(self._tokens)

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)

        viewport = QWidget()
        viewport.setObjectName("TransparentContainer")
        scroll.setWidget(viewport)

        root_layout = QVBoxLayout(viewport)
        root_layout.setContentsMargins(18, 10, 18, 14)
        root_layout.setSpacing(11)

        # Page header
        head_row = QHBoxLayout()
        head_row.setContentsMargins(0, 0, 0, 0)
        title_lbl = QLabel("纪录与更新", viewport)
        title_lbl.setObjectName("PageTitle")
        head_row.addWidget(title_lbl)
        head_row.addStretch(1)
        root_layout.addLayout(head_row)

        # ---- Card 1: Updater ----
        self.updater_card = QFrame(viewport)
        self.updater_card.setObjectName("Card")
        self._cards.append(self.updater_card)
        upd_layout = QVBoxLayout(self.updater_card)
        upd_layout.setContentsMargins(16, 11, 16, 11)
        upd_layout.setSpacing(8)

        upd_top = QHBoxLayout()
        upd_top.setSpacing(8)
        upd_title = QLabel("更新", self.updater_card)
        upd_title.setObjectName("CardTitle")
        upd_top.addWidget(upd_title)

        self.version_badge = QLabel(f"v{self._current_version_str()}", self.updater_card)
        self.version_badge.setObjectName("BadgeGold")
        upd_top.addWidget(self.version_badge)

        upd_top.addStretch(1)

        self.sha_badge = QLabel("未检查", self.updater_card)
        self.sha_badge.setObjectName("BadgeMuted")
        upd_top.addWidget(self.sha_badge)
        upd_layout.addLayout(upd_top)

        self.upd_status_lbl = QLabel(
            f"当前版本 v{self._current_version_str()} · 通过 GitHub 检查更新，保留本地配置与纪录。",
            self.updater_card,
        )
        self.upd_status_lbl.setObjectName("MutedLabel")
        self.upd_status_lbl.setWordWrap(True)
        upd_layout.addWidget(self.upd_status_lbl)

        upd_actions = QHBoxLayout()
        upd_actions.setSpacing(10)

        self.check_upd_btn = QPushButton("检查更新", self.updater_card)
        self.check_upd_btn.setObjectName("SecondaryButton")
        self.check_upd_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.check_upd_btn.clicked.connect(lambda: self.check_for_updates(auto_triggered=False))
        upd_actions.addWidget(self.check_upd_btn)

        self.apply_upd_btn = QPushButton("立即更新", self.updater_card)
        self.apply_upd_btn.setObjectName("PrimaryButton")
        self.apply_upd_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.apply_upd_btn.clicked.connect(lambda: self.apply_delta_update(auto_triggered=False))
        upd_actions.addWidget(self.apply_upd_btn)

        self.catalog_upd_btn = QPushButton("更新卡池数据", self.updater_card)
        self.catalog_upd_btn.setObjectName("SecondaryButton")
        self.catalog_upd_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.catalog_upd_btn.clicked.connect(self.update_catalog_only)
        upd_actions.addWidget(self.catalog_upd_btn)

        upd_actions.addStretch(1)

        self.upd_progress = ThinProgressBar(tokens=self._tokens, bar_height=7, parent=self.updater_card)
        self.upd_progress.setFixedWidth(180)
        self.upd_progress.setRange(0, 100)
        self.upd_progress.setValue(0)
        upd_actions.addWidget(self.upd_progress, 0, Qt.AlignmentFlag.AlignVCenter)

        upd_layout.addLayout(upd_actions)

        upd_div = QFrame(self.updater_card)
        upd_div.setObjectName("HairlineDivider")
        upd_layout.addWidget(upd_div)

        # Auto-check & auto-install toggles row
        auto_upd_row = QHBoxLayout()
        auto_upd_row.setSpacing(18)

        self.auto_check_switch = ToggleSwitch(checked=True, tokens=self._tokens, parent=self.updater_card)
        self.auto_check_switch.toggled.connect(self._on_auto_check_toggled)
        auto_check_lbl = QLabel("启动时自动检查更新", self.updater_card)
        auto_check_lbl.setToolTip("打开软件时在后台检查新版本")
        auto_upd_row.addWidget(self.auto_check_switch, 0, Qt.AlignmentFlag.AlignVCenter)
        auto_upd_row.addWidget(auto_check_lbl)

        self.auto_install_switch = ToggleSwitch(checked=False, tokens=self._tokens, parent=self.updater_card)
        self.auto_install_switch.toggled.connect(self._on_auto_install_toggled)
        auto_install_lbl = QLabel("自动更新", self.updater_card)
        auto_install_lbl.setToolTip(
            "发现兼容的新版本时在空闲状态自动下载安装，重启后生效"
        )
        auto_upd_row.addWidget(self.auto_install_switch, 0, Qt.AlignmentFlag.AlignVCenter)
        auto_upd_row.addWidget(auto_install_lbl)

        auto_upd_row.addStretch(1)
        upd_layout.addLayout(auto_upd_row)

        # Optional GitHub Token input row
        token_row = QHBoxLayout()
        token_row.setSpacing(8)

        token_lbl = QLabel("GitHub Token", self.updater_card)
        token_lbl.setObjectName("MutedLabel")
        token_lbl.setToolTip("选填，用于提高 GitHub 请求限额，不会发送给第三方")
        token_row.addWidget(token_lbl)

        self.github_token_edit = QLineEdit(self.updater_card)
        self.github_token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.github_token_edit.setPlaceholderText("选填，提高 GitHub 接口限额，仅保存在本地")
        self.github_token_edit.textChanged.connect(self._on_github_token_changed)
        token_row.addWidget(self.github_token_edit, 1)

        self.toggle_token_vis_btn = QPushButton("显示", self.updater_card)
        self.toggle_token_vis_btn.setObjectName("GhostButton")
        self.toggle_token_vis_btn.setCheckable(True)
        self.toggle_token_vis_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_token_vis_btn.setFixedHeight(30)
        self.toggle_token_vis_btn.toggled.connect(self._on_toggle_token_visibility)
        token_row.addWidget(self.toggle_token_vis_btn)

        self.clear_token_btn = QPushButton("清空", self.updater_card)
        self.clear_token_btn.setObjectName("GhostButton")
        self.clear_token_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_token_btn.setFixedHeight(30)
        self.clear_token_btn.clicked.connect(self.github_token_edit.clear)
        token_row.addWidget(self.clear_token_btn)

        upd_layout.addLayout(token_row)
        root_layout.addWidget(self.updater_card)

        # ---- Card 2: Settings ----
        self.prefs_card = QFrame(viewport)
        self.prefs_card.setObjectName("Card")
        self._cards.append(self.prefs_card)
        prefs_layout = QVBoxLayout(self.prefs_card)
        prefs_layout.setContentsMargins(16, 11, 16, 11)
        prefs_layout.setSpacing(7)

        prefs_title = QLabel("设置", self.prefs_card)
        prefs_title.setObjectName("CardTitle")
        prefs_layout.addWidget(prefs_title)

        # Theme switcher row
        theme_row = QHBoxLayout()
        theme_row.setSpacing(10)
        theme_info = QVBoxLayout()
        theme_info.setSpacing(2)
        theme_info.addWidget(QLabel("外观主题", self.prefs_card))
        theme_sub = QLabel("切换浅色或深色界面", self.prefs_card)
        theme_sub.setObjectName("SmallMutedLabel")
        theme_info.addWidget(theme_sub)
        theme_row.addLayout(theme_info, 1)

        self.light_theme_btn = QPushButton("浅色", self.prefs_card)
        self.light_theme_btn.setObjectName("ChipButton")
        self.light_theme_btn.setCheckable(True)
        self.light_theme_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.light_theme_btn.clicked.connect(lambda: self._select_theme("light"))
        theme_row.addWidget(self.light_theme_btn)

        self.dark_theme_btn = QPushButton("深色", self.prefs_card)
        self.dark_theme_btn.setObjectName("ChipButton")
        self.dark_theme_btn.setCheckable(True)
        self.dark_theme_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.dark_theme_btn.clicked.connect(lambda: self._select_theme("dark"))
        theme_row.addWidget(self.dark_theme_btn)
        prefs_layout.addLayout(theme_row)

        div1 = QFrame(self.prefs_card)
        div1.setObjectName("HairlineDivider")
        prefs_layout.addWidget(div1)

        # Anonymous Telemetry row (default OFF, zero PII)
        tele_row = QHBoxLayout()
        tele_row.setSpacing(10)
        tele_info = QVBoxLayout()
        tele_info.setSpacing(2)
        tele_info.addWidget(QLabel("匿名统计", self.prefs_card))
        tele_sub = QLabel(
            "默认关闭，不收集账号、UID 或本地路径",
            self.prefs_card,
        )
        tele_sub.setObjectName("SmallMutedLabel")
        tele_info.addWidget(tele_sub)
        tele_row.addLayout(tele_info, 1)

        self.telemetry_switch = ToggleSwitch(checked=False, tokens=self._tokens, parent=self.prefs_card)
        self.telemetry_switch.toggled.connect(self._on_telemetry_toggled)
        tele_row.addWidget(self.telemetry_switch, 0, Qt.AlignmentFlag.AlignVCenter)
        prefs_layout.addLayout(tele_row)

        div2 = QFrame(self.prefs_card)
        div2.setObjectName("HairlineDivider")
        prefs_layout.addWidget(div2)

        # Optional custom local wallpaper picker
        wp_row = QHBoxLayout()
        wp_row.setSpacing(10)
        wp_info = QVBoxLayout()
        wp_info.setSpacing(2)
        wp_info.addWidget(QLabel("背景壁纸", self.prefs_card))
        self.wallpaper_status_lbl = QLabel("未设置", self.prefs_card)
        self.wallpaper_status_lbl.setObjectName("SmallMutedLabel")
        wp_info.addWidget(self.wallpaper_status_lbl)
        wp_row.addLayout(wp_info, 1)

        self.pick_wp_btn = QPushButton("选择图片", self.prefs_card)
        self.pick_wp_btn.setObjectName("SecondaryButton")
        self.pick_wp_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pick_wp_btn.setFixedHeight(32)
        self.pick_wp_btn.clicked.connect(self._on_pick_wallpaper_clicked)
        wp_row.addWidget(self.pick_wp_btn)

        self.clear_wp_btn = QPushButton("清除", self.prefs_card)
        self.clear_wp_btn.setObjectName("GhostButton")
        self.clear_wp_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_wp_btn.setFixedHeight(32)
        self.clear_wp_btn.clicked.connect(self.clear_wallpaper)
        wp_row.addWidget(self.clear_wp_btn)
        prefs_layout.addLayout(wp_row)

        root_layout.addWidget(self.prefs_card)

        # ---- Card 3: Local Run Records Archive ----
        self.archive_card = QFrame(viewport)
        self.archive_card.setObjectName("Card")
        self._cards.append(self.archive_card)
        arc_layout = QVBoxLayout(self.archive_card)
        arc_layout.setContentsMargins(16, 11, 16, 11)
        arc_layout.setSpacing(8)

        arc_head = QHBoxLayout()
        arc_head.setSpacing(6)
        arc_title = QLabel("通关纪录", self.archive_card)
        arc_title.setObjectName("CardTitle")
        arc_head.addWidget(arc_title, 0, Qt.AlignmentFlag.AlignVCenter)

        self.record_count_badge = QLabel("共 0 条", self.archive_card)
        self.record_count_badge.setObjectName("BadgeMuted")
        arc_head.addWidget(self.record_count_badge, 0, Qt.AlignmentFlag.AlignVCenter)

        arc_head.addStretch(1)

        self.search_input = QLineEdit(self.archive_card)
        self.search_input.setObjectName("CompactSearchInput")
        self.search_input.setPlaceholderText("搜索角色、元素、秘纹或分数...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setFixedSize(190, 30)
        self.search_input.textChanged.connect(self._apply_record_filters)
        arc_head.addWidget(self.search_input, 0, Qt.AlignmentFlag.AlignVCenter)

        self.sort_by_power_btn = QPushButton("按战力排", self.archive_card)
        self.sort_by_power_btn.setToolTip("按改档后预估综合战力从高到低排序（留存档优先排在已销毁档之前）")
        self.sort_by_power_btn.setObjectName("ChipButton")
        self.sort_by_power_btn.setCheckable(True)
        self.sort_by_power_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sort_by_power_btn.setFixedHeight(30)
        self.sort_by_power_btn.toggled.connect(self._apply_record_filters)
        arc_head.addWidget(self.sort_by_power_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.rainbow_only_btn = QPushButton("仅看彩评", self.archive_card)
        self.rainbow_only_btn.setToolTip("仅显示 Lv.31 / 9000 分以上纪录")
        self.rainbow_only_btn.setObjectName("ChipButton")
        self.rainbow_only_btn.setCheckable(True)
        self.rainbow_only_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rainbow_only_btn.setFixedHeight(30)
        self.rainbow_only_btn.toggled.connect(self._apply_record_filters)
        arc_head.addWidget(self.rainbow_only_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.refresh_records_btn = QPushButton("刷新", self.archive_card)
        self.refresh_records_btn.setObjectName("ChipButton")
        self.refresh_records_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_records_btn.setFixedHeight(30)
        self.refresh_records_btn.clicked.connect(self.refresh_records)
        arc_head.addWidget(self.refresh_records_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.clear_records_btn = QPushButton("清空", self.archive_card)
        self.clear_records_btn.setObjectName("ChipButton")
        self.clear_records_btn.setToolTip("仅清空前台显示，不动本地日志文件")
        self.clear_records_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_records_btn.setFixedHeight(30)
        self.clear_records_btn.clicked.connect(self.clear_records_view)
        arc_head.addWidget(self.clear_records_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.restore_records_btn = QPushButton("恢复全部", self.archive_card)
        self.restore_records_btn.setObjectName("ChipButton")
        self.restore_records_btn.setToolTip("重新显示清空前的历史纪录")
        self.restore_records_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.restore_records_btn.setFixedHeight(30)
        self.restore_records_btn.clicked.connect(self.restore_all_records)
        self.restore_records_btn.setVisible(False)
        arc_head.addWidget(self.restore_records_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        arc_layout.addLayout(arc_head)

        # Split view: Record list (left) + full preview & copy (right)
        split_row = QHBoxLayout()
        split_row.setSpacing(12)

        self.record_list = QListWidget(self.archive_card)
        self.record_list.setObjectName("RecordArchiveList")
        self.record_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.record_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.record_list.setMinimumHeight(170)
        self.record_list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.record_list.currentRowChanged.connect(self._on_record_selected)
        split_row.addWidget(self.record_list, 42)

        preview_col = QVBoxLayout()
        preview_col.setContentsMargins(0, 0, 0, 0)
        preview_col.setSpacing(6)

        preview_head = QHBoxLayout()
        self.preview_title_lbl = QLabel("选择左侧纪录查看详情", self.archive_card)
        self.preview_title_lbl.setObjectName("MutedLabel")
        self.preview_title_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        preview_head.addWidget(self.preview_title_lbl, 1)

        self.copy_summary_btn = QPushButton("复制摘要", self.archive_card)
        self.copy_summary_btn.setObjectName("ChipButton")
        self.copy_summary_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_summary_btn.setFixedHeight(28)
        self.copy_summary_btn.setEnabled(False)
        self.copy_summary_btn.clicked.connect(self.copy_selected_summary)
        preview_head.addWidget(self.copy_summary_btn)

        preview_col.addLayout(preview_head)

        self.record_preview = QPlainTextEdit(self.archive_card)
        self.record_preview.setObjectName("LogViewer")
        self.record_preview.setReadOnly(True)
        self.record_preview.setMinimumHeight(140)
        preview_col.addWidget(self.record_preview, 1)

        split_row.addLayout(preview_col, 58)
        arc_layout.addLayout(split_row, 1)
        root_layout.addWidget(self.archive_card, 1)

    # ------------------------------------------------------------------
    # Public Contract & Helper Methods
    # ------------------------------------------------------------------

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        for card in self._cards:
            apply_card_shadow(card, tokens, subtle=True)
        self.upd_progress.apply_theme(tokens)
        self.auto_check_switch.apply_theme(tokens)
        self.auto_install_switch.apply_theme(tokens)
        self.telemetry_switch.apply_theme(tokens)

        self._syncing_controls = True
        try:
            self.light_theme_btn.setChecked(not tokens.is_dark)
            self.dark_theme_btn.setChecked(tokens.is_dark)
        finally:
            self._syncing_controls = False

        sel_bg = tokens.accent_bg if tokens.is_dark else tokens.gold_bg
        hover_bg = "#33405A" if tokens.is_dark else "#F1F5F9"
        self.record_list.setStyleSheet(
            f"QListWidget#RecordArchiveList {{"
            f"  background-color: {tokens.card_alt_bg};"
            f"  border: 1px solid {tokens.border};"
            f"  border-radius: 10px;"
            f"  padding: 4px;"
            f"  color: {tokens.text};"
            f"  font-size: 12px;"
            f"}}"
            f"QListWidget#RecordArchiveList::item {{"
            f"  padding: 7px 10px;"
            f"  border-radius: 7px;"
            f"  margin: 1px 0px;"
            f"}}"
            f"QListWidget#RecordArchiveList::item:hover {{"
            f"  background-color: {hover_bg};"
            f"}}"
            f"QListWidget#RecordArchiveList::item:selected {{"
            f"  background-color: {sel_bg};"
            f"  color: {tokens.text};"
            f"  border: 1px solid {tokens.primary};"
            f"}}"
        )
        self._refresh_record_list_colors()

    def _refresh_record_list_colors(self) -> None:
        for idx, entry in enumerate(self._filtered_records):
            item = self.record_list.item(idx)
            if item is None:
                continue
            if entry.settlement_action == "decomposed":
                item.setForeground(QColor(self._tokens.text_muted))
            elif entry.is_rainbow:
                item.setForeground(QColor(self._tokens.gold))
            else:
                item.setForeground(QColor(self._tokens.text))

    def _current_version_str(self) -> str:
        mgr = self._get_update_manager(create=False)
        if mgr is not None and getattr(mgr, "current_version", None):
            return str(mgr.current_version)
        return str(APP_VERSION)

    def _get_update_manager(self, *, create: bool = True) -> Any:
        token = self.github_token_edit.text().strip() if hasattr(self, "github_token_edit") else ""
        if not token and self._settings is not None:
            token = str(self._settings.get("github_token", "") or "").strip()

        if self._update_manager is not None:
            if hasattr(self._update_manager, "set_github_token"):
                try:
                    self._update_manager.set_github_token(token)
                except Exception:
                    pass
            return self._update_manager
        if not create:
            return None
        try:
            from updater.client import UpdateManager

            self._update_manager = UpdateManager(
                app_root=self._root,
                current_version=APP_VERSION,
                github_token=token,
            )
            return self._update_manager
        except Exception:
            return None

    def _sync_from_settings(self) -> None:
        self._syncing_controls = True
        try:
            tele = False
            wp_path = ""
            theme_name = self._tokens.name
            auto_chk = True
            auto_inst = False
            gh_token = ""
            cleared_before = 0.0
            if self._settings is not None:
                tele = bool(self._settings.get("enable_telemetry", False))
                wp_path = str(self._settings.get("optional_wallpaper_path", "") or "")
                theme_name = str(self._settings.get("theme", self._tokens.name) or self._tokens.name)
                auto_chk = bool(self._settings.get("auto_check_update", True))
                auto_inst = bool(self._settings.get("auto_install_update", False))
                gh_token = str(self._settings.get("github_token", "") or "").strip()
                try:
                    cleared_before = max(0.0, float(self._settings.get("records_cleared_before", 0.0) or 0.0))
                except (TypeError, ValueError):
                    cleared_before = 0.0
            self._cleared_before = cleared_before
            self.restore_records_btn.setVisible(cleared_before > 0.0)
            self.telemetry_switch.setChecked(tele)
            self.auto_check_switch.setChecked(auto_chk)
            self.auto_install_switch.setChecked(auto_inst)
            self.github_token_edit.setText(gh_token)
            self.clear_token_btn.setEnabled(bool(gh_token))
            self.light_theme_btn.setChecked(theme_name != "dark")
            self.dark_theme_btn.setChecked(theme_name == "dark")
            self._update_wallpaper_label(wp_path)
        finally:
            self._syncing_controls = False

    def _update_wallpaper_label(self, raw_path: str) -> None:
        cleaned = str(raw_path or "").strip()
        if cleaned:
            name = Path(cleaned).name
            self.wallpaper_status_lbl.setText(f"已设置：{name}")
            self.clear_wp_btn.setEnabled(True)
        else:
            self.wallpaper_status_lbl.setText("未设置")
            self.clear_wp_btn.setEnabled(False)

    # ------------------------------------------------------------------
    # Personalization Handlers
    # ------------------------------------------------------------------

    def _select_theme(self, theme_name: str) -> None:
        if self._syncing_controls:
            return
        norm = "dark" if str(theme_name).lower() == "dark" else "light"
        self._syncing_controls = True
        try:
            self.light_theme_btn.setChecked(norm == "light")
            self.dark_theme_btn.setChecked(norm == "dark")
        finally:
            self._syncing_controls = False
        if self._settings is not None:
            try:
                self._settings.set("theme", norm)
            except Exception:
                pass
        self.theme_changed.emit(norm)

    def _on_telemetry_toggled(self, checked: bool) -> None:
        if self._syncing_controls:
            return
        if self._settings is not None:
            try:
                self._settings.set("enable_telemetry", bool(checked))
            except Exception:
                pass

    def set_wallpaper_from_path(self, src_path: Path | str) -> str:
        """Copy chosen image into gitignored ``user_data/wallpaper/`` and emit signal."""
        src = Path(src_path)
        if not src.is_file():
            raise FileNotFoundError(f"Wallpaper image not found: {src}")
        wp_dir = self._root / "user_data" / "wallpaper"
        wp_dir.mkdir(parents=True, exist_ok=True)
        safe_name = re.sub(r"[^\w.\-]", "_", src.name) or "wallpaper.png"
        dest = wp_dir / safe_name
        if src.resolve() != dest.resolve():
            shutil.copy2(src, dest)
        rel_str = f"user_data/wallpaper/{safe_name}"
        if self._settings is not None:
            try:
                self._settings.set("optional_wallpaper_path", rel_str)
            except Exception:
                pass
        self._update_wallpaper_label(rel_str)
        self.wallpaper_changed.emit(str(dest))
        return str(dest)

    def clear_wallpaper(self) -> None:
        if self._settings is not None:
            try:
                self._settings.set("optional_wallpaper_path", "")
            except Exception:
                pass
        self._update_wallpaper_label("")
        self.wallpaper_changed.emit("")

    def _on_pick_wallpaper_clicked(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "选择背景壁纸图片",
            str(self._root),
            "图片文件 (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if not selected:
            return
        try:
            self.set_wallpaper_from_path(selected)
        except Exception as exc:
            self.wallpaper_status_lbl.setText(f"加载壁纸失败：{exc}")

    # ------------------------------------------------------------------
    # Independent Delta Auto-Updater Actions
    # ------------------------------------------------------------------

    def _set_updater_busy(self, busy: bool) -> None:
        self.check_upd_btn.setEnabled(not busy)
        self.apply_upd_btn.setEnabled(not busy)
        self.catalog_upd_btn.setEnabled(not busy)

    def _set_badge(self, label: QLabel, text: str, obj_name: str) -> None:
        label.setText(text)
        if label.objectName() != obj_name:
            label.setObjectName(obj_name)
            label.style().unpolish(label)
            label.style().polish(label)

    def _on_auto_check_toggled(self, checked: bool) -> None:
        if self._syncing_controls:
            return
        self._syncing_controls = True
        try:
            if not checked and self.auto_install_switch.isChecked():
                self.auto_install_switch.setChecked(False)
        finally:
            self._syncing_controls = False
        if self._settings is not None:
            try:
                if not checked:
                    self._settings.update({"auto_check_update": False, "auto_install_update": False})
                else:
                    self._settings.set("auto_check_update", True)
            except Exception:
                pass

    def _on_auto_install_toggled(self, checked: bool) -> None:
        if self._syncing_controls:
            return
        self._syncing_controls = True
        try:
            if checked and not self.auto_check_switch.isChecked():
                self.auto_check_switch.setChecked(True)
        finally:
            self._syncing_controls = False
        if self._settings is not None:
            try:
                if checked:
                    self._settings.update({"auto_check_update": True, "auto_install_update": True})
                else:
                    self._settings.set("auto_install_update", False)
            except Exception:
                pass

    def _on_github_token_changed(self, text: str) -> None:
        cleaned = text.strip()
        self.clear_token_btn.setEnabled(bool(cleaned))
        if self._syncing_controls:
            return
        if self._settings is not None:
            try:
                self._settings.set("github_token", cleaned)
            except Exception:
                pass
        if self._update_manager is not None and hasattr(self._update_manager, "set_github_token"):
            try:
                self._update_manager.set_github_token(cleaned)
            except Exception:
                pass

    def _on_toggle_token_visibility(self, visible: bool) -> None:
        self.github_token_edit.setEchoMode(
            QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password
        )
        self.toggle_token_vis_btn.setText("隐藏" if visible else "显示")

    def _is_live_run_active(self) -> bool:
        if callable(self._is_live_run_active_cb):
            try:
                return bool(self._is_live_run_active_cb())
            except Exception:
                return False
        return False

    def _launch_updater_action(self, action: str, *, manifest: Any = None) -> bool:
        if self._updater_thread is not None and self._updater_thread.isRunning():
            return False
        mgr = self._get_update_manager(create=True)
        if mgr is None:
            self.upd_status_lbl.setText("更新模块不可用")
            self._set_badge(self.sha_badge, "不可用", "BadgeMuted")
            return False

        self._set_updater_busy(True)
        self.upd_progress.setRange(0, 100)
        self.upd_progress.setValue(8)

        thread = _UpdaterWorkerThread(mgr, action, manifest=manifest, parent=self)
        thread.progress_signal.connect(self._on_updater_progress)
        thread.finished_signal.connect(self._on_updater_finished)
        thread.error_signal.connect(self._on_updater_error)
        thread.finished.connect(self._on_updater_thread_cleanup)
        self._updater_thread = thread
        thread.start()
        return True

    def check_for_updates(self, *, auto_triggered: bool = False) -> bool:
        self._auto_triggered_check = bool(auto_triggered)
        self.upd_status_lbl.setText("正在检查更新...")
        return self._launch_updater_action("check")

    def apply_delta_update(self, *, auto_triggered: bool = False) -> bool:
        self._auto_triggered_apply = bool(auto_triggered)
        self.upd_status_lbl.setText(
            "正在自动更新..." if auto_triggered else "正在准备更新..."
        )
        return self._launch_updater_action("apply", manifest=self._pending_manifest)

    def update_catalog_only(self) -> bool:
        self.upd_status_lbl.setText("正在更新卡池数据...")
        return self._launch_updater_action("catalog")

    def wait_for_updater(self, timeout_ms: int = 1500) -> bool:
        thread = self._updater_thread
        if thread is None:
            return True
        try:
            if thread.isRunning():
                return thread.wait(max(0, int(timeout_ms)))
        except RuntimeError:
            return True
        return True

    def _on_updater_progress(self, done: int, total: int, msg: str) -> None:
        tot = max(1, int(total))
        self.upd_progress.setRange(0, tot)
        self.upd_progress.setValue(min(tot, max(0, int(done))))
        if msg:
            self.upd_status_lbl.setText(msg)

    def _on_updater_finished(self, action: str, result: Any) -> None:
        self._set_updater_busy(False)
        if action == "check":
            was_auto = self._auto_triggered_check
            self._auto_triggered_check = False
            ok = bool(getattr(result, "ok", False))
            if not ok:
                self.upd_progress.setValue(0)
                err_txt = str(getattr(result, "error", "网络异常") or "网络异常")
                self.upd_status_lbl.setText(f"检查更新失败：{err_txt}")
                self._set_badge(self.sha_badge, "检查失败", "BadgeDanger")
                return

            self.upd_progress.setRange(0, 100)
            self.upd_progress.setValue(100)

            if getattr(result, "update_available", False):
                self._pending_manifest = getattr(result, "manifest", None)
                remote_v = str(getattr(result, "remote_version", ""))
                size_kb = max(1.0, float(getattr(result, "delta_size", 0) or 0) / 1024.0)
                if getattr(result, "requires_full_runtime", False):
                    self.upd_status_lbl.setText(
                        f"发现新版本 v{remote_v}，请下载完整包更新"
                    )
                    self._set_badge(self.sha_badge, "需完整包", "BadgeGold")
                    self.update_available_signal.emit(remote_v, size_kb)
                else:
                    notes = str(getattr(result, "release_notes", "") or "").strip()
                    note_tail = f" · {notes[:60]}" if notes else ""
                    self.upd_status_lbl.setText(
                        f"发现新版本 v{remote_v}（{size_kb:.1f} KB）{note_tail}"
                    )
                    self._set_badge(self.sha_badge, "有新版本", "BadgeGold")
                    self.update_available_signal.emit(remote_v, size_kb)

                    # Auto-install when triggered automatically, enabled by user, and no live run is active
                    if (
                        was_auto
                        and self.auto_install_switch.isChecked()
                        and self._pending_manifest is not None
                        and not self._is_live_run_active()
                    ):
                        self._pending_auto_apply = True
            else:
                self._pending_manifest = None
                self.upd_status_lbl.setText(
                    f"已是最新版本 v{getattr(result, 'current_version', self._current_version_str())}"
                )
                self._set_badge(self.sha_badge, "已是最新", "BadgeSuccess")

        elif action == "apply":
            was_auto_apply = self._auto_triggered_apply
            self._auto_triggered_apply = False
            ok = bool(getattr(result, "ok", False))
            if ok:
                new_v = str(getattr(result, "new_version", ""))
                cnt = len(getattr(result, "applied_files", []) or [])
                self._pending_manifest = None
                self.upd_progress.setRange(0, 100)
                self.upd_progress.setValue(100)
                self.version_badge.setText(f"v{new_v}")
                self._set_badge(self.sha_badge, "校验通过", "BadgeSuccess")
                prefix = "自动更新完成" if was_auto_apply else "更新完成"
                self.upd_status_lbl.setText(
                    f"{prefix}：已更新至 v{new_v}（{cnt} 个文件），重启后生效。"
                )
                self.auto_update_applied_signal.emit(new_v)
            else:
                rolled = bool(getattr(result, "rolled_back", False))
                self.upd_progress.setValue(0)
                badge_txt = "校验失败，已回滚" if rolled else "更新失败"
                self._set_badge(self.sha_badge, badge_txt, "BadgeDanger")
                self.upd_status_lbl.setText(str(getattr(result, "error", "更新失败")))

        elif action == "catalog":
            ok = bool(getattr(result, "ok", False))
            if ok:
                self.upd_progress.setRange(0, 100)
                self.upd_progress.setValue(100)
                self._set_badge(self.sha_badge, "已更新", "BadgeSuccess")
                self.upd_status_lbl.setText(str(getattr(result, "message", "卡池数据已更新")))
            else:
                self.upd_progress.setValue(0)
                self._set_badge(self.sha_badge, "更新失败", "BadgeDanger")
                self.upd_status_lbl.setText(str(getattr(result, "error", "卡池数据更新失败")))

    def _on_updater_error(self, _action: str, err: str) -> None:
        self._set_updater_busy(False)
        self.upd_progress.setValue(0)
        self._set_badge(self.sha_badge, "更新失败", "BadgeDanger")
        self.upd_status_lbl.setText(f"更新出错：{err}")

    def _on_updater_thread_cleanup(self) -> None:
        thread = self._updater_thread
        self._updater_thread = None
        if thread is not None:
            thread.deleteLater()
        if self._pending_auto_apply:
            self._pending_auto_apply = False
            if (
                self.auto_install_switch.isChecked()
                and self._pending_manifest is not None
                and not self._is_live_run_active()
            ):
                QTimer.singleShot(0, lambda: self.apply_delta_update(auto_triggered=True))

    # ------------------------------------------------------------------
    # Local Records Archive Handlers
    # ------------------------------------------------------------------

    def refresh_records(self) -> list[RunRecordEntry]:
        scanned = scan_local_records(self._root)
        if self._cleared_before > 0.0:
            self._all_records = [e for e in scanned if e.sort_key > self._cleared_before]
            self._hidden_records_count = len(scanned) - len(self._all_records)
        else:
            self._all_records = scanned
            self._hidden_records_count = 0
        self.restore_records_btn.setVisible(self._cleared_before > 0.0)
        self._apply_record_filters()
        return list(self._all_records)

    def clear_records_view(self) -> None:
        """Clear displayed records in the UI without touching any local log file on disk."""
        max_existing = max((e.sort_key for e in self._all_records), default=0.0)
        cutoff = max(time.time(), max_existing)
        self._cleared_before = cutoff
        self._hidden_records_count += len(self._all_records)
        self._all_records = []
        if self._settings is not None:
            try:
                self._settings.set("records_cleared_before", cutoff)
            except Exception:
                pass
        self.restore_records_btn.setVisible(True)
        self._apply_record_filters()

    def restore_all_records(self) -> list[RunRecordEntry]:
        """Reset the UI clear watermark and reload all local records from disk."""
        self._cleared_before = 0.0
        self._hidden_records_count = 0
        if self._settings is not None:
            try:
                self._settings.set("records_cleared_before", 0.0)
            except Exception:
                pass
        self.restore_records_btn.setVisible(False)
        return self.refresh_records()

    def _apply_record_filters(self, *_args) -> None:
        query = self.search_input.text().strip().lower()
        rainbow_only = self.rainbow_only_btn.isChecked()
        sort_by_power = self.sort_by_power_btn.isChecked()

        filtered: list[RunRecordEntry] = []
        for entry in self._all_records:
            if rainbow_only and not entry.is_rainbow:
                continue
            if query:
                haystack = f"{entry.title}\n{entry.summary_line}\n{entry.full_text}".lower()
                if query not in haystack:
                    continue
            filtered.append(entry)

        if sort_by_power:
            filtered.sort(
                key=lambda e: (
                    e.settlement_action != "decomposed",
                    e.power_score,
                    e.score or 0,
                    e.sort_key,
                ),
                reverse=True,
            )

        self._filtered_records = filtered
        self.record_list.blockSignals(True)
        try:
            self.record_list.clear()
            for entry in filtered:
                item = QListWidgetItem(f"{entry.title}\n{entry.summary_line}")
                if entry.settlement_action == "decomposed":
                    item.setForeground(QColor(self._tokens.text_muted))
                elif entry.is_rainbow:
                    item.setForeground(QColor(self._tokens.gold))
                self.record_list.addItem(item)
        finally:
            self.record_list.blockSignals(False)

        total_n = len(self._all_records)
        shown_n = len(filtered)
        badge_txt = f"共 {total_n} 条" if shown_n == total_n else f"筛选 {shown_n} / {total_n} 条"
        self.record_count_badge.setText(badge_txt)
        self.clear_records_btn.setEnabled(total_n > 0)

        if filtered:
            self.record_list.setCurrentRow(0)
            self._on_record_selected(0)
        else:
            self.copy_summary_btn.setEnabled(False)
            if total_n == 0 and self._cleared_before > 0.0:
                self.preview_title_lbl.setText("已清空前台纪录显示")
                self.record_preview.setPlainText(
                    "已清空前台显示（本地日志文件完好保留，未被删除或修改）。\n\n"
                    "后续新通关纪录点击「刷新」后会显示在这里，也可点击「恢复全部」重新查看历史纪录。"
                )
            elif total_n == 0:
                self.preview_title_lbl.setText("暂无匹配的通关纪录")
                self.record_preview.setPlainText(
                    "暂无本地通关纪录。\n\n"
                    "完成结算后，纪录会自动保存至 logs/auto_tower_ex/，点击右上角「刷新」即可查看。"
                )
            else:
                self.preview_title_lbl.setText("暂无匹配的通关纪录")
                self.record_preview.setPlainText("当前筛选条件下没有匹配的通关纪录，可清空搜索关键词重试。")

    def _on_record_selected(self, row: int) -> None:
        if not (0 <= row < len(self._filtered_records)):
            self.copy_summary_btn.setEnabled(False)
            return
        entry = self._filtered_records[row]
        self.preview_title_lbl.setText(f"{entry.title}  ({entry.timestamp})")
        self.record_preview.setPlainText(entry.full_text)
        self.copy_summary_btn.setEnabled(True)

    def build_selected_summary(self) -> str:
        row = self.record_list.currentRow()
        if not (0 <= row < len(self._filtered_records)):
            return ""
        entry = self._filtered_records[row]
        lines = [ln.strip() for ln in entry.full_text.splitlines() if ln.strip()]
        highlights = [
            ln
            for ln in lines
            if ln.startswith(
                ("[", "【主秘纹】", "【毕业统计】", "【潜能改档估算】", "【音符改档估算】", "【冲顶评估】")
            )
        ]
        if highlights:
            return "\n".join(highlights)
        return f"{entry.title} ({entry.summary_line})"

    def copy_selected_summary(self) -> str:
        summary = self.build_selected_summary()
        if not summary:
            return ""
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(summary)
        self.copy_summary_btn.setText("已复制")
        QTimer.singleShot(1400, lambda: self.copy_summary_btn.setText("复制摘要"))
        return summary

    def closeEvent(self, event) -> None:  # noqa: N802
        self.wait_for_updater(1500)
        super().closeEvent(event)
