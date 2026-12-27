"""Headless PySide6 GUI test suite for SuperVita.

Verifies:
  1. Custom QPainter widgets paint cleanly in both Light and Dark themes.
  2. SimPage runs real CRN paired ablation inside an isolated child QProcess
     without freezing Qt or mutating in-process ``Universal650State``.
  3. RecordsPage parses local records, filters rainbow runs, toggles theme &
     telemetry safely, manages local wallpapers, and wires async updater checks.
  4. Full MainWindow smoke test switches across all 4 pages in both themes.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Ensure headless execution works cleanly on CI/desktop without stealing focus
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pytest
from PySide6.QtCore import QEventLoop, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from gui.contracts import DARK_TOKENS, LIGHT_TOKENS, ThemeTokens
from gui.pages.records_page import RecordsPage, scan_local_records
from gui.pages.sim_page import SimPage
from gui.settings_store import SettingsStore
from gui.widgets.charts import (
    GroupedBarChartWidget,
    StarLogoWidget,
    ThinProgressBar,
    ToggleSwitch,
)


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication(["pytest-gui"])
    return app


def _render_widget_to_pixmap(widget: QWidget, size: QSize | None = None) -> QPixmap:
    if size is not None:
        widget.resize(size)
    else:
        hint = widget.sizeHint()
        widget.resize(max(hint.width(), 40), max(hint.height(), 24))
    pixmap = QPixmap(widget.size())
    pixmap.fill(Qt.GlobalColor.transparent)
    widget.render(pixmap)
    return pixmap


def _count_non_transparent_pixels(pixmap: QPixmap) -> int:
    img = pixmap.toImage().convertToFormat(QImage.Format.Format_ARGB32)
    w, h = img.width(), img.height()
    count = 0
    step_x = max(1, w // 48)
    step_y = max(1, h // 48)
    for y in range(0, h, step_y):
        for x in range(0, w, step_x):
            if QColor.fromRgba(img.pixel(x, y)).alpha() > 0:
                count += 1
    return count


def _wait_for_signal(signal, timeout_ms: int = 20000) -> tuple[bool, list[tuple[Any, ...]]]:
    received: list[tuple[Any, ...]] = []
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)

    def _on_signal(*args):
        received.append(args)
        if loop.isRunning():
            loop.quit()

    def _on_timeout():
        if loop.isRunning():
            loop.quit()

    signal.connect(_on_signal)
    timer.timeout.connect(_on_timeout)
    timer.start(timeout_ms)
    loop.exec()
    timer.stop()
    try:
        signal.disconnect(_on_signal)
    except Exception:
        pass
    return bool(received), received


# ---------------------------------------------------------------------------
# 1. Custom QPainter Widgets (Light & Dark Themes)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tokens", [LIGHT_TOKENS, DARK_TOKENS], ids=["light", "dark"])
def test_custom_qpainter_widgets_render_both_themes(qapp: QApplication, tokens: ThemeTokens) -> None:
    logo = StarLogoWidget(size=28)
    logo.apply_theme(tokens)
    pm_logo = _render_widget_to_pixmap(logo, QSize(28, 28))
    assert not pm_logo.isNull()
    assert _count_non_transparent_pixels(pm_logo) > 20

    sw = ToggleSwitch(checked=False)
    sw.apply_theme(tokens)
    pm_off = _render_widget_to_pixmap(sw, QSize(44, 24))
    assert _count_non_transparent_pixels(pm_off) > 50

    toggled_events: list[bool] = []
    sw.toggled.connect(toggled_events.append)
    sw.setChecked(True)
    assert sw.isChecked() is True
    assert toggled_events == [True]
    pm_on = _render_widget_to_pixmap(sw, QSize(44, 24))
    assert _count_non_transparent_pixels(pm_on) > 50
    assert pm_on.toImage() != pm_off.toImage()

    bar = ThinProgressBar()
    bar.apply_theme(tokens)
    bar.set_accent_color(tokens.gold)
    bar.set_progress(18, 24)
    assert 0.74 <= bar.ratio() <= 0.76
    pm_bar = _render_widget_to_pixmap(bar, QSize(180, 8))
    assert _count_non_transparent_pixels(pm_bar) > 20

    chart = GroupedBarChartWidget()
    chart.apply_theme(tokens)
    sample_base = {
        "<8.0k": {"count": 4, "rate": 0.04},
        "8.0-8.5k": {"count": 12, "rate": 0.12},
        "8.5-9.0k": {"count": 18, "rate": 0.18},
        "9.0-9.5k": {"count": 36, "rate": 0.36},
        "9.5-10k": {"count": 22, "rate": 0.22},
        "10k+": {"count": 8, "rate": 0.08},
    }
    sample_cand = {
        "<8.0k": {"count": 2, "rate": 0.02},
        "8.0-8.5k": {"count": 8, "rate": 0.08},
        "8.5-9.0k": {"count": 15, "rate": 0.15},
        "9.0-9.5k": {"count": 35, "rate": 0.35},
        "9.5-10k": {"count": 28, "rate": 0.28},
        "10k+": {"count": 12, "rate": 0.12},
    }
    chart.set_data(sample_base, sample_cand, is_preview=False)
    pm_chart = _render_widget_to_pixmap(chart, QSize(560, 260))
    assert not pm_chart.isNull()
    assert _count_non_transparent_pixels(pm_chart) > 200
    assert "9,000" in chart.format_bin_tooltip(3)

    # Empty histogram should never crash
    chart.set_data({}, {})
    pm_empty = _render_widget_to_pixmap(chart, QSize(560, 260))
    assert not pm_empty.isNull()


def test_widget_positional_parent_compatibility(qapp: QApplication) -> None:
    """Verify LaunchPage/MainWindow constructor patterns work seamlessly."""
    host = QWidget()
    bar = ThinProgressBar(host)
    assert bar.parent() is host
    bar.set_accent_color("#38BDF8")
    bar.set_progress(12, 24)
    assert abs(bar.ratio() - 0.5) < 0.02

    sw = ToggleSwitch(host)
    assert sw.parent() is host
    assert sw.isChecked() is False

    logo = StarLogoWidget(size=30, parent=host)
    assert logo.parent() is host
    assert logo.width() == 30


# ---------------------------------------------------------------------------
# 2. SimPage & Isolated Subprocess CRN Ablation
# ---------------------------------------------------------------------------


def test_sim_page_subprocess_crn_ablation_and_isolation(qapp: QApplication, tmp_path: Path) -> None:
    # Bootstrap in-process Universal650State and write unmistakable sentinel values
    from sim.adapter import bootstrap_auto_tower_ex

    bootstrap_auto_tower_ex()
    from custom.climb_tower.auto_tower_ex.state import Universal650State

    orig_share = Universal650State.share_code
    orig_completed = Universal650State.completed_runs
    Universal650State.share_code = "__LIVE_IN_PROCESS_SENTINEL__"
    Universal650State.completed_runs = 777

    page = SimPage(settings_store=None, tokens=DARK_TOKENS, project_root=PROJECT_ROOT)
    try:
        # Calibration profile loaded dynamically on startup
        assert "160" in page.fit_lbl.text() or "实机" in page.fit_lbl.text()

        # Sync preset & toggle a rule so ablation compares full production vs disabled rule
        page.set_preset("water_553", forbidden=("拼刃横扫",), lang="cn")
        page.sw_12f.setChecked(False)

        progress_ticks: list[tuple[int, int]] = []
        summaries: list[dict[str, Any]] = []
        page._runner.progress.connect(lambda d, t: progress_ticks.append((d, t)))
        page.summary_updated.connect(summaries.append)

        started = page.start_simulation(n_runs=20, seed=42, workers=1)
        assert started is True
        assert page.is_running() is True

        ok, _ = _wait_for_signal(page.summary_updated, timeout_ms=30000)
        assert ok is True, f"SimPage subprocess did not finish cleanly: {page.status_lbl.text()}"
        assert page.is_running() is False
        assert len(progress_ticks) >= 2
        assert len(summaries) == 1

        summary = summaries[0]
        for key in ("rainbow_rate", "core_grad_rate", "grad_per_hour", "preset_name"):
            assert key in summary
        assert 0.0 <= summary["rainbow_rate"] <= 1.0
        assert 0.0 <= summary["core_grad_rate"] <= 1.0
        assert summary["grad_per_hour"] >= 0.0

        res = page.last_result()
        assert isinstance(res, dict)
        assert res["n_runs"] == 20
        assert "baseline" in res and "candidate" in res
        assert "calibration_fit" in res
        assert "实机误差" in page.fit_lbl.text() or "通过" in page.fit_lbl.text()

        # Critical invariant: in-process Universal650State was NEVER touched by subprocess!
        assert Universal650State.share_code == "__LIVE_IN_PROCESS_SENTINEL__"
        assert Universal650State.completed_runs == 777

        # Verify report export (.md and .json)
        md_out = page.export_report_to(tmp_path / "sim_report.md")
        json_out = page.export_report_to(tmp_path / "sim_report.json")
        assert md_out.is_file() and "CRN" in md_out.read_text(encoding="utf-8")
        assert json_out.is_file() and '"n_runs": 20' in json_out.read_text(encoding="utf-8")

        # Theme switch + render check
        page.apply_theme(LIGHT_TOKENS)
        pm = _render_widget_to_pixmap(page, QSize(1020, 660))
        assert _count_non_transparent_pixels(pm) > 200
    finally:
        page.cancel_simulation()
        Universal650State.share_code = orig_share
        Universal650State.completed_runs = orig_completed


def test_sim_page_cancel_and_custom_preset(qapp: QApplication) -> None:
    page = SimPage(settings_store=None, tokens=LIGHT_TOKENS, project_root=PROJECT_ROOT)
    try:
        custom_code = "AAAAogAAAHMAAABrzbADZYbJgAAMAGwIABAA"
        page.set_preset(custom_code, forbidden=(), lang="cn")
        # Matches built-in light_721 cleanly
        assert page._active_code == "light_721"

        # Non-builtin synthetic code label fallback
        page.set_preset("CUSTOM_CODE_XYZ", forbidden=("测试禁用",), lang="tw")
        assert "自定义预设" in page.preset_combo.currentText()

        # Start a larger run and cancel cleanly
        page.set_preset("light_721")
        assert page.start_simulation(n_runs=5000, seed=7, workers=1) is True
        cancelled_seen: list[bool] = []
        page._runner.cancelled.connect(lambda: cancelled_seen.append(True))
        QTimer.singleShot(120, page.cancel_simulation)
        ok, _ = _wait_for_signal(page._runner.cancelled, timeout_ms=8000)
        assert ok is True and cancelled_seen == [True]
        assert page.is_running() is False
    finally:
        page.cancel_simulation()


# ---------------------------------------------------------------------------
# 3. RecordsPage (Archive, Filters, Theme/Telemetry/Wallpaper, Async Updater)
# ---------------------------------------------------------------------------


SAMPLE_RECORDS_TEXT = """========================================================================
[2026-12-25 11:20:05] 第 1 条完整纪录 (早退 2 次) | 队伍: 尘沙源初+火垂+缇莉娅 (光) | Lv.32 | 9480分 | 总抓 81
【主秘纹】指引前路的启明星 / 波光漫游 / 星之所向
【潜能】
  尘沙源初 (36抓): 核心(星轨充能, 破晓残响) | 秘法增幅 Lv.6, 极光连携 Lv.6
