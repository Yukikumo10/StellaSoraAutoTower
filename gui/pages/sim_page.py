"""Offline Simulator Lab page (CRN Paired Ablation) for AutoTowerEX Studio.

Faithfully matches the approved Twilight Simulator & Soft Astral Pearl design
system in pure PySide6, executing ``sim.benchmark.run_crn_ablation`` inside an
isolated child Python subprocess via :class:`gui.widgets.sim_worker.SimSubprocessRunner`.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from gui.contracts import LIGHT_TOKENS, ThemeTokens
from gui.widgets.charts import GroupedBarChartWidget, SCORE_BIN_LABELS, ThinProgressBar, ToggleSwitch
from gui.widgets.sim_worker import SimRunRequest, SimSubprocessRunner
from sim.adapter import PolicyOverrides
from sim.data_loader import BENCHMARK_PRESETS, resolve_preset_code
from sim.world_model import load_calibration_profile

try:
    from gui.theme.stylesheet import apply_card_shadow
except Exception:  # pragma: no cover - standalone fallback

    def apply_card_shadow(widget: QWidget, tokens: ThemeTokens, *, subtle: bool = False) -> None:
        return None


_BUILTIN_PRESET_ITEMS: tuple[tuple[str, str], ...] = (
    ("light_721", "光 7/2/1"),
    ("water_553", "水 5/5/3"),
    ("dark_5note", "暗 5 音符"),
    ("balanced_444", "平衡 4/4/4"),
)

_RUN_COUNT_OPTIONS: tuple[tuple[int, str], ...] = (
    (400, "400 局"),
    (1000, "1,000 局"),
    (2000, "2,000 局"),
    (5000, "5,000 局"),
)

# Realistic illustrative preview before the user launches their first live CRN run
_PREVIEW_BASELINE_HIST: dict[str, dict[str, Any]] = {
    "<8.0k": {"count": 0, "rate": 0.038},
    "8.0-8.5k": {"count": 0, "rate": 0.104},
    "8.5-9.0k": {"count": 0, "rate": 0.172},
    "9.0-9.5k": {"count": 0, "rate": 0.362},
    "9.5-10k": {"count": 0, "rate": 0.246},
    "10k+": {"count": 0, "rate": 0.078},
}

_PREVIEW_CANDIDATE_HIST: dict[str, dict[str, Any]] = {
    "<8.0k": {"count": 0, "rate": 0.022},
    "8.0-8.5k": {"count": 0, "rate": 0.078},
    "8.5-9.0k": {"count": 0, "rate": 0.152},
    "9.0-9.5k": {"count": 0, "rate": 0.344},
    "9.5-10k": {"count": 0, "rate": 0.296},
    "10k+": {"count": 0, "rate": 0.108},
}


class _WaveformIcon(QWidget):
    """Compact QPainter pulse/waveform icon for the calibration fit pill."""

    def __init__(self, tokens: ThemeTokens = LIGHT_TOKENS, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self.setFixedSize(18, 16)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        mid = h * 0.52

        path = QPainterPath()
        pts = [
            (1.5, mid),
            (4.8, mid),
            (6.8, h * 0.18),
            (9.6, h * 0.84),
            (12.2, h * 0.34),
            (14.0, mid),
            (w - 1.5, mid),
        ]
        path.moveTo(QPointF(*pts[0]))
        for x, y in pts[1:]:
            path.lineTo(QPointF(x, y))

        col = QColor(self._tokens.accent if self._tokens.is_dark else self._tokens.gold)
        pen = QPen(col, 1.65, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.drawPath(path)
        painter.end()


class _KpiCard(QFrame):
    """Single KPI metric card with tabular value, delta pill, and 95% CI subtitle."""

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.setMinimumHeight(104)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(5)

        self.title_lbl = QLabel(title, self)
        self.title_lbl.setObjectName("KpiLabel")
        layout.addWidget(self.title_lbl)

        val_row = QHBoxLayout()
        val_row.setContentsMargins(0, 0, 0, 0)
        val_row.setSpacing(7)

        self.value_lbl = QLabel("—", self)
        self.value_lbl.setObjectName("KpiValue")
        val_row.addWidget(self.value_lbl)

        self.delta_lbl = QLabel("", self)
        self.delta_lbl.setObjectName("BadgeMuted")
        self.delta_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        val_row.addWidget(self.delta_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        val_row.addStretch(1)
        layout.addLayout(val_row)

        self.sub_lbl = QLabel("", self)
        self.sub_lbl.setObjectName("SmallMutedLabel")
        self.sub_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.sub_lbl.setWordWrap(False)
        layout.addWidget(self.sub_lbl)

    def set_metric(
        self,
        value_text: str,
        delta_text: str = "",
        delta_kind: str = "muted",
        subtitle: str = "",
    ) -> None:
        self.value_lbl.setText(value_text)
        if delta_text:
            self.delta_lbl.setVisible(True)
            self.delta_lbl.setText(delta_text)
            obj_name = {
                "success": "BadgeSuccess",
                "danger": "BadgeDanger",
                "gold": "BadgeGold",
            }.get(delta_kind, "BadgeMuted")
            if self.delta_lbl.objectName() != obj_name:
                self.delta_lbl.setObjectName(obj_name)
                self.delta_lbl.style().unpolish(self.delta_lbl)
                self.delta_lbl.style().polish(self.delta_lbl)
        else:
            self.delta_lbl.setVisible(False)
        self.sub_lbl.setText(subtitle)


class SimPage(QWidget):
    """Offline Tower 8 CRN Paired Ablation Simulator Lab page."""

    summary_updated = Signal(dict)

    def __init__(
        self,
        settings_store: Any = None,
        tokens: ThemeTokens = LIGHT_TOKENS,
        parent: QWidget | None = None,
        *,
        project_root: Path | None = None,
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

        self._active_code: str = "light_721"
        self._active_forbidden: tuple[str, ...] = ()
        self._active_lang: str = "cn"
        self._custom_preset_index: int = -1
        self._last_result: dict[str, Any] | None = None
        self._calibration_profile: dict[str, Any] = {}
        self._has_live_result: bool = False
        self._syncing_combo: bool = False

        self._runner = SimSubprocessRunner(parent=self, project_root=self._root)
        self._runner.started.connect(self._on_sim_started)
        self._runner.progress.connect(self._on_sim_progress)
        self._runner.finished.connect(self._on_sim_finished)
        self._runner.failed.connect(self._on_sim_failed)
        self._runner.cancelled.connect(self._on_sim_cancelled)

        self._cards: list[QFrame] = []
        self._toggles: list[ToggleSwitch] = []

        self._build_ui()
        self._load_calibration_summary()
        self._init_from_settings()
        self._apply_preview_state()
        self.status_lbl.setText("示例预览数据 · 点击「开始模拟对标」运行实时 CRN 消融")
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
        root_layout.setContentsMargins(18, 10, 18, 16)
        root_layout.setSpacing(12)

        # ---- Row 1: Header Bar ----
        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(8)

        self.page_title_lbl = QLabel("离线爬塔测试模型 · CRN 配对消融", viewport)
        self.page_title_lbl.setObjectName("PageTitle")
        header_row.addWidget(self.page_title_lbl)

        self.direct_badge = QLabel("直连线上真代码", viewport)
        self.direct_badge.setObjectName("BadgeSuccess")
        self.direct_badge.setToolTip("所有潜能选择、商店采购、事件决策与改档估算均直接调用生产代码")
        header_row.addWidget(self.direct_badge, 0, Qt.AlignmentFlag.AlignVCenter)

        header_row.addStretch(1)

        self.preset_combo = QComboBox(viewport)
        self.preset_combo.setMinimumWidth(112)
        self.preset_combo.setMaximumWidth(164)
        for key, label in _BUILTIN_PRESET_ITEMS:
            entry = BENCHMARK_PRESETS[key]
            self.preset_combo.addItem(label, (key, tuple(entry.get("forbidden") or ()), "cn"))
            self.preset_combo.setItemData(
                self.preset_combo.count() - 1,
                str(entry.get("name") or label),
                Qt.ItemDataRole.ToolTipRole,
            )
        self.preset_combo.currentIndexChanged.connect(self._on_preset_combo_changed)
        header_row.addWidget(self.preset_combo)

        self.runs_combo = QComboBox(viewport)
        self.runs_combo.setMinimumWidth(106)
        self.runs_combo.setMaximumWidth(122)
        for n_val, n_label in _RUN_COUNT_OPTIONS:
            self.runs_combo.addItem(n_label, n_val)
        self.runs_combo.setCurrentIndex(2)  # Default: 2,000 局
        header_row.addWidget(self.runs_combo)

        self.run_btn = QPushButton("▶ 开始模拟对标", viewport)
        self.run_btn.setObjectName("PrimaryButton")
        self.run_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.run_btn.setMinimumWidth(128)
        self.run_btn.clicked.connect(self._on_run_btn_clicked)
        header_row.addWidget(self.run_btn)

        root_layout.addLayout(header_row)

        # ---- Slim Status & Progress Strip ----
        prog_row = QHBoxLayout()
        prog_row.setContentsMargins(2, 0, 2, 0)
        prog_row.setSpacing(12)

        self.status_lbl = QLabel("示例预览数据 · 点击「开始模拟对标」运行实时 CRN 消融", viewport)
        self.status_lbl.setObjectName("SmallMutedLabel")
        self.status_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        prog_row.addWidget(self.status_lbl, 1)

        self.progress_bar = ThinProgressBar(tokens=self._tokens, bar_height=7, parent=viewport)
        self.progress_bar.setFixedWidth(180)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        prog_row.addWidget(self.progress_bar, 0, Qt.AlignmentFlag.AlignVCenter)

        root_layout.addLayout(prog_row)

        # ---- Row 2: 4 KPI Cards ----
        kpi_row = QHBoxLayout()
        kpi_row.setContentsMargins(0, 0, 0, 0)
        kpi_row.setSpacing(12)

        self.kpi_rainbow = _KpiCard("彩评率 ≥9000", viewport)
        self.kpi_core_grad = _KpiCard("核心全满率", viewport)
        self.kpi_score = _KpiCard("改档后均分", viewport)
        self.kpi_hourly = _KpiCard("每小时产出", viewport)

        for card in (self.kpi_rainbow, self.kpi_core_grad, self.kpi_score, self.kpi_hourly):
            kpi_row.addWidget(card, 1)
            self._cards.append(card)

        root_layout.addLayout(kpi_row)

        # ---- Row 3: Bottom Split (Left 65% Chart Card, Right 35% Strategy Card) ----
        bottom_row = QHBoxLayout()
        bottom_row.setContentsMargins(0, 0, 0, 0)
        bottom_row.setSpacing(14)

        # Left 65%: Score Distribution Chart Card
        self.chart_card = QFrame(viewport)
        self.chart_card.setObjectName("Card")
        self._cards.append(self.chart_card)
        chart_layout = QVBoxLayout(self.chart_card)
        chart_layout.setContentsMargins(18, 14, 18, 14)
        chart_layout.setSpacing(8)

        chart_head = QHBoxLayout()
        chart_head.setContentsMargins(0, 0, 0, 0)
        chart_head.setSpacing(8)

        self.chart_title_lbl = QLabel("最终改档评分分布：基线 vs 候选", self.chart_card)
        self.chart_title_lbl.setObjectName("CardTitle")
        chart_head.addWidget(self.chart_title_lbl)
        chart_head.addStretch(1)

        self.export_btn = QPushButton("导出报告", self.chart_card)
        self.export_btn.setObjectName("SecondaryButton")
        self.export_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_btn.setFixedHeight(30)
        self.export_btn.clicked.connect(self._on_export_clicked)
        chart_head.addWidget(self.export_btn)

        chart_layout.addLayout(chart_head)

        self.chart_widget = GroupedBarChartWidget(tokens=self._tokens, parent=self.chart_card)
        self.chart_widget.setMinimumHeight(255)
        chart_layout.addWidget(self.chart_widget, 1)

        bottom_row.addWidget(self.chart_card, 65)

        # Right 35%: Strategy Rules Card
        self.rules_card = QFrame(viewport)
        self.rules_card.setObjectName("Card")
        self.rules_card.setMinimumWidth(220)
        self._cards.append(self.rules_card)
        rules_layout = QVBoxLayout(self.rules_card)
        rules_layout.setContentsMargins(18, 14, 18, 14)
        rules_layout.setSpacing(10)

        self.rules_title_lbl = QLabel("策略规则配置", self.rules_card)
        self.rules_title_lbl.setObjectName("CardTitle")
        rules_layout.addWidget(self.rules_title_lbl)

        self.ablation_hint_lbl = QLabel("", self.rules_card)
        self.ablation_hint_lbl.setObjectName("SmallMutedLabel")
        self.ablation_hint_lbl.setWordWrap(True)
        rules_layout.addWidget(self.ablation_hint_lbl)

        rules_layout.addSpacing(2)

        self.sw_650 = self._add_toggle_row(
            rules_layout,
            "F2 650 赌空秒退",
            True,
            "2层未触发或赌空 650 事件时立即重开，提高每小时高分产出",
        )
        self.sw_12f = self._add_toggle_row(
            rules_layout,
            "12F 体检熔断",
            True,
            "12层商店按核心抓数、星币与音符体检，不达标即熔断止损",
        )
        self.sw_harmony = self._add_toggle_row(
            rules_layout,
            "全队协奏保底",
            True,
            "商店优先补齐核心音符，确保 6 组协奏技能稳定达标",
        )
        self.sw_hypercarry = self._add_toggle_row(
            rules_layout,
            "偏主控模式",
            True,
            "对 7/2/1 等偏主控编队启用定向特饮与锁核策略",
        )

        rules_layout.addStretch(1)

        # Bottom Calibration Fit Pill (Concept 2 signature pill)
        self.fit_pill = QFrame(self.rules_card)
        self.fit_pill.setObjectName("CalibrationFitPill")
        self.fit_pill.setMinimumHeight(38)
        fit_layout = QHBoxLayout(self.fit_pill)
        fit_layout.setContentsMargins(12, 7, 12, 7)
        fit_layout.setSpacing(8)

        self.fit_icon = _WaveformIcon(tokens=self._tokens, parent=self.fit_pill)
        fit_layout.addWidget(self.fit_icon, 0, Qt.AlignmentFlag.AlignVCenter)

        self.fit_lbl = QLabel("实机校准底表加载中...", self.fit_pill)
        self.fit_lbl.setObjectName("CalibrationFitLabel")
        fit_layout.addWidget(self.fit_lbl, 1)

        rules_layout.addWidget(self.fit_pill)

        bottom_row.addWidget(self.rules_card, 35)
        root_layout.addLayout(bottom_row, 1)

        self._update_ablation_hint()

    def _add_toggle_row(
        self,
        parent_layout: QVBoxLayout,
        title: str,
        checked: bool,
        tooltip: str,
    ) -> ToggleSwitch:
        row = QHBoxLayout()
        row.setContentsMargins(0, 4, 0, 4)
        row.setSpacing(10)

        lbl = QLabel(title, self.rules_card)
        lbl.setToolTip(tooltip)
        row.addWidget(lbl, 1)

        sw = ToggleSwitch(checked=checked, tokens=self._tokens, parent=self.rules_card)
        sw.setToolTip(tooltip)
        sw.toggled.connect(self._on_rule_toggled)
        row.addWidget(sw, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        parent_layout.addLayout(row)
        self._toggles.append(sw)
        return sw

    # ------------------------------------------------------------------
    # Public Contract API
    # ------------------------------------------------------------------

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        for card in self._cards:
            apply_card_shadow(card, tokens, subtle=True)
        for sw in self._toggles:
            sw.apply_theme(tokens)
        self.progress_bar.apply_theme(tokens)
        self.chart_widget.apply_theme(tokens)
        self.fit_icon.apply_theme(tokens)

        border_col = tokens.gold if tokens.is_dark else tokens.border_strong
        bg_col = tokens.card_alt_bg if tokens.is_dark else tokens.gold_bg
        txt_col = tokens.text if tokens.is_dark else tokens.text
        self.fit_pill.setStyleSheet(
            f"QFrame#CalibrationFitPill {{"
            f"  background-color: {bg_col};"
            f"  border: 1px solid {border_col};"
            f"  border-radius: 10px;"
            f"}}"
            f"QLabel#CalibrationFitLabel {{"
            f"  background: transparent;"
            f"  color: {txt_col};"
            f"  font-size: 12px;"
            f"  font-weight: 600;"
            f"}}"
        )

    def set_preset(
        self,
        code: str,
        forbidden: tuple[str, ...] = (),
        lang: str = "cn",
    ) -> None:
        """Sync active preset from LaunchPage or external caller."""
        cleaned = str(code or "").strip() or "light_721"
        forb_tuple = tuple(str(x).strip() for x in (forbidden or ()) if str(x).strip())
        lang_clean = str(lang or "cn").strip().lower() or "cn"

        self._active_code = cleaned
        self._active_forbidden = forb_tuple
        self._active_lang = lang_clean

        # Match against built-in preset keys or raw ShareCodes
        matched_idx = -1
        for idx in range(self.preset_combo.count()):
            data = self.preset_combo.itemData(idx)
            if not isinstance(data, tuple) or len(data) < 1:
                continue
            item_key = data[0]
            if item_key == cleaned:
                matched_idx = idx
                break
            if item_key in BENCHMARK_PRESETS and BENCHMARK_PRESETS[item_key]["code"] == cleaned:
                matched_idx = idx
                break

        self._syncing_combo = True
        try:
            if matched_idx >= 0:
                self.preset_combo.setCurrentIndex(matched_idx)
                self._active_code = self.preset_combo.itemData(matched_idx)[0]
                if not forb_tuple:
                    self._active_forbidden = tuple(self.preset_combo.itemData(matched_idx)[1])
            else:
                short_tag = cleaned[:10] + ("…" if len(cleaned) > 10 else "")
                label = f"自定义预设 · {short_tag}"
                item_data = (cleaned, forb_tuple, lang_clean)
                if self._custom_preset_index >= 0 and self._custom_preset_index < self.preset_combo.count():
                    self.preset_combo.setItemText(self._custom_preset_index, label)
                    self.preset_combo.setItemData(self._custom_preset_index, item_data)
                    self.preset_combo.setCurrentIndex(self._custom_preset_index)
                else:
                    self._custom_preset_index = self.preset_combo.count()
                    self.preset_combo.addItem(label, item_data)
                    self.preset_combo.setCurrentIndex(self._custom_preset_index)
        finally:
            self._syncing_combo = False

        if not self._runner.is_running():
            disc_note = ""
            try:
                from sim.data_loader import load_team_from_share_code

                preview_team = load_team_from_share_code(
                    self._active_code,
                    forbidden=self._active_forbidden,
                    lang=self._active_lang,
                )
                if not preview_team.has_explicit_discs:
                    disc_note = f"（27B 无秘纹码，模拟将暂按{preview_team.element}系默认 3 主秘纹估算）"
            except Exception:
                pass
            self.status_lbl.setText(
                f"已切换预设：{self.preset_combo.currentText()}{disc_note} · 点击「开始模拟对标」运行实时 CRN 消融"
            )

    def is_running(self) -> bool:
        return self._runner.is_running()

    def last_result(self) -> dict[str, Any] | None:
        return self._last_result

    def start_simulation(
        self,
        *,
        n_runs: int | None = None,
        seed: int = 42,
        workers: int = 1,
    ) -> bool:
        """Launch an isolated CRN paired ablation run via child QProcess."""
        if self._runner.is_running():
            return False

        runs = int(n_runs) if n_runs is not None else int(self.runs_combo.currentData() or 2000)
        base_ov, cand_ov, base_label, cand_label = self._build_ablation_pair()
        self.chart_widget.set_series_labels(base_label, cand_label)

        req = SimRunRequest(
            preset_code=self._active_code,
            forbidden=self._active_forbidden,
            lang=self._active_lang,
            n_runs=runs,
            seed=seed,
            workers=max(1, int(workers)),
            baseline_overrides=base_ov,
            candidate_overrides=cand_ov,
            evaluate_fit=True,
        )
        return self._runner.start(req)

    def cancel_simulation(self) -> None:
        self._runner.cancel()

    def export_report_to(self, path: Path | str) -> Path:
        """Write current simulation result (or preview summary) to ``.json`` or ``.md``."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.suffix.lower() == ".json":
            payload = self._last_result or {
                "preview": True,
                "preset_code": self._active_code,
                "baseline_histogram": _PREVIEW_BASELINE_HIST,
                "candidate_histogram": _PREVIEW_CANDIDATE_HIST,
            }
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            return target

        lines = self._format_markdown_report()
        target.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return target

    # ------------------------------------------------------------------
    # Internal Helpers & Slots
    # ------------------------------------------------------------------

    def _init_from_settings(self) -> None:
        if self._settings is None:
            return
        try:
            code = getattr(self._settings, "preset_code", "") or ""
            forb = (
                self._settings.forbidden_tuple()
                if hasattr(self._settings, "forbidden_tuple")
                else ()
            )
            lang = getattr(self._settings, "lang", "cn") or "cn"
            if code:
                self.set_preset(code, forbidden=forb, lang=lang)
        except Exception:
            pass

    def _load_calibration_summary(self) -> None:
        profile_path = self._root / "sim" / "calibration_profile.json"
        try:
            profile = load_calibration_profile(profile_path if profile_path.is_file() else None)
            self._calibration_profile = profile
            ver = str(profile.get("version") or "1.0.0")
            src = profile.get("source_summary") or {}
            total_runs = int(src.get("total_runs", 0) or 0)
            completed = int(src.get("completed_runs", 0) or 0)
            targets = profile.get("empirical_targets") or {}
            n_targets = len(targets)

            self.fit_lbl.setText(f"实机底表 v{ver} · {total_runs} 局校准")
            self.fit_pill.setToolTip(
                f"已加载 sim/calibration_profile.json (v{ver})\n"
                f"实机样本: {total_runs} 局总记录 / {completed} 局完整通关 ({n_targets} 项实测指标)\n"
                f"运行一次模拟对标后将实时计算 Sim-vs-Real 拟合误差"
            )
        except Exception as exc:
            self.fit_lbl.setText("实机拟合底表未就绪")
            self.fit_pill.setToolTip(str(exc))

    def _build_ablation_pair(self) -> tuple[dict[str, Any], dict[str, Any], str, str]:
        sw_state = {
            "enable_650_abort": self.sw_650.isChecked(),
            "enable_12f_abort": self.sw_12f.isChecked(),
            "enable_harmony_floor": self.sw_harmony.isChecked(),
            "enable_hypercarry_mode": self.sw_hypercarry.isChecked(),
        }
        all_on = all(sw_state.values())
        if all_on:
            # All rules enabled -> compare against naive no-rule baseline so net uplift is clear
            base_ov = {
                "enable_650_abort": False,
                "enable_12f_abort": False,
                "enable_harmony_floor": False,
                "enable_hypercarry_mode": False,
            }
            return base_ov, sw_state, "基础基线", "当前候选"
        # One or more rules toggled OFF -> exact CRN ablation vs full production defaults
        base_ov = {
            "enable_650_abort": True,
            "enable_12f_abort": True,
            "enable_harmony_floor": True,
            "enable_hypercarry_mode": True,
        }
        return base_ov, sw_state, "线上基线", "当前候选"

    def _update_ablation_hint(self) -> None:
        _, cand, base_lbl, cand_lbl = self._build_ablation_pair()
        disabled = [
            nm
            for key, nm in (
                ("enable_650_abort", "650秒退"),
                ("enable_12f_abort", "12F熔断"),
                ("enable_harmony_floor", "协奏保底"),
                ("enable_hypercarry_mode", "偏主控"),
            )
            if not cand[key]
        ]
        if disabled:
            self.ablation_hint_lbl.setText(
                f"对照：{base_lbl}(全开) vs {cand_lbl}(关 {'/'.join(disabled)})"
            )
        else:
            self.ablation_hint_lbl.setText(
                f"对照：{base_lbl}(关规则) vs {cand_lbl}(策略全开)"
            )
        self.chart_widget.set_series_labels(base_lbl, cand_lbl)

    def _apply_preview_state(self) -> None:
        self._has_live_result = False
        self.kpi_rainbow.set_metric("74.8%", "+6.2%", "success", "示例基线 68.6% · 待实测")
        self.kpi_core_grad.set_metric("41.5%", "+4.9%", "success", "示例基线 36.6% · 待实测")
        self.kpi_score.set_metric("9,280", "+185", "success", "示例基线 9,095 · 缺核 0.9 级")
        self.kpi_score.setToolTip("改档后最终评分均值（跨配队客观硬指标）")
        self.kpi_hourly.set_metric("2.84 档", "+0.63", "success", "示例基线均值 2.21 档/h")
        self.chart_widget.set_data(_PREVIEW_BASELINE_HIST, _PREVIEW_CANDIDATE_HIST, is_preview=True)

    def _on_preset_combo_changed(self, idx: int) -> None:
        if self._syncing_combo or idx < 0:
            return
        data = self.preset_combo.itemData(idx)
        if isinstance(data, tuple) and len(data) >= 3:
            self._active_code = str(data[0])
            self._active_forbidden = tuple(data[1])
            self._active_lang = str(data[2])
            if not self._runner.is_running():
                self.status_lbl.setText(
                    f"已选择预设：{self.preset_combo.currentText()} · 点击「开始模拟对标」运行实时 CRN 消融"
                )

    def _on_rule_toggled(self, _checked: bool) -> None:
        self._update_ablation_hint()

    def _on_run_btn_clicked(self) -> None:
        if self._runner.is_running():
            self.cancel_simulation()
        else:
            self.start_simulation()

    def _set_running_ui(self, running: bool) -> None:
        self.preset_combo.setEnabled(not running)
        self.runs_combo.setEnabled(not running)
        for sw in self._toggles:
            sw.setEnabled(not running)
        if running:
            self.run_btn.setText("■ 取消模拟")
            self.run_btn.setObjectName("DangerButton")
        else:
            self.run_btn.setText("▶ 开始模拟对标")
            self.run_btn.setObjectName("PrimaryButton")
        self.run_btn.style().unpolish(self.run_btn)
        self.run_btn.style().polish(self.run_btn)

    def _on_sim_started(self) -> None:
        self._set_running_ui(True)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(2)
        self.status_lbl.setText("正在独立子进程中运行 CRN 配对消融...")

    def _on_sim_progress(self, done: int, total: int) -> None:
        tot = max(1, int(total))
        pct = min(100, int(round(100.0 * done / tot)))
        self.progress_bar.setRange(0, tot)
        self.progress_bar.setValue(min(tot, int(done)))
        self.status_lbl.setText(f"独立子进程模拟中：{done:,} / {tot:,} 局 ({pct}%)")

    @staticmethod
    def _delta_kind(delta: float, eps: float = 1e-4) -> str:
        if delta > eps:
            return "success"
        if delta < -eps:
            return "danger"
        return "muted"

    def _on_sim_finished(self, result: dict[str, Any]) -> None:
        self._set_running_ui(False)
        self._last_result = result
        self._has_live_result = True
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)

        base = result.get("baseline") or {}
        cand = result.get("candidate") or {}
        n_runs = int(result.get("n_runs", 0) or 0)
        wall = float(result.get("elapsed_wall_sec", 0.0) or 0.0)
        seed = int(result.get("seed", 42) or 42)
        preset_name = str(result.get("preset_name") or cand.get("preset_name") or self._active_code)

        # KPI 1: Rainbow >= 9000 rate (completed runs)
        b_rb = float(base.get("rainbow_9000_rate", 0.0)) * 100.0
        c_rb = float(cand.get("rainbow_9000_rate", 0.0)) * 100.0
        d_rb = c_rb - b_rb
        rb_ci = cand.get("rainbow_9000_ci95") or [0.0, 0.0]
        self.kpi_rainbow.set_metric(
            f"{c_rb:.1f}%",
            f"{d_rb:+.1f}%",
            self._delta_kind(d_rb, 0.05),
            f"基线 {b_rb:.1f}% · CI [{rb_ci[0]*100:.1f}%, {rb_ci[1]*100:.1f}%]",
        )

        # KPI 2: Core Grad Rate (completed runs)
        b_cg = float(base.get("core_grad_rate", 0.0)) * 100.0
        c_cg = float(cand.get("core_grad_rate", 0.0)) * 100.0
        d_cg = c_cg - b_cg
        cg_ci = cand.get("core_grad_ci95") or [0.0, 0.0]
        self.kpi_core_grad.set_metric(
            f"{c_cg:.1f}%",
            f"{d_cg:+.1f}%",
            self._delta_kind(d_cg, 0.05),
            f"基线 {b_cg:.1f}% · CI [{cg_ci[0]*100:.1f}%, {cg_ci[1]*100:.1f}%]",
        )

        # KPI 3: Edited Score Mean (objective cross-team metric)
        b_score = float(base.get("edited_score_mean", 0.0))
        c_score = float(cand.get("edited_score_mean", 0.0))
        d_score = c_score - b_score
        b_metrics = base.get("metrics") or {}
        c_metrics = cand.get("metrics") or {}
        b_gap = float((b_metrics.get("team_gap_edited") or {}).get("mean", 0.0))
        c_gap = float((c_metrics.get("team_gap_edited") or {}).get("mean", 0.0))
        b_harm = float((b_metrics.get("edited_harmony_sum") or {}).get("mean", 0.0))
        c_harm = float((c_metrics.get("edited_harmony_sum") or {}).get("mean", 0.0))
        self.kpi_score.set_metric(
            f"{c_score:,.0f}",
            f"{d_score:+.0f}",
            self._delta_kind(d_score, 5.0),
            f"基线 {b_score:,.0f} · 缺核 {c_gap:.1f} 级",
        )
        self.kpi_score.setToolTip(
            f"改档后均分：{c_score:,.1f}（基线 {b_score:,.1f}）\n"
            f"平均缺核级数：{c_gap:.2f} 级（基线 {b_gap:.2f} 级）\n"
            f"平均协奏总级数：{c_harm:.2f} 级（基线 {b_harm:.2f} 级）"
        )

        # KPI 4: Throughput (grad/hr)
        b_gph = float(base.get("grad_per_hour", 0.0))
        c_gph = float(cand.get("grad_per_hour", 0.0))
        d_gph = c_gph - b_gph
        c_rph = float(cand.get("rainbow_per_hour", 0.0))
        self.kpi_hourly.set_metric(
            f"{c_gph:.2f} 档",
            f"{d_gph:+.2f}",
            self._delta_kind(d_gph, 0.01),
            f"基线均值 {b_gph:.2f} · 彩评 {c_rph:.2f} 档/h",
        )

        # Update Histogram Chart
        self.chart_widget.set_data(
            base.get("score_histogram"),
            cand.get("score_histogram"),
            is_preview=False,
        )

        # Update Calibration Fit Pill dynamically
        fit = result.get("calibration_fit")
        if isinstance(fit, dict):
            mare = fit.get("mean_abs_rel_err_pct")
            p_cnt = int(fit.get("pass_count", 0) or 0)
            comp_cnt = int(fit.get("compared_count", 0) or 0)
            if mare is not None:
                self.fit_lbl.setText(f"实机拟合误差 {float(mare):.2f}% · {p_cnt}/{comp_cnt}")
            else:
                self.fit_lbl.setText(f"实机校准核对 · {p_cnt}/{comp_cnt} PASS")
            items = fit.get("items") or []
            tip_lines = [
                f"实机校准比对 ({fit.get('profile_version', '1.0.0')}): "
                f"PASS={p_cnt}, WARN={fit.get('warn_count', 0)}, FAIL={fit.get('fail_count', 0)}"
            ]
            for it in items[:8]:
                rel = it.get("rel_diff_pct")
                diff_txt = f"{rel:.1f}%" if rel is not None else f"{float(it.get('abs_diff', 0)):+.3f}"
                tip_lines.append(
                    f"[{it.get('status', '')}] {it.get('metric', '')}: "
                    f"模拟 {it.get('sim_value')} vs 实机 {it.get('real_value')} ({diff_txt})"
                )
            self.fit_pill.setToolTip("\n".join(tip_lines))

        self.status_lbl.setText(
            f"实测完成 · {preset_name} · N={n_runs:,} 局 CRN 配对消融 · 耗时 {wall:.2f}s · 种子 #{seed}"
        )

        # Emit summary for LaunchPage "离线模拟快览"
        self.summary_updated.emit(
            {
                "rainbow_rate": float(cand.get("rainbow_9000_rate", 0.0)),
                "core_grad_rate": float(cand.get("core_grad_rate", 0.0)),
                "grad_per_hour": c_gph,
                "rainbow_per_hour": c_rph,
                "edited_score": c_score,
                "team_gap_edited": c_gap,
                "edited_harmony_sum": c_harm,
                "preset_name": preset_name,
                "preset_code": str(result.get("preset_code") or self._active_code),
                "n_runs": n_runs,
            }
        )

    def _on_sim_failed(self, err_msg: str) -> None:
        self._set_running_ui(False)
        self.progress_bar.setValue(0)
        self.status_lbl.setText(f"模拟运行失败：{err_msg[:120]}")

    def _on_sim_cancelled(self) -> None:
        self._set_running_ui(False)
        self.progress_bar.setValue(0)
        self.status_lbl.setText("已取消当前离线模拟任务")

    def _format_markdown_report(self) -> list[str]:
        res = self._last_result
        if not res:
            return [
                "# AutoTowerEX 离线爬塔模拟报告（示例预览）",
                "",
                f"- 预设：`{self._active_code}`",
                "- 状态：尚未运行实时 CRN 配对消融。",
            ]
        base = res.get("baseline") or {}
        cand = res.get("candidate") or {}
        b_metrics = base.get("metrics") or {}
        c_metrics = cand.get("metrics") or {}
        b_gap = float((b_metrics.get("team_gap_edited") or {}).get("mean", 0.0))
        c_gap = float((c_metrics.get("team_gap_edited") or {}).get("mean", 0.0))
        b_harm = float((b_metrics.get("edited_harmony_sum") or {}).get("mean", 0.0))
        c_harm = float((c_metrics.get("edited_harmony_sum") or {}).get("mean", 0.0))
        lines = [
            f"# AutoTowerEX 离线爬塔 CRN 配对消融报告",
            "",
            f"- 预设：**{res.get('preset_name', self._active_code)}**",
            f"- 配对局数：**N = {res.get('n_runs', 0):,}**（种子 `#{res.get('seed', 42)}`）",
            f"- 运行耗时：**{res.get('elapsed_wall_sec', 0):.2f}s**",
            "",
            "## 核心指标对比（基线 vs 候选）",
            "",
            "| 指标 | 基线 | 候选 | 变化 |",
            "| :--- | ---: | ---: | ---: |",
            f"| 彩评率 ≥9000 | {base.get('rainbow_9000_rate', 0)*100:.2f}% | {cand.get('rainbow_9000_rate', 0)*100:.2f}% | {(cand.get('rainbow_9000_rate', 0)-base.get('rainbow_9000_rate', 0))*100:+.2f}% |",
            f"| 核心全满率 | {base.get('core_grad_rate', 0)*100:.2f}% | {cand.get('core_grad_rate', 0)*100:.2f}% | {(cand.get('core_grad_rate', 0)-base.get('core_grad_rate', 0))*100:+.2f}% |",
            f"| 改档后均分 | {base.get('edited_score_mean', 0):,.1f} | {cand.get('edited_score_mean', 0):,.1f} | {cand.get('edited_score_mean', 0)-base.get('edited_score_mean', 0):+.1f} |",
            f"| 平均缺核级数（改档后） | {b_gap:.2f} 级 | {c_gap:.2f} 级 | {c_gap-b_gap:+.2f} 级 |",
            f"| 平均协奏总级数（改档后） | {b_harm:.2f} 级 | {c_harm:.2f} 级 | {c_harm-b_harm:+.2f} 级 |",
            f"| 每小时核心毕业产出 | {base.get('grad_per_hour', 0):.2f} 档/h | {cand.get('grad_per_hour', 0):.2f} 档/h | {cand.get('grad_per_hour', 0)-base.get('grad_per_hour', 0):+.2f} 档/h |",
            "",
            "## 改档评分分布（6 分箱）",
            "",
            "| 分数区间 | 基线占比 | 候选占比 |",
            "| :--- | ---: | ---: |",
        ]
        b_hist = base.get("score_histogram") or {}
        c_hist = cand.get("score_histogram") or {}
        for label in SCORE_BIN_LABELS:
            br = float((b_hist.get(label) or {}).get("rate", 0.0)) * 100.0
            cr = float((c_hist.get(label) or {}).get("rate", 0.0)) * 100.0
            lines.append(f"| {label} | {br:.1f}% | {cr:.1f}% |")

        fit = res.get("calibration_fit")
        if isinstance(fit, dict):
            lines.extend(
                [
                    "",
                    "## 实机校准拟合核对",
                    "",
                    f"- 校准底表版本：`v{fit.get('profile_version', '1.0.0')}`",
                    f"- 平均相对误差：**{fit.get('mean_abs_rel_err_pct', 'N/A')}%** "
                    f"(PASS={fit.get('pass_count', 0)}, WARN={fit.get('warn_count', 0)}, FAIL={fit.get('fail_count', 0)})",
                ]
            )
        return lines

    def _on_export_clicked(self) -> None:
        default_dir = self._root / "user_data"
        default_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_file = str(default_dir / f"sim_ablation_{stamp}.md")
        selected, _ = QFileDialog.getSaveFileName(
            self,
            "导出 CRN 模拟报告",
            default_file,
            "Markdown 报告 (*.md);;JSON 数据 (*.json)",
        )
        if not selected:
            return
        try:
            saved = self.export_report_to(Path(selected))
            self.status_lbl.setText(f"已导出模拟报告：{saved.name}")
        except Exception as exc:
            self.status_lbl.setText(f"导出失败：{exc}")

    def closeEvent(self, event) -> None:  # noqa: N802
        self.cancel_simulation()
        super().closeEvent(event)