【音符】(共 194 枚)
  光之音:72 | 技巧之音:48 | 绝招之音:44 | 暴发之音:30
【协奏】
  底表核对(19级): 协奏A Lv.4 | 协奏B Lv.3
【毕业统计】本局毕业后保留预设备选=2级 | 任务内开齐=1/3 | 可毕业=1/3
========================================================================
[2026-12-25 10:05:12] 第 2 条完整纪录 (早退 0 次) | 队伍: 艾蕾+薇洛盛夏+多娜 (水) | Lv.28 | 8120分 | 总抓 72
【主秘纹】飞越青空 / 睡前童话 / 浮光掠影
【潜能】
  艾蕾 (28抓): 核心(海潮之核) | 激流 Lv.5
【音符】(共 162 枚)
  水之音:58 | 强攻之音:40
【协奏】
  底表核对(14级): 协奏C Lv.2
========================================================================
"""


@dataclass
class _FakeCheckResult:
    ok: bool = True
    current_version: str = "2.0.0"
    remote_version: str = "2.1.0"
    update_available: bool = True
    compatible: bool = True
    requires_full_runtime: bool = False
    manifest: Any = field(default_factory=lambda: {"version": "2.1.0"})
    active_mirror: str = "https://github.com/Yukikumo10/StellaSoraAutoTower/releases/latest/download/manifest.json"
    delta_size: int = 512 * 1024
    release_notes: str = "优化离线模拟与界面细节"
    error: str = ""


@dataclass
class _FakeApplyResult:
    ok: bool = True
    previous_version: str = "2.0.0"
    new_version: str = "2.1.0"
    applied_files: list[str] = field(default_factory=lambda: ["gui/pages/sim_page.py"])
    removed_files: list[str] = field(default_factory=list)
    rolled_back: bool = False
    active_mirror: str = "https://github.com/Yukikumo10/StellaSoraAutoTower/releases/latest/download/SuperVita-delta-v2.1.0.zip"
    delta_sha256: str = "a" * 64
    error: str = ""
    needs_restart: bool = True


class _FakeUpdateManager:
    current_version = "2.0.0"
    github_token = ""

    def set_github_token(self, token: str) -> None:
        self.github_token = token

    def check_for_updates(self, timeout: float = 8.0) -> _FakeCheckResult:
        return _FakeCheckResult()

    def download_and_apply_delta(self, manifest: Any, progress_cb=None, timeout: float = 25.0) -> _FakeApplyResult:
        if progress_cb is not None:
            progress_cb(50, 100, "正在校验压缩包 SHA-256...")
            progress_cb(100, 100, "热更新完成")
        self.current_version = "2.1.0"
        return _FakeApplyResult()

    def update_catalog_only(self, progress_cb=None) -> Any:
        if progress_cb is not None:
            progress_cb(5, 5, "底表同步完成")

        @dataclass
        class _CatRes:
            ok: bool = True
            message: str = "底表同步完成：共 42 位旅人"
            error: str = ""

        return _CatRes()


def test_records_page_empty_and_populated_flows(qapp: QApplication, tmp_path: Path) -> None:
    store = SettingsStore(project_root=tmp_path)
    fake_mgr = _FakeUpdateManager()
    page = RecordsPage(
        settings_store=store,
        tokens=LIGHT_TOKENS,
        project_root=tmp_path,
        update_manager=fake_mgr,
    )

    # Empty state loads cleanly
    assert page.record_list.count() == 0
    assert page.telemetry_switch.isChecked() is False  # Default OFF, zero PII
    assert "暂无本地通关纪录" in page.record_preview.toPlainText()

    # Write sample multi-record archive under user_data/records/
    rec_dir = tmp_path / "user_data" / "records"
    rec_dir.mkdir(parents=True, exist_ok=True)
    (rec_dir / "tower8_summary.txt").write_text(SAMPLE_RECORDS_TEXT, encoding="utf-8")

    entries = page.refresh_records()
    assert len(entries) == 2
    assert page.record_list.count() == 2
    assert entries[0].is_rainbow is True
    assert entries[0].score == 9480
    assert entries[1].is_rainbow is False

    # Rainbow filter Lv.31+
    page.rainbow_only_btn.setChecked(True)
    assert page.record_list.count() == 1
    assert "尘沙源初" in page.record_preview.toPlainText()

    # Copy summary
    summary_txt = page.copy_selected_summary()
    assert "9480分" in summary_txt

    # Search filter
    page.rainbow_only_btn.setChecked(False)
    page.search_input.setText("艾蕾")
    assert page.record_list.count() == 1
    assert "8120分" in page.record_preview.toPlainText()
    page.search_input.clear()
    assert page.record_list.count() == 2

    # One-click clear frontend view only (must NOT touch log file on disk)
    rec_file = rec_dir / "tower8_summary.txt"
    orig_disk_bytes = rec_file.read_bytes()
    assert page.restore_records_btn.isHidden() is True
    page.clear_records_btn.click()
    assert page.record_list.count() == 0
    assert rec_file.read_bytes() == orig_disk_bytes
    assert store.records_cleared_before > 0.0
    assert page.restore_records_btn.isHidden() is False
    assert "本地日志文件完好保留" in page.record_preview.toPlainText()
    # Refreshing immediately must keep old cleared records hidden
    assert len(page.refresh_records()) == 0
    # Appending a brand-new record after clearing shows only the new one on refresh
    newer_block = (
        "\n[2099-01-01 00:00:01] 第 3 条完整纪录 (早退 0 次) | 队伍: 猫眼+枫+紫槿 (火) | Lv.35 | 10420分 | 总抓 80\n"
        "【潜能】\n  猫眼 (27抓): 核心(喵神诅咒)\n"
        "========================================================================\n"
    )
    rec_file.write_text(SAMPLE_RECORDS_TEXT + newer_block, encoding="utf-8")
    after_new = page.refresh_records()
    assert len(after_new) == 1
    assert after_new[0].score == 10420
    # Restoring brings back all 3 records from the untouched log file
    page.restore_records_btn.click()
    assert page.record_list.count() == 3
    assert store.records_cleared_before == 0.0
    assert page.restore_records_btn.isHidden() is True

    # Theme & telemetry toggles
    themes_seen: list[str] = []
    page.theme_changed.connect(themes_seen.append)
    page.dark_theme_btn.click()
    assert themes_seen == ["dark"]
    assert store.theme == "dark"

    page.telemetry_switch.setChecked(True)
    assert store.enable_telemetry is True
    page.telemetry_switch.setChecked(False)
    assert store.enable_telemetry is False

    # Wallpaper copy & clear
    sample_png = tmp_path / "source_bg.png"
    img = QImage(32, 32, QImage.Format.Format_ARGB32)
    img.fill(QColor("#38BDF8"))
    assert img.save(str(sample_png), "PNG")

    wp_events: list[str] = []
    page.wallpaper_changed.connect(wp_events.append)
    saved_wp = page.set_wallpaper_from_path(sample_png)
    assert Path(saved_wp).is_file()
    assert Path(saved_wp).parent == (tmp_path / "user_data" / "wallpaper")
    assert wp_events[-1] == saved_wp
    assert store.optional_wallpaper_path == "user_data/wallpaper/source_bg.png"

    page.clear_wallpaper()
    assert wp_events[-1] == ""
    assert store.optional_wallpaper_path == ""

    # Async updater check & apply via QThread (no yukikumo.top badge)
    assert not hasattr(page, "mirror_badge")
    assert "yukikumo.top" not in page.upd_status_lbl.text()

    assert page.check_for_updates() is True
    assert page.wait_for_updater(5000) is True
    qapp.processEvents()
    assert "2.1.0" in page.upd_status_lbl.text()

    assert page.apply_delta_update() is True
    assert page.wait_for_updater(5000) is True
    qapp.processEvents()
    assert "v2.1.0" in page.version_badge.text()
    assert "校验通过" in page.sha_badge.text()

    # Render cleanly in both themes
    for tok in (LIGHT_TOKENS, DARK_TOKENS):
        page.apply_theme(tok)
        pm = _render_widget_to_pixmap(page, QSize(1020, 680))
        assert _count_non_transparent_pixels(pm) > 200


def test_scan_local_records_ignores_plain_debug_logs(tmp_path: Path) -> None:
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    (logs_dir / "debug_noise.log").write_text(
        "2026-12-25 02:35:04|DEBUG|utils.dev_config|-|agent配置文件不存在\n" * 10,
        encoding="utf-8",
    )
    assert scan_local_records(tmp_path) == []


def test_scan_local_records_finds_default_auto_tower_ex_log_path(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Regression for BUG-P2-2: default production path logs/auto_tower_ex/爬塔纪录日志.txt must load."""
    default_dir = tmp_path / "logs" / "auto_tower_ex"
    default_dir.mkdir(parents=True, exist_ok=True)
    default_log = default_dir / "爬塔纪录日志.txt"
    default_log.write_text(SAMPLE_RECORDS_TEXT, encoding="utf-8")
    # Ensure non-text checkpoint/trace files in the same directory are ignored cleanly
    (default_dir / "u650_checkpoint.json").write_text('{"in_progress": false}', encoding="utf-8")

    entries = scan_local_records(tmp_path)
    assert len(entries) == 2
    assert entries[0].score == 9480
    assert entries[0].is_rainbow is True
    assert Path(entries[0].source_path) == default_log

    page = RecordsPage(settings_store=None, tokens=LIGHT_TOKENS, project_root=tmp_path)
    assert page.record_list.count() == 2
    assert "尘沙源初" in page.record_preview.toPlainText()


# ---------------------------------------------------------------------------
# 4. Full MainWindow Smoke Test (All 3 Pages × Both Themes)
# ---------------------------------------------------------------------------


def test_main_window_full_smoke_all_pages_both_themes(qapp: QApplication, tmp_path: Path) -> None:
    from gui.main_window import MainWindow

    store = SettingsStore(project_root=tmp_path)
    win = MainWindow(
        settings_store=store,
        initial_theme="light",
        initial_page="launch",
        persist_theme_override=False,
    )
    try:
        assert win.windowTitle() == "SuperVita"
        assert win._header_title.text().startswith("SuperVita · v")
        # Offline Simulator tab is intentionally removed from desktop UI; LaunchPage shows preset guide card
        assert not hasattr(win, "sim_page")
        assert "sim" not in win._page_indices
        assert win.launch_page._guide_title_lbl.text() == "预设标法说明"
        assert isinstance(win.records_page, RecordsPage)

        for theme_name in ("light", "dark"):
            win.set_theme(theme_name)
            for page_key in ("launch", "live", "records"):
                win.switch_page(page_key)
                qapp.processEvents()
                assert win.current_page_key() == page_key
                pm = _render_widget_to_pixmap(win, QSize(1280, 720))
                assert not pm.isNull()
                assert _count_non_transparent_pixels(pm) > 500

        # Cross-page signal integration check: RecordsPage theme switch updates MainWindow
        win.records_page.light_theme_btn.click()
        qapp.processEvents()
        assert win._tokens.name == "light"
    finally:
        win.close()
        qapp.processEvents()


def test_launch_page_custom_adb_target_persists_after_refresh(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Regression for BUG-P2-3: typing custom ADB address after refresh_windows must persist."""
    from gui.pages.launch_page import LaunchPage

    class _StubEngine:
        def discover_windows(self):
            return [{"window_name": "StellaSora", "hwnd": 0x1234}]

        def discover_adb_devices(self):
            return []

    store = SettingsStore(project_root=tmp_path)
    lp = LaunchPage(settings_store=store, engine=_StubEngine(), tokens=LIGHT_TOKENS)
    lp.refresh_windows()
    # Initially auto-selected discovered window HWND
    assert store.get("hwnd_or_addr") == str(0x1234)

    # Typing a custom ADB address must save the typed text, NOT overwrite with stale itemData(0)
    lp._target_combo.setCurrentText("127.0.0.1:16384")
    qapp.processEvents()
    assert store.get("hwnd_or_addr") == "127.0.0.1:16384"

    # Re-selecting the actual discovered dropdown label restores its itemData cleanly
    lp._target_combo.setCurrentText(lp._target_combo.itemText(0))
    qapp.processEvents()
    assert store.get("hwnd_or_addr") == str(0x1234)


def test_main_window_close_event_cancels_sim_and_joins_updater(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Regression for BUG-P2-4: MainWindow.closeEvent joins RecordsPage QThread cleanly."""
    import time

    from gui.main_window import MainWindow

    class _SlowCheckManager(_FakeUpdateManager):
        def __init__(self) -> None:
            self.finished_flag = False

        def check_for_updates(self, timeout: float = 8.0) -> _FakeCheckResult:
            time.sleep(0.15)
            self.finished_flag = True
            return _FakeCheckResult()

    store = SettingsStore(project_root=tmp_path)
    win = MainWindow(
        settings_store=store,
        initial_theme="dark",
        initial_page="records",
        persist_theme_override=False,
    )
    slow_mgr = _SlowCheckManager()
    win.records_page._update_manager = slow_mgr

    try:
        assert win.records_page.check_for_updates() is True
        upd_thread = win.records_page._updater_thread
        assert upd_thread is not None

        win.close()
        qapp.processEvents()

        assert slow_mgr.finished_flag is True
        try:
            assert upd_thread.isRunning() is False
        except RuntimeError:
            pass  # Already deleted via deleteLater after finishing cleanly
    finally:
        win.records_page.wait_for_updater(1500)
        qapp.processEvents()


def test_editable_saved_presets_crud_persistence_and_launch_page(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Fresh LaunchPage starts with zero default presets and supports full saved-preset CRUD + dialog validation."""
    from gui.pages import launch_page as lp_mod
    from gui.pages.launch_page import LaunchPage, PresetEditorDialog
    from gui.settings_store import DEFAULT_PRESET_CODE, build_default_saved_presets
    from sim.data_loader import BENCHMARK_PRESETS

    assert DEFAULT_PRESET_CODE == ""
    assert build_default_saved_presets() == []
    assert not hasattr(lp_mod, "QUICK_PRESETS")

    store = SettingsStore(project_root=tmp_path)
    assert store.preset_code == ""
    assert store.saved_presets == []

    lp = LaunchPage(settings_store=store, tokens=LIGHT_TOKENS)
    assert lp._preset_buttons == {}
    assert lp._team is None
    assert not hasattr(lp, "_on_reset_default_presets")

    # 1. Add two custom presets (one with party_index=2 & forbidden potential)
    water_code = str(BENCHMARK_PRESETS["water_553"]["code"])
    light_code = str(BENCHMARK_PRESETS["light_721"]["code"])
    p_first = store.add_saved_preset("我的光队", light_code)
    created = store.add_saved_preset("我的水队", water_code, forbidden="拼刃横扫", party_index=2)
    lp._rebuild_preset_bar()
    assert p_first["id"] in lp._preset_buttons
    assert created["id"] in lp._preset_buttons
    assert len(lp._preset_buttons) == 2

    # 2. Clicking the custom preset applies code, forbidden, AND party_index=2
    lp._preset_buttons[created["id"]].click()
    qapp.processEvents()
    assert lp._code_edit.text() == water_code
    assert lp._forbidden_edit.text() == "拼刃横扫"
    assert store.party_index == 2
    assert lp._preset_buttons[created["id"]].isChecked() is True

    # 3. Reorder custom preset left by 1
    assert lp.move_saved_preset(created["id"], -1) is True
    assert store.saved_presets[0]["id"] == created["id"]

    # 4. Overwrite an existing preset with current input
    lp._code_edit.setText(light_code)
    lp._forbidden_edit.setText("测试禁用")
    qapp.processEvents()
    assert lp.overwrite_saved_preset_with_current(created["id"]) is True
    updated = lp._find_saved_preset(created["id"])
    assert updated is not None and updated["code"] == light_code and updated["forbidden"] == "测试禁用"

    # 5. Delete ALL presets -> persists empty list cleanly across fresh SettingsStore reload
    for item in list(store.saved_presets):
        assert lp.delete_saved_preset(item["id"]) is True
    assert store.saved_presets == []
    assert lp._preset_buttons == {}

    reloaded = SettingsStore(project_root=tmp_path)
    assert reloaded.saved_presets == []

    # 6. PresetEditorDialog live validation rejects invalid code and accepts valid code
    dlg = PresetEditorDialog(
        title="测试编辑",
        name="自用光队",
        code="NOT_A_VALID_CODE",
        lang="cn",
        tokens=DARK_TOKENS,
    )
    assert dlg._save_btn.isEnabled() is False
    dlg._code_edit.setText(light_code)
    qapp.processEvents()
    assert dlg._save_btn.isEnabled() is True
    vals = dlg.result_values()
    assert vals["name"] == "自用光队"
    assert vals["code"] == light_code
    dlg.close()
    lp.close()


def test_launch_page_empty_and_invalid_preset_state_machine_and_running_guard(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Zero built-in presets: clean empty/invalid preview states, no reset-defaults menu, and 500ms timer guard."""
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QMenu

    from gui.pages.launch_page import LaunchPage
    from sim.data_loader import BENCHMARK_PRESETS

    store = SettingsStore(project_root=tmp_path)
    assert store.preset_code == ""
    assert store.saved_presets == []

    lp = LaunchPage(settings_store=store, tokens=LIGHT_TOKENS)
    try:
        # 1. Fresh empty state
        assert lp._team is None
        assert lp._valid_badge.objectName() == "BadgeMuted"
        assert lp._valid_badge.text() == "待填入预设码"
        assert lp._start_btn.isEnabled() is False
        assert lp._resume_btn.isEnabled() is False
        assert lp._preset_buttons == {}
        assert lp._trekker_cards[0]._title_lbl.text() == "主控旅人 · 待解析"
        assert lp._trekker_cards[1]._title_lbl.text() == "援护旅人 1 · 待解析"
        assert lp._trekker_cards[2]._title_lbl.text() == "援护旅人 2 · 待解析"
        assert all(len(c._chips) == 0 for c in lp._trekker_cards)
        assert lp._notes_meta_lbl.text() == "待解析预设"
        assert lp._concerto_chips == []
        assert lp._note_bars == []
        assert "恢复默认" not in lp._add_preset_btn.toolTip()

        # Verify right-click context menu on '+ 收藏' has no '恢复默认示例预设' entry
        from gui.pages import launch_page as lp_mod

        captured_menu_texts: list[str] = []

        class _CapturingMenu(QMenu):
            def exec(self, *_args, **_kwargs):  # type: ignore[override]
                captured_menu_texts.extend(act.text() for act in self.actions() if not act.isSeparator())
                return None

        monkeypatch.setattr(lp_mod, "QMenu", _CapturingMenu)
        lp._on_add_preset_context_menu(QPoint(0, 0))
        assert captured_menu_texts == ["新增自定义预设…"]

        # Theme switch in empty state renders cleanly without error
        for tok in (DARK_TOKENS, LIGHT_TOKENS):
            lp.apply_theme(tok)
            pm = _render_widget_to_pixmap(lp, QSize(1072, 680))
            assert _count_non_transparent_pixels(pm) > 200

        # 2. Running-state 500ms timer guard while _team is None
        lp.set_running_state(False)
        assert lp._start_btn.isEnabled() is False
        assert lp._resume_btn.isEnabled() is False

        lp.set_running_state(True)
        assert lp._start_btn.text() == "查看监控"
        assert lp._start_btn.isEnabled() is True
        assert lp._resume_btn.isEnabled() is False

        lp.set_running_state(False)
        assert lp._start_btn.text() == "开始爬塔"
        assert lp._start_btn.isEnabled() is False
        assert lp._resume_btn.isEnabled() is False

        # 3. Pasting a valid 59B ShareCode populates cards, chips, bars, and enables both buttons
        code_59b = str(BENCHMARK_PRESETS["balanced_444"]["code"])
        lp._code_edit.setText(code_59b)
        qapp.processEvents()
        assert lp._team is not None
        assert lp._valid_badge.objectName() == "BadgeSuccess"
        assert lp._start_btn.isEnabled() is True
        assert lp._resume_btn.isEnabled() is True
        assert all(len(c._chips) > 0 for c in lp._trekker_cards)
        assert len(lp._concerto_chips) == 6
        assert len(lp._note_bars) >= 3

        # 4. Clearing _code_edit back to "" wipes preview and disables both buttons
        lp._code_edit.setText("")
        qapp.processEvents()
        assert lp._team is None
        assert lp._valid_badge.objectName() == "BadgeMuted"
        assert lp._valid_badge.text() == "待填入预设码"
        assert lp._start_btn.isEnabled() is False
        assert lp._resume_btn.isEnabled() is False
        assert lp._trekker_cards[0]._title_lbl.text() == "主控旅人 · 待解析"
        assert lp._trekker_cards[1]._title_lbl.text() == "援护旅人 1 · 待解析"
        assert lp._trekker_cards[2]._title_lbl.text() == "援护旅人 2 · 待解析"
        assert all(len(c._chips) == 0 for c in lp._trekker_cards)
        assert lp._concerto_chips == []
        assert lp._note_bars == []
        assert lp._notes_meta_lbl.text() == "待解析预设"

        # 5. Typing invalid non-empty string shows BadgeDanger and keeps cards cleared & buttons disabled
        saved_valid = store.add_saved_preset("有效预设保护测试", code_59b)
        lp._rebuild_preset_bar()
        lp._code_edit.setText("BAD_CODE")
        qapp.processEvents()
        assert lp._team is None
        assert lp._valid_badge.objectName() == "BadgeDanger"
        assert lp._valid_badge.text() == "无效预设码"
        assert lp._start_btn.isEnabled() is False
        assert lp._resume_btn.isEnabled() is False
        assert all(len(c._chips) == 0 for c in lp._trekker_cards)
        assert lp._concerto_chips == []
        assert lp._note_bars == []
        # Public guard: overwrite_saved_preset_with_current must refuse invalid ShareCodes when _team is None
        assert lp.overwrite_saved_preset_with_current(saved_valid["id"]) is False
        kept_entry = lp._find_saved_preset(saved_valid["id"])
        assert kept_entry is not None and kept_entry["code"] == code_59b
        lp.set_running_state(False)
        assert lp._start_btn.isEnabled() is False
        assert lp._resume_btn.isEnabled() is False
    finally:
        lp.close()


def test_launch_page_27b_discless_code_does_not_fabricate_harmony_bars(
    qapp: QApplication, tmp_path: Path
) -> None:
    """27B ShareCodes without disc IDs must clearly show auto-detect notice instead of fake fallback bars."""
    from gui.pages.launch_page import LaunchPage
    from sim.data_loader import BENCHMARK_PRESETS

    store = SettingsStore(project_root=tmp_path)
    lp = LaunchPage(settings_store=store, tokens=DARK_TOKENS)

    # 27B hybrid code without disc IDs
    code_27b = "AAAAoAAAAIkAAACFMAbDYEjMMANsADAAU2wA"
    lp._code_edit.setText(code_27b)
    qapp.processEvents()
    assert lp._team is not None
    assert lp._team.has_explicit_discs is False
    assert lp._note_bars == []
    assert "无秘纹" in lp._notes_meta_lbl.text()
    assert "无预设秘纹" in lp._sim_foot_hint.text()

    # 59B code with explicit 3 Main Discs renders real harmony note bars
    code_59b = str(BENCHMARK_PRESETS["balanced_444"]["code"])
    lp._code_edit.setText(code_59b)
    qapp.processEvents()
    assert lp._team is not None
    assert lp._team.has_explicit_discs is True
    assert len(lp._note_bars) >= 3
    assert "种核心音符" in lp._notes_meta_lbl.text()
    assert "3 张主秘纹" in lp._sim_foot_hint.text()


def test_launch_page_many_presets_overflow_no_clip_and_wheel_scroll(
    qapp: QApplication, tmp_path: Path
) -> None:
    """12+ saved presets must never clip chip height, keep '+ 收藏' visible, show overflow button, and wheel-scroll."""
    from PySide6.QtCore import QPoint, QPointF
    from PySide6.QtGui import QWheelEvent

    from gui.pages.launch_page import LaunchPage
    from sim.data_loader import BENCHMARK_PRESETS

    store = SettingsStore(project_root=tmp_path)
    code = str(BENCHMARK_PRESETS["light_721"]["code"])
    many = [
        {"id": f"p{i}", "name": f"测试预设队伍{i}", "code": code, "forbidden": "", "party_index": None}
        for i in range(1, 13)
    ]
    store.set("saved_presets", many)

    lp = LaunchPage(settings_store=store, tokens=DARK_TOKENS)
    lp.resize(1072, 680)
    lp.show()
    for _ in range(5):
        qapp.processEvents()

    try:
        # 1. Zero vertical clipping (viewport height >= chip button height)
        first_btn = lp._preset_buttons["p1"]
        assert lp._preset_scroll.viewport().height() >= first_btn.height()

        # 2. Overflow detected -> '全部 12 ▾' shown AND '+ 收藏' stays visible inside LaunchPage width
        assert lp._preset_scroll.is_overflowing() is True
        assert lp._more_presets_btn.isVisible() is True
        assert "12" in lp._more_presets_btn.text()
        assert lp._add_preset_btn.isVisible() is True
        add_right_x = lp._add_preset_btn.mapTo(lp, QPoint(lp._add_preset_btn.width(), 0)).x()
        assert add_right_x < lp.width()

        # 3. Standard vertical mouse wheel smoothly scrolls horizontal preset strip
        hbar = lp._preset_scroll.horizontalScrollBar()
        assert hbar.value() == 0
        wheel_evt = QWheelEvent(
            QPointF(20.0, 16.0),
            QPointF(20.0, 16.0),
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        lp._preset_scroll.wheelEvent(wheel_evt)
        assert wheel_evt.isAccepted() is True
        assert hbar.value() > 0
    finally:
        lp.close()


def test_records_page_auto_update_switches_github_token_and_auto_apply(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Auto-check/auto-install switches couple cleanly, GitHub Token masks/persists, and auto-apply respects live runs."""
    from PySide6.QtWidgets import QLineEdit

    store = SettingsStore(project_root=tmp_path)
    fake_mgr = _FakeUpdateManager()
    live_active = {"running": True}

    page = RecordsPage(
        settings_store=store,
        tokens=DARK_TOKENS,
        project_root=tmp_path,
        update_manager=fake_mgr,
        is_live_run_active_cb=lambda: live_active["running"],
    )

    # Defaults: auto-check ON, auto-install OFF, token masked & empty
    assert page.auto_check_switch.isChecked() is True
    assert page.auto_install_switch.isChecked() is False
    assert page.github_token_edit.echoMode() == QLineEdit.EchoMode.Password

    # Toggle coupling: turning auto-check OFF also disables auto-install; turning auto-install ON enables auto-check
    page.auto_install_switch.setChecked(True)
    assert store.auto_install_update is True
    assert store.auto_check_update is True

    page.auto_check_switch.setChecked(False)
    assert page.auto_install_switch.isChecked() is False
    assert store.auto_check_update is False
    assert store.auto_install_update is False

    page.auto_install_switch.setChecked(True)
    assert page.auto_check_switch.isChecked() is True
    assert store.auto_check_update is True
    assert store.auto_install_update is True

    # GitHub token input persists and propagates to UpdateManager + show/hide toggle works
    page.github_token_edit.setText("  demo_token_abc123  ")
    assert store.github_token == "demo_token_abc123"
    assert fake_mgr.github_token == "demo_token_abc123"
    page.toggle_token_vis_btn.setChecked(True)
    assert page.github_token_edit.echoMode() == QLineEdit.EchoMode.Normal
    page.toggle_token_vis_btn.setChecked(False)
    assert page.github_token_edit.echoMode() == QLineEdit.EchoMode.Password

    # Auto-check while live climb-tower run is active must NOT auto-apply
    assert page.check_for_updates(auto_triggered=True) is True
    assert page.wait_for_updater(5000) is True
    for _ in range(5):
        qapp.processEvents()
    assert page.version_badge.text() == "v2.0.0"

    # Once idle, auto-check with auto-install ON automatically chains into apply_delta_update!
    live_active["running"] = False
    applied_versions: list[str] = []
    page.auto_update_applied_signal.connect(applied_versions.append)

    assert page.check_for_updates(auto_triggered=True) is True
    assert page.wait_for_updater(5000) is True
    for _ in range(8):
        qapp.processEvents()
    assert page.wait_for_updater(5000) is True
    for _ in range(8):
        qapp.processEvents()

    assert applied_versions == ["2.1.0"]
    assert page.version_badge.text() == "v2.1.0"
    assert "自动更新完成" in page.upd_status_lbl.text()


def test_launch_page_loop_count_visible_on_top_bar_and_defaults_to_one(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Loop count spinbox must live directly on the top action bar and default to 1 run."""
    from gui.pages.launch_page import LaunchPage

    store = SettingsStore(project_root=tmp_path)
    assert store.get("loop_count") == 1

    lp = LaunchPage(settings_store=store, tokens=DARK_TOKENS)
    lp.resize(1072, 680)
    lp.show()
    qapp.processEvents()
    try:
        assert lp._drawer.isVisible() is False
        assert lp._loop_spin.isVisible() is True
        assert lp._loop_spin.value() == 1
        assert lp.build_run_config(resume=False).loop_count == 1

        lp._loop_spin.setValue(3)
        qapp.processEvents()
        assert store.get("loop_count") == 3
        assert lp.build_run_config(resume=False).loop_count == 3
    finally:
        lp.close()


def test_aspect_ratio_badge_warning_dialog_and_hard_block(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Non-16:9 Win32 windows show red badge, copyable launch-arg dialog with confirm-only button, and block start."""
    from gui.main_window import AspectRatioWarningDialog, MainWindow
    from runtime.maa_engine import UNITY_16_9_LAUNCH_ARGS, inspect_game_aspect_ratio

    class _StubEngine:
        def __init__(self, aspect: dict[str, Any]) -> None:
            self.aspect = aspect
            self.started_configs: list[Any] = []
            self.status: dict[str, Any] = {
                "running": False,
                "stopping": False,
                "phase": "idle",
                "current_node": "",
                "floor": "",
                "last_error": "",
            }
            from runtime.state_bridge import StateBridge

            self.state_bridge = StateBridge()

        def discover_windows(self) -> list[dict[str, Any]]:
            return [
                {
                    "hwnd": 0x1234,
                    "class_name": "UnityWndClass",
                    "window_name": "xtlr",
                    "client_width": self.aspect["width"],
                    "client_height": self.aspect["height"],
                    "aspect": dict(self.aspect),
                }
            ]

        def discover_adb_devices(self) -> list[dict[str, Any]]:
            return []

        def inspect_target_window(self, config: Any) -> dict[str, Any] | None:
            return {**self.aspect, "hwnd": 0x1234, "window_name": "xtlr"}

        def start(self, config: Any) -> bool:
            self.started_configs.append(config)
            return True

        def stop(self, wait_timeout: float = 1.5) -> bool:
            return True

    # 1. Dialog UI: single confirm button, no continue-anyway button, copy button copies exact Unity args
    asp_16_10 = inspect_game_aspect_ratio(2560, 1600)
    dlg = AspectRatioWarningDialog(asp_16_10, tokens=DARK_TOKENS)
    try:
        assert not hasattr(dlg, "continue_btn")
        assert dlg.confirm_btn.text() == "确认"
        assert dlg.args_edit.text() == UNITY_16_9_LAUNCH_ARGS
        dlg.copy_btn.click()
        assert QApplication.clipboard().text() == UNITY_16_9_LAUNCH_ARGS
        assert dlg.copy_btn.text() == "已复制"
    finally:
        dlg.close()

    # 2. LaunchPage badge & MainWindow hard block on 16:10, allow on 16:9
    store = SettingsStore(project_root=tmp_path)
    stub = _StubEngine(asp_16_10)
    win = MainWindow(
        settings_store=store,
        engine=stub,  # type: ignore[arg-type]
        initial_theme="dark",
        is_admin_fn=lambda: True,
    )
    warned: list[dict[str, Any]] = []
    win._show_non_16_9_warning = lambda info: warned.append(info)  # type: ignore[method-assign]
    try:
        win.launch_page.refresh_windows()
        assert win.launch_page._win_status_lbl.objectName() == "BadgeDanger"
        assert "非16:9" in win.launch_page._win_status_lbl.text()
        assert "2560×1600" in win.launch_page._win_status_lbl.text()

        cfg = win.launch_page.build_run_config(resume=False)
        win._on_start_run(cfg)
        assert len(warned) == 1
        assert warned[0]["ratio_label"] == "16:10"
        assert stub.started_configs == []

        # Switch to 16:9 -> badge turns green and start succeeds
        stub.aspect = inspect_game_aspect_ratio(1280, 720)
        win.launch_page.refresh_windows()
        assert win.launch_page._win_status_lbl.objectName() == "BadgeSuccess"
        assert "1280×720" in win.launch_page._win_status_lbl.text()

        win._on_start_run(cfg)
        assert len(stub.started_configs) == 1
    finally:
        win.close()


def test_on_demand_admin_elevation_for_win32_and_adb_bypass(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Win32 prompts on-demand UAC elevation when non-admin; ADB bypasses elevation completely."""
    from gui.main_window import AdminElevationDialog, MainWindow
    from runtime.maa_engine import inspect_game_aspect_ratio

    class _StubEngine:
        def __init__(self) -> None:
            self.started_configs: list[Any] = []
            self.status: dict[str, Any] = {
                "running": False,
                "stopping": False,
                "phase": "idle",
                "current_node": "",
                "floor": "",
                "last_error": "",
            }
            from runtime.state_bridge import StateBridge

            self.state_bridge = StateBridge()

        def discover_windows(self) -> list[dict[str, Any]]:
            return []

        def discover_adb_devices(self) -> list[dict[str, Any]]:
            return []

        def inspect_target_window(self, config: Any) -> dict[str, Any] | None:
            if config.controller_type in ("win32_bg", "win32_fg"):
                return {**inspect_game_aspect_ratio(1280, 720), "hwnd": 0x1234, "window_name": "xtlr"}
            return None

        def start(self, config: Any) -> bool:
            self.started_configs.append(config)
            return True

        def stop(self, wait_timeout: float = 1.5) -> bool:
            return True

    # 1. Dialog widgets exist with crisp Chinese copy
    dlg = AdminElevationDialog(tokens=DARK_TOKENS)
    try:
        assert dlg.elevate_btn.text() == "以管理员身份重启"
        assert dlg.cancel_btn.text() == "取消"
    finally:
        dlg.close()

    # 2. Non-admin + Win32 -> pill visible, start blocked & prompts elevation; ADB hides pill & starts directly
    store = SettingsStore(project_root=tmp_path)
    stub = _StubEngine()
    relaunch_calls: list[Path] = []
    win = MainWindow(
        settings_store=store,
        engine=stub,  # type: ignore[arg-type]
        initial_theme="dark",
        is_admin_fn=lambda: False,
        relaunch_admin_fn=lambda root: (relaunch_calls.append(root) or True, ""),
    )
    prompted = {"count": 0, "accept": False}
    win._prompt_admin_elevation = lambda: (prompted.__setitem__("count", prompted["count"] + 1) or prompted["accept"])  # type: ignore[method-assign]
    try:
        assert win.launch_page._admin_hint_btn.isHidden() is False

        # Cancel elevation -> never starts Win32, does not relaunch
        cfg_win32 = win.launch_page.build_run_config(resume=False)
        win._on_start_run(cfg_win32)
        assert prompted["count"] == 1
        assert stub.started_configs == []
        assert relaunch_calls == []

        # Switch to ADB -> non-admin pill hides, start runs directly without UAC prompt
        adb_idx = win.launch_page._controller_combo.findData("adb")
        win.launch_page._controller_combo.setCurrentIndex(adb_idx)
        qapp.processEvents()
        assert win.launch_page._admin_hint_btn.isHidden() is True

        cfg_adb = win.launch_page.build_run_config(resume=False)
        win._on_start_run(cfg_adb)
        assert prompted["count"] == 1
        assert len(stub.started_configs) == 1

        # Accept elevation on Win32 -> triggers relaunch_admin_fn and never starts un-elevated
        prompted["accept"] = True
        win._on_start_run(cfg_win32)
        assert prompted["count"] == 2
        assert len(relaunch_calls) == 1
        assert len(stub.started_configs) == 1
    finally:
        win.close()


def test_launch_page_three_tier_concerto_chips_27b_input_and_preset_persistence(
    qapp: QApplication, tmp_path: Path
) -> None:
    """59B concerto chips cycle default -> boost -> suppress -> default, sync with 27B/drawer, and persist in presets."""
    from gui.pages.launch_page import LaunchPage
    from sim.data_loader import BENCHMARK_PRESETS

    store = SettingsStore(project_root=tmp_path)
    lp = LaunchPage(settings_store=store, tokens=LIGHT_TOKENS)

    # 1. Load 59B preset -> 6 interactive concerto chips start at ConcertoChipDefault
    fire_code = str(BENCHMARK_PRESETS["balanced_444"]["code"])
    lp._code_edit.setText(fire_code)
    qapp.processEvents()
    assert len(lp._concerto_chips) == 6
    btn0, name0, _disc0, _bw0, _mels0 = lp._concerto_chips[0]
    btn4, name4, _disc4, _bw4, _mels4 = lp._concerto_chips[4]
    assert btn0.objectName() == "ConcertoChipDefault"
    assert btn0.text() == name0
    assert lp._reset_harmony_btn.isHidden() is True

    # 2. Left-click cycles: Default -> ★ Boost -> ↓ Suppress -> Default
    btn0.click()
    qapp.processEvents()
    assert btn0.objectName() == "ConcertoChipBoost"
    assert btn0.text() == f"★ {name0}"
    assert store.harmony_overrides == {name0: "boost"}
    assert f"+{name0}" in lp._harmony_override_edit.text()
    assert lp._reset_harmony_btn.isHidden() is False

    btn0.click()
    qapp.processEvents()
    assert btn0.objectName() == "ConcertoChipSuppress"
    assert btn0.text() == f"↓ {name0}"
    assert store.harmony_overrides == {name0: "suppress"}
    assert f"-{name0}" in lp._harmony_override_edit.text()

    btn0.click()
    qapp.processEvents()
    assert btn0.objectName() == "ConcertoChipDefault"
    assert store.harmony_overrides == {}
    assert lp._reset_harmony_btn.isHidden() is True

    # 3. Combine Boost + Suppress, verify RunConfig & saved preset persistence
    btn0.click()  # boost
    btn4.click()  # boost
    btn4.click()  # suppress
    qapp.processEvents()
    expected_ov = {name0: "boost", name4: "suppress"}
    assert store.harmony_overrides == expected_ov
    run_cfg = lp.build_run_config(resume=False)
    assert run_cfg.harmony_overrides == expected_ov

    saved = store.add_saved_preset(
        "火队调权测试",
        fire_code,
        harmony_overrides=store.harmony_overrides,
    )
    water_saved = store.add_saved_preset(
        "水队对照测试",
        str(BENCHMARK_PRESETS["water_553"]["code"]),
    )
    lp._rebuild_preset_bar()
    assert "协奏调权：" in lp._preset_buttons[saved["id"]].toolTip()

    # Switching to another saved preset without overrides clears overrides; switching back restores chip states!
    lp._apply_saved_preset(water_saved["id"])
    qapp.processEvents()
    assert store.harmony_overrides == {}

    lp._apply_saved_preset(saved["id"])
    qapp.processEvents()
    assert store.harmony_overrides == expected_ov
    assert lp._concerto_chips[0][0].objectName() == "ConcertoChipBoost"
    assert lp._concerto_chips[4][0].objectName() == "ConcertoChipSuppress"

    # Reload SettingsStore from disk -> saved preset & active harmony_overrides survive cleanly
    reloaded = SettingsStore(project_root=tmp_path)
    assert reloaded.harmony_overrides == expected_ov
    reloaded_preset = next(p for p in reloaded.saved_presets if p["id"] == saved["id"])
    assert reloaded_preset["harmony_overrides"] == expected_ov

    # Reset button clears everything
    lp._reset_harmony_btn.click()
    qapp.processEvents()
    assert store.harmony_overrides == {}
    assert lp._concerto_chips[0][0].objectName() == "ConcertoChipDefault"

    # 4. 27B discless preset renders inline override input synced with drawer & store
    light_code = str(BENCHMARK_PRESETS["light_721"]["code"])
    lp._code_edit.setText(light_code)
    qapp.processEvents()
    assert lp._concerto_chips == []
    assert lp._inline_27b_harmony_edit is not None
    lp._inline_27b_harmony_edit.setText("+开拓明日, -开始对话")
    qapp.processEvents()
    assert store.harmony_overrides == {"开拓明日": "boost", "开始对话": "suppress"}
    assert lp._harmony_override_edit.text() == "+开拓明日, -开始对话"


def test_launch_page_4star_disc_cross_lang_preset_sync_stale_meta_and_live_width(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Verify 4-star parent mapping, cross-lang chip sync, preset override matching, stale label, and LivePage width."""
    from gui.pages.launch_page import LaunchPage
    from gui.pages.live_page import LivePage
    from runtime.state_bridge import StateBridge
    from sim.data_loader import BENCHMARK_PRESETS, encode_share_code, load_team_from_share_code

    # 1. 4-star + two 5-star discs (5 concertos): exact parent disc mapping & sibling expansion
    fire_team = load_team_from_share_code(BENCHMARK_PRESETS["balanced_444"]["code"], lang="cn")
    cids = [t.id for t in fire_team.trekkers]
    blocks = [([0, 1], [6, 6, 6, 6, 0, 0, 0, 0, 0, 0, 0, 0]) for _ in range(3)]
    code_4star = encode_share_code(cids, blocks, main_disc_ids=[213005, 214054, 214053])

    store = SettingsStore(project_root=tmp_path)
    store.set("preset_code", code_4star, auto_save=True)
    lp = LaunchPage(settings_store=store, tokens=LIGHT_TOKENS)
    try:
        assert lp._team is not None
        assert lp._team.concerto_disc_indices == (0, 1, 1, 2, 2)
        assert len(lp._concerto_chips) == 5
        # Chip 2 ('交响乐盒') belongs to disc 1 ('微小的乐园'), NOT disc 2 ('欢聚时刻')
        assert lp._concerto_chips[1][2] == lp._team.main_disc_names[1]
        assert lp._concerto_chips[2][2] == lp._team.main_disc_names[1]
        assert lp._concerto_chips[3][2] == lp._team.main_disc_names[2]

        # Parent-disc override on disc 1 ('微小的乐园'), then clicking chip 2 expands ONLY sibling chip 1
        lp._harmony_override_edit.setText(f"+{lp._team.main_disc_names[1]}")
        qapp.processEvents()
        assert lp._concerto_chips[1][0].objectName() == "ConcertoChipBoost"
        assert lp._concerto_chips[2][0].objectName() == "ConcertoChipBoost"
        assert lp._concerto_chips[3][0].objectName() == "ConcertoChipDefault"

        lp._concerto_chips[2][0].click()  # boost -> suppress
        qapp.processEvents()
        assert lp._concerto_chips[1][0].objectName() == "ConcertoChipBoost"
        assert lp._concerto_chips[2][0].objectName() == "ConcertoChipSuppress"
        assert lp._concerto_chips[3][0].objectName() == "ConcertoChipDefault"

        # 2. Cross-language switch (CN -> EN) keeps chip state synced & clicking replaces CN key cleanly
        fire_code = str(BENCHMARK_PRESETS["balanced_444"]["code"])
        lp._code_edit.setText(fire_code)
        lp._harmony_override_edit.setText("+红枫漫舞")
        qapp.processEvents()
        assert lp._concerto_chips[0][0].objectName() == "ConcertoChipBoost"

        en_idx = lp._region_combo.findData("en")
        lp._region_combo.setCurrentIndex(en_idx)
        qapp.processEvents()
        assert lp._concerto_chips[0][0].objectName() == "ConcertoChipBoost"
        assert lp._concerto_chips[0][0].text().startswith("★ ")

        # Clicking EN chip cycles boost -> suppress and replaces the old CN key (no ghost duplicate)
        lp._concerto_chips[0][0].click()
        qapp.processEvents()
        assert lp._concerto_chips[0][0].objectName() == "ConcertoChipSuppress"
        assert len(store.harmony_overrides) == 1
        assert list(store.harmony_overrides.values()) == ["suppress"]

        # 3. Pasting a different 59B ShareCode surfaces stale overrides explicitly in metadata label
        cn_idx = lp._region_combo.findData("cn")
        lp._region_combo.setCurrentIndex(cn_idx)
        lp._harmony_override_edit.setText("+红枫漫舞")
        qapp.processEvents()
        lp._code_edit.setText(code_4star)
        qapp.processEvents()
        assert "其他队伍调权" in lp._notes_meta_lbl.text()
        assert lp._reset_harmony_btn.isHidden() is False
    finally:
        lp.close()

    # 4. Two saved presets with identical code+forbidden but different harmony_overrides highlight accurately
    store2 = SettingsStore(project_root=tmp_path / "p_sync")
    fire_code = str(BENCHMARK_PRESETS["balanced_444"]["code"])
    store2.set_saved_presets([
        {"id": "p_default", "name": "火队默认", "code": fire_code, "forbidden": "", "harmony_overrides": {}},
        {
            "id": "p_boost",
            "name": "火队提权",
            "code": fire_code,
            "forbidden": "",
            "harmony_overrides": {"红枫漫舞": "boost"},
        },
    ])
    store2.update({"preset_code": fire_code, "harmony_overrides": {"红枫漫舞": "boost"}}, auto_save=True)
    lp2 = LaunchPage(settings_store=store2, tokens=DARK_TOKENS)
    try:
        assert lp2._active_preset_id == "p_boost"
        assert lp2._preset_buttons["p_boost"].isChecked() is True
        assert lp2._preset_buttons["p_default"].isChecked() is False

        # Resetting overrides automatically shifts highlight to p_default
        lp2._reset_harmony_btn.click()
        qapp.processEvents()
        assert lp2._active_preset_id == "p_default"
        assert lp2._preset_buttons["p_default"].isChecked() is True
    finally:
        lp2.close()

    # 5. LivePage concerto name label accommodates 7-char CN names + '★ ' prefix & sets tooltip
    live = LivePage(state_bridge=StateBridge(), tokens=LIGHT_TOKENS)
    try:
        live.stop_polling()
        name_lbl, _bar, _lv_lbl = live._concerto_rows[0]
        assert name_lbl.minimumWidth() >= 114
        live.apply_snapshot({
            "counters": {"completed_runs": 2, "graduated_runs": 1, "aborted_runs": 3},
            "concertos": {
                "discs": ["测试秘纹"],
                "total_levels": 3,
                "levels": [{"name": "一望无际的晴空", "level": 3, "weight": 4}],
            },
        })
        assert name_lbl.text() == "★ 一望无际的晴空"
        assert name_lbl.toolTip() == "★ 一望无际的晴空"
        assert live._kpi_gate_sub.text() == "本次：完成 2 · 早退 3"
        assert "毕业" not in live._kpi_gate_sub.text()
    finally:
        live.close()


def test_launch_page_74b_share_code_with_note_targets_renders_lv1_must_and_t0_chips(
    qapp: QApplication, tmp_path: Path
) -> None:
    """74B ShareCode with preset concerto note targets must render Lv.1+♥ and ♥ T0 chips accurately."""
    from gui.pages.launch_page import LaunchPage

    real_74b = "AAAAfQAAAKAAAABrMDAYGYBdhsAABsGGGGAAtwADRAoAA0QnAANELgADRCgAA0QFAANEDwMAAV+bLQABX6AtAAFfoi3FJUyAQAA="
    store = SettingsStore(project_root=tmp_path)
    store.set("preset_code", real_74b, auto_save=True)
    lp = LaunchPage(settings_store=store, tokens=LIGHT_TOKENS)
    try:
        assert lp._team is not None
        assert lp._team.has_lv6_tier_split is True
        canglan_chips = {chip._name: chip._kind for chip in lp._trekker_cards[0]._chips}
        assert canglan_chips["晶霜结界"] == "lv1_must"
        assert canglan_chips["针锋相对"] == "optional"
        assert canglan_chips["灵魂萃取"] == "t0"

        weiluo_chips = {chip._name: chip._kind for chip in lp._trekker_cards[1]._chips}
        assert weiluo_chips["劝诫依旧"] == "t0"
        assert weiluo_chips["巨浪吞城"] == "lv6"

        tiliya_chips = {chip._name: chip._kind for chip in lp._trekker_cards[2]._chips}
        assert tiliya_chips["强光致盲"] == "t0"
        assert tiliya_chips["绝妙接力"] == "lv6"
    finally:
        lp.close()


def test_launch_page_settlement_toggles_default_off_and_persistence(
    qapp: QApplication, tmp_path: Path
) -> None:
    """All settlement toggles default OFF, keep_top_k supports 1..15, and cross-session watermark UI resets cleanly."""
    from gui.pages.launch_page import LaunchPage
    from gui.pages.live_page import LivePage
    from runtime.state_bridge import StateBridge
    from sim.adapter import bootstrap_auto_tower_ex
    from sim.data_loader import BENCHMARK_PRESETS

    bootstrap_auto_tower_ex()
    from custom.climb_tower.auto_tower_ex.preset import decode_share_code
    from custom.climb_tower.auto_tower_ex.state import Universal650State

    store = SettingsStore(project_root=tmp_path)
    assert store.enable_auto_decompose is False
    assert store.keep_top_k == 5
    assert store.enable_auto_favorite is False
    assert store.enable_auto_unlock_ordinary is False
    assert store.persist_arena_watermark is False

    lp = LaunchPage(settings_store=store, tokens=LIGHT_TOKENS)
    try:
        assert lp._sw_auto_decompose.isChecked() is False
        assert lp._keep_top_k_spin.value() == 5
        assert lp._keep_top_k_spin.minimum() == 1
        assert lp._sw_persist_arena.isChecked() is False
        assert lp._reset_arena_btn.isVisible() is False
        assert lp._arena_status_lbl.isVisible() is False
        assert lp._sw_auto_favorite.isChecked() is False
        assert lp._sw_auto_unlock.isChecked() is False

        cfg0 = lp.build_run_config(resume=False)
        assert cfg0.enable_auto_decompose is False
        assert cfg0.keep_top_k == 5
        assert cfg0.enable_auto_favorite is False
        assert cfg0.enable_auto_unlock_ordinary is False
        assert cfg0.persist_arena_watermark is False

        fire_code = str(BENCHMARK_PRESETS["balanced_444"]["code"])
        water_code = str(BENCHMARK_PRESETS["water_553"]["code"])
        lp._code_edit.setText(fire_code)
        lp._sw_auto_decompose.setChecked(True)
        lp._keep_top_k_spin.setValue(1)
        lp._sw_persist_arena.setChecked(True)
        lp._sw_auto_favorite.setChecked(True)
        lp._sw_auto_unlock.setChecked(True)
        qapp.processEvents()

        cfg1 = lp.build_run_config(resume=False)
        assert cfg1.enable_auto_decompose is True
        assert cfg1.keep_top_k == 1
        assert cfg1.persist_arena_watermark is True
        assert cfg1.arena_watermark_path == str(store.arena_watermark_path)
        assert cfg1.enable_auto_favorite is True
        assert cfg1.enable_auto_unlock_ordinary is True
        assert lp._reset_arena_btn.isHidden() is False
        assert lp._reset_arena_btn.isEnabled() is False
        assert "暂无历史水线" in lp._arena_status_lbl.text()

        # Seed persisted watermarks for both fire & water presets, then verify UI status & per-preset reset
        for code_i, u_val in ((fire_code, 114.6), (water_code, 102.4)):
            Universal650State.reset_session(
                decoded_preset=decode_share_code(code_i, lang="cn"),
                forbidden_names=set(),
                keep_top_k=3,
                persist_arena_watermark=True,
                arena_watermark_path=str(store.arena_watermark_path),
            )
            Universal650State.commit_kept_settlement(
                {"reliable_for_cull": True, "missing_pinks": 0, "post_edit_utility": u_val}
            )

        lp.refresh_arena_watermark_status()
        assert lp._reset_arena_btn.isEnabled() is True
        assert "114.6" in lp._arena_status_lbl.text()

        # Even with persist_arena_watermark OFF, auto-favorite ON still shows historical best & reset button!
        lp._sw_persist_arena.setChecked(False)
        qapp.processEvents()
        assert lp._reset_arena_btn.isHidden() is False
        assert lp._reset_arena_btn.isEnabled() is True
        assert lp._arena_status_lbl.text() == "历史最佳 114.6"

        lp._sw_persist_arena.setChecked(True)
        qapp.processEvents()

        # While running, reset button is disabled
        lp.set_running_state(True)
        assert lp._reset_arena_btn.isEnabled() is False
        lp.set_running_state(False)
        assert lp._reset_arena_btn.isEnabled() is True

        # Clicking reset clears ONLY fire preset, leaving water preset intact
        lp._reset_arena_btn.click()
        qapp.processEvents()
        assert "暂无历史水线" in lp._arena_status_lbl.text()
        assert lp._reset_arena_btn.isEnabled() is False

        lp._code_edit.setText(water_code)
        qapp.processEvents()
        assert "102.4" in lp._arena_status_lbl.text()
        assert lp._reset_arena_btn.isEnabled() is True
    finally:
        lp.close()

    reloaded = SettingsStore(project_root=tmp_path)
    assert reloaded.enable_auto_decompose is True
    assert reloaded.keep_top_k == 1
    assert reloaded.persist_arena_watermark is True
    assert reloaded.enable_auto_favorite is True
    assert reloaded.enable_auto_unlock_ordinary is True
    reloaded.set("keep_top_k", 99)
    assert reloaded.keep_top_k == 15
    reloaded.set("keep_top_k", 0)
    assert reloaded.keep_top_k == 1

    live = LivePage(state_bridge=StateBridge(), tokens=DARK_TOKENS)
    try:
        live.stop_polling()
        live.apply_snapshot({"counters": {"completed_runs": 7, "decomposed_runs": 4, "aborted_runs": 2}})
        assert live._kpi_gate_sub.text() == "本次：完成 7 · 销毁 4 · 早退 2"
    finally:
        live.close()


def test_records_page_power_ranking_and_grab_split_fingerprint(
    qapp: QApplication, tmp_path: Path
) -> None:
    """RecordsPage extracts 3-trekker grab split (new & legacy logs) and ranks live records by post-edit power."""
    rec_dir = tmp_path / "logs" / "auto_tower_ex"
    rec_dir.mkdir(parents=True, exist_ok=True)
    mixed_text = """========================================================================
[2026-12-26 10:00:00] 第 1 条完整纪录 (早退 1 次) | 队伍: 尘沙源初+火垂+缇莉娅 (光) | Lv.34 | 10120分 | 总抓 86 (34/26/26) | ★偏好
【主秘纹】指引前路的启明星 / 波光漫游 / 星之所向
【潜能】
  尘沙源初 (34抓): 核心(星轨充能, 破晓残响) | 秘法增幅 Lv.6
【冲顶评估】战力指数 114.60 | 改档后核心缺 0 级 | 保留次选 6 级 | 预估改档后 Lv.35 (10360分) | 结算处理：已留存并点亮★偏好（刷新本轮最佳）
========================================================================
[2026-12-26 10:15:00] 第 2 条完整纪录 (早退 1 次) | 队伍: 尘沙源初+火垂+缇莉娅 (光) | Lv.31 | 9080分 | 总抓 78 (28/25/25) | 已解锁
【主秘纹】指引前路的启明星 / 波光漫游 / 星之所向
【冲顶评估】战力指数 102.30 | 改档后核心缺 0 级 | 保留次选 1 级 | 预估改档后 Lv.31 (9200分) | 结算处理：已留存并自动解锁（本轮前3保底留存）
========================================================================
[2026-12-26 10:30:00] 第 3 条完整纪录 (早退 1 次) | 队伍: 尘沙源初+火垂+缇莉娅 (光) | Lv.33 | 9800分 | 总抓 83 (31/26/26) | 已自动销毁
【主秘纹】指引前路的启明星 / 波光漫游 / 星之所向
【冲顶评估】战力指数 109.50 | 改档后核心缺 0 级 | 保留次选 3 级 | 预估改档后 Lv.34 (10040分) | 结算处理：已自动销毁（未进本轮前3水线）
========================================================================
[2026-12-25 09:00:00] 第 4 条完整纪录 (早退 0 次) | 队伍: 艾蕾+薇洛盛夏+多娜 (水) | Lv.32 | 9410分 | 总抓 81
【潜能】
  艾蕾 (31抓): 核心(海潮之核) | 激流 Lv.6
  薇洛盛夏 (26抓): 核心(激流覆岸) | 海风低徊 Lv.6
  多娜 (24抓): 核心(飞矢) | 箭雨 Lv.6
【潜能改档估算】目标缺2级，已确认供体可转2级，转后仍缺0级 | 未开卡：无
========================================================================
"""
    (rec_dir / "爬塔纪录日志.txt").write_text(mixed_text, encoding="utf-8")

    page = RecordsPage(settings_store=None, tokens=LIGHT_TOKENS, project_root=tmp_path)
    assert page.record_list.count() == 4
    # Default chronological sort: newest (10:30 decomposed 9800) is first
    assert page._filtered_records[0].score == 9800
    assert page._filtered_records[0].settlement_action == "decomposed"
    assert "[已销毁]" in page._filtered_records[0].title

    # Legacy record without header split automatically reconstructs 31/26/24 from 【潜能】 lines!
    legacy_entry = next(e for e in page._all_records if e.score == 9410)
    assert legacy_entry.grab_split == "31/26/24"
    assert "81抓(31/26/24)" in legacy_entry.title
    assert legacy_entry.core_gap_after_edit == 0

    # Enable sort_by_power_btn -> kept god-roll (114.60, ★偏好) floats to #0; decomposed moves to bottom!
    page.sort_by_power_btn.setChecked(True)
    qapp.processEvents()
    assert page._filtered_records[0].score == 10120
    assert page._filtered_records[0].grab_split == "34/26/26"
    assert "86抓(34/26/26)" in page._filtered_records[0].title
    assert "★偏好" in page._filtered_records[0].title
    assert page._filtered_records[-1].settlement_action == "decomposed"

    summary = page.copy_selected_summary()
    assert "【冲顶评估】战力指数 114.60" in summary

    # Fix #6: KR variant trekker with ASCII parentheses e.g. '윌로(여름) (26抓):' reconstructs all 3 grabs
    kr_legacy = """========================================================================
[2026-12-25 08:00:00] 第 1 条完整纪录 (早退 0 次) | 队伍: 에일레+윌로(여름)+도나 (水) | Lv.31 | 9150分 | 总抓 82
【潜能】
  에일레 (32抓): 核心(A) | B Lv.6
  윌로(여름) (26抓): 核心(C) | D Lv.6
  도나 (24抓): 核心(E) | F Lv.6
========================================================================
"""
    (rec_dir / "kr_legacy.txt").write_text(kr_legacy, encoding="utf-8")
    page.sort_by_power_btn.setChecked(False)
    page.refresh_records()
    kr_entry = next(e for e in page._all_records if e.score == 9150)
    assert kr_entry.grab_split == "32/26/24"
    assert "82抓(32/26/24)" in kr_entry.title

    # Fix #7: apply_theme immediately updates foreground color of decomposed & rainbow list rows
    page.sort_by_power_btn.setChecked(True)
    qapp.processEvents()
    page.apply_theme(DARK_TOKENS)
    assert page.record_list.item(0).foreground().color().name().lower() == DARK_TOKENS.gold.lower()
    assert page.record_list.item(page.record_list.count() - 1).foreground().color().name().lower() == DARK_TOKENS.text_muted.lower()
    page.apply_theme(LIGHT_TOKENS)
    assert page.record_list.item(0).foreground().color().name().lower() == LIGHT_TOKENS.gold.lower()
    assert page.record_list.item(page.record_list.count() - 1).foreground().color().name().lower() == LIGHT_TOKENS.text_muted.lower()


def test_launch_page_expanded_drawer_never_squashes_at_default_or_min_window(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Expanded LaunchPage drawer rows must never vertically crush or overlap at default or minimum MainWindow size."""
    from gui.main_window import MainWindow

    store = SettingsStore(project_root=tmp_path)
    win = MainWindow(
        settings_store=store,
        initial_theme="light",
        initial_page="launch",
        persist_theme_override=False,
    )
    try:
        lp = win.launch_page
        # Load a full 59B 6-concerto preset so notes_card & trekker_cards are maximally populated
        lp._code_edit.setText(
            "AAAAfQAAAKAAAABrMDAYGYBdhsAABsGGGGAAtwADRAoAA0QnAANELgADRCgAA0QFAANEDwMAAV+bLQABX6AtAAFfoi3FJUyAQAA="
        )
        win.show()
        lp._drawer_toggle_btn.setChecked(True)
        lp._sw_persist_arena.setChecked(True)
        qapp.processEvents()

        for theme in ("light", "dark"):
            win.set_theme(theme)
            for size in ((1280, 720), (1040, 640)):
                win.resize(*size)
                qapp.processEvents()

                assert lp._drawer.isVisible() is True
                assert lp._controller_combo.height() >= 24
                assert lp._target_combo.height() >= 24
                assert lp._forbidden_edit.height() >= 24
                assert lp._harmony_override_edit.height() >= 24
                assert 22 <= lp._keep_top_k_spin.height() <= 28

                r1_bottom = max(
                    lp._controller_combo.geometry().bottom(),
                    lp._target_combo.geometry().bottom(),
                )
                r2_top = min(
                    lp._sw_650.geometry().top(),
                    lp._forbidden_edit.geometry().top(),
                    lp._harmony_override_edit.geometry().top(),
                )
                r2_bottom = max(
                    lp._sw_650.geometry().bottom(),
                    lp._forbidden_edit.geometry().bottom(),
                    lp._harmony_override_edit.geometry().bottom(),
                )
                r3_top = min(
                    lp._sw_auto_decompose.geometry().top(),
                    lp._keep_top_k_spin.geometry().top(),
                    lp._sw_auto_favorite.geometry().top(),
                    lp._sw_auto_unlock.geometry().top(),
                )
                r3_bottom = max(
                    lp._sw_auto_decompose.geometry().bottom(),
                    lp._keep_top_k_spin.geometry().bottom(),
                    lp._sw_auto_favorite.geometry().bottom(),
                    lp._sw_auto_unlock.geometry().bottom(),
                )
                r4_top = min(
                    lp._sw_persist_arena.geometry().top(),
                    lp._reset_arena_btn.geometry().top(),
                )
                assert r2_top > r1_bottom, f"Row 1/2 overlap at {size} ({theme}): {r1_bottom} vs {r2_top}"
                assert r3_top > r2_bottom, f"Row 2/3 overlap at {size} ({theme}): {r2_bottom} vs {r3_top}"
                assert r4_top > r3_bottom, f"Row 3/4 overlap at {size} ({theme}): {r3_bottom} vs {r4_top}"
                assert lp._arena_status_lbl.geometry().right() <= lp._drawer.width()
                assert lp._reset_arena_btn.geometry().right() < lp._arena_status_lbl.geometry().left()

                assert lp._trekker_cards[0].height() >= 140
                assert lp._notes_card.height() >= 170
                assert lp._guide_card.height() >= 170
    finally:
        win.close()


def test_launch_page_adb_mode_switch_clears_stale_hwnd_and_auto_refreshes(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Switching from Win32 to ADB clears stale Win32 HWND, updates UI wording, and discovers ADB devices."""
    from gui.pages.launch_page import LaunchPage

    class _FakeEngine:
        def __init__(self, devs):
            self.devs = devs

        def discover_windows(self):
            return []

        def discover_adb_devices(self):
            return list(self.devs)

    store = SettingsStore(project_root=tmp_path)
    store.update({"controller_type": "win32_bg", "hwnd_or_addr": "528010"})

    fake_eng = _FakeEngine(
        [
            {"name": "BlueStacks", "address": "127.0.0.1:5555", "adb_path": "C:/Fake/HD-Adb.exe"},
            {"name": "MuMu", "address": "127.0.0.1:16384", "adb_path": "C:/Fake/mumu_adb.exe"},
        ]
    )
    lp = LaunchPage(settings_store=store, engine=fake_eng, tokens=LIGHT_TOKENS)
    try:
        adb_idx = lp._controller_combo.findData("adb")
        assert adb_idx >= 0
        lp._controller_combo.setCurrentIndex(adb_idx)
        qapp.processEvents()

        assert lp._refresh_win_btn.text() == "刷新设备"
        assert store.get("hwnd_or_addr") == "127.0.0.1:5555"
        assert store.get("adb_path") == "C:/Fake/HD-Adb.exe"
        assert "ADB 设备" in lp._win_status_lbl.text()

        # Selecting 2nd ADB device syncs both address and adb_path
        lp._target_combo.setCurrentIndex(1)
        qapp.processEvents()
        assert store.get("hwnd_or_addr") == "127.0.0.1:16384"
        assert store.get("adb_path") == "C:/Fake/mumu_adb.exe"

        # When no ADB devices are found, badge shows ADB-specific message instead of '游戏窗口'
        fake_eng.devs = []
        lp.refresh_windows()
        assert lp._win_status_lbl.text() == "未检测到 ADB 设备"
        assert lp._target_combo.currentText() == "自动匹配 ADB 设备"
    finally:
        lp.close()


def test_toggle_switch_visual_sync_on_blocked_signals_and_launch_page_reload(
    qapp: QApplication, tmp_path: Path
) -> None:
    """ToggleSwitch._thumb_pos must stay synced with isChecked() after blockSignals(True) and LaunchPage reload."""
    from gui.pages.launch_page import LaunchPage
    from gui.widgets.charts import ToggleSwitch

    # 1. Direct ToggleSwitch checks under blockSignals(True) (both hidden & visible, setChecked & toggle)
    sw = ToggleSwitch(checked=False, tokens=LIGHT_TOKENS)
    try:
        assert sw.isChecked() is False
        assert sw._thumb_pos == 0.0

        sw.blockSignals(True)
        sw.setChecked(True)
        sw.blockSignals(False)
        assert sw.isChecked() is True
        assert sw._thumb_pos == 1.0

        sw.show()
        qapp.processEvents()
        sw.blockSignals(True)
        sw.setChecked(False)
        sw.blockSignals(False)
        assert sw.isChecked() is False
        assert sw._thumb_pos == 0.0

        sw.blockSignals(True)
        sw.toggle()
        sw.blockSignals(False)
        assert sw.isChecked() is True
        assert sw._thumb_pos == 1.0
    finally:
        sw.close()

    # 2. Full LaunchPage reload from disk: OFF->ON settlement toggles AND ON->OFF 650/12F toggles paint in sync
    store = SettingsStore(project_root=tmp_path)
    store.update(
        {
            "enable_650_abort": False,
            "enable_12f_abort": False,
            "enable_auto_decompose": True,
            "keep_top_k": 2,
            "persist_arena_watermark": True,
            "enable_auto_favorite": True,
            "enable_auto_unlock_ordinary": True,
            "forbidden_list": "测试禁用",
            "harmony_overrides": {"星落风起": "boost"},
        },
        auto_save=True,
    )

    reloaded_store = SettingsStore(project_root=tmp_path)
    lp = LaunchPage(settings_store=reloaded_store, tokens=LIGHT_TOKENS)
    try:
        lp.show()
        lp._drawer_toggle_btn.setChecked(True)
        qapp.processEvents()

        # Saved-OFF switches (default True) must render at thumb_pos 0.0
        for off_sw in (lp._sw_650, lp._sw_12f):
            assert off_sw.isChecked() is False
            assert off_sw._thumb_pos == 0.0

        # Saved-ON switches (default False) must render at thumb_pos 1.0
        for on_sw in (
            lp._sw_auto_decompose,
            lp._sw_persist_arena,
            lp._sw_auto_favorite,
            lp._sw_auto_unlock,
        ):
            assert on_sw.isChecked() is True
            assert on_sw._thumb_pos == 1.0

        assert lp._keep_top_k_spin.value() == 2
        assert lp._forbidden_edit.text() == "测试禁用"
        assert "+星落风起" in lp._harmony_override_edit.text()

        # Visually verify rendered pixels of a reloaded ON vs OFF switch differ cleanly in the track center
        on_img = lp._sw_auto_decompose.grab().toImage()
        off_img = lp._sw_650.grab().toImage()
        # Left half of track (x=12, y=12): ON shows aqua gradient (blue > red), OFF shows neutral slate
        on_px = on_img.pixelColor(12, 12)
        off_px = off_img.pixelColor(12, 12)
        assert on_px != off_px
        assert on_px.blue() > on_px.red() + 40
    finally:
        lp.close()





