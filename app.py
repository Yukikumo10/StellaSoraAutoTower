"""Standalone PySide6 desktop GUI entry point for AutoTowerEX Studio.

Supports interactive desktop launch as well as CLI preview and automated
offscreen visual verification:
- ``--theme light|dark``
- ``--page launch|live|sim|records``
- ``--screenshot-dir <dir>`` (renders full 1280×720 screenshots across themes/pages and exits 0)
"""

from __future__ import annotations

import argparse
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path

# Ensure repository root is importable when invoked directly as `python app.py`
_PROJECT_ROOT = Path(__file__).resolve().parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))


def _report_startup_crash(exc: BaseException) -> None:
    """Persist startup traceback and show a native Windows dialog when launched GUI-only."""
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    log_path = _PROJECT_ROOT / "logs" / "startup_crash.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"\n=== AutoTowerEX Startup Error [{stamp}] ===\n{tb}\n")
    except Exception:
        pass

    if sys.stderr is not None:
        try:
            sys.stderr.write(tb)
            sys.stderr.flush()
        except Exception:
            pass

    is_headless = bool(os.environ.get("QT_QPA_PLATFORM", "").lower() in ("offscreen", "minimal"))
    if sys.platform == "win32" and not is_headless and "--screenshot-dir" not in sys.argv:
        try:
            import ctypes

            msg = (
                f"AutoTowerEX Studio 启动失败：\n{type(exc).__name__}: {exc}\n\n"
                f"完整错误日志已写入：\n{log_path}"
            )
            ctypes.windll.user32.MessageBoxW(0, msg, "AutoTowerEX Studio", 0x10)
        except Exception:
            pass

try:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFont, QFontDatabase
    from PySide6.QtWidgets import QApplication

    from gui.contracts import THEME_MAP
    from gui.main_window import MainWindow
    from gui.settings_store import SettingsStore
except Exception as _import_exc:
    if __name__ == "__main__":
        _report_startup_crash(_import_exc)
        raise SystemExit(1)
    raise


def _ensure_windows_fonts_loaded(app: QApplication) -> None:
    """Ensure crisp Chinese + UI fonts render even under ``QT_QPA_PLATFORM=offscreen``."""
    if sys.platform != "win32":
        return
    fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    if not fonts_dir.is_dir():
        return
    platform_name = app.platformName().lower()
    if platform_name in ("offscreen", "minimal"):
        loaded_families: list[str] = []
        for fname in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf", "segoeuib.ttf", "simhei.ttf"):
            fpath = fonts_dir / fname
            if fpath.is_file():
                fid = QFontDatabase.addApplicationFont(str(fpath))
                if fid >= 0:
                    loaded_families.extend(QFontDatabase.applicationFontFamilies(fid))
        preferred = next(
            (fam for fam in ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI") if fam in loaded_families),
            loaded_families[0] if loaded_families else "",
        )
        if preferred:
            font = QFont(preferred, 10)
            app.setFont(font)
    else:
        font = QFont("Microsoft YaHei UI", 10)
        app.setFont(font)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="AutoTowerEX Studio Standalone Desktop GUI")
    parser.add_argument(
        "--theme",
        choices=("light", "dark"),
        default=None,
        help="Override startup theme (light | dark).",
    )
    parser.add_argument(
        "--page",
        choices=("launch", "live", "sim", "records"),
        default=None,
        help="Initial page to display (launch | live | sim | records).",
    )
    parser.add_argument(
        "--screenshot-dir",
        default=None,
        help="Render full 1280×720 verification screenshots into this directory and exit 0.",
    )
    return parser.parse_args(argv)


def _capture_screenshots(
    app: QApplication,
    window: MainWindow,
    out_dir: Path,
    *,
    requested_theme: str | None,
    requested_page: str | None,
) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    # Render cleanly off-screen without flashing on the desktop while keeping native DirectWrite fonts
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    window.resize(1280, 720)
    window.show()

    themes = [requested_theme] if requested_theme else ["light", "dark"]
    pages = [requested_page] if requested_page else ["launch", "live", "sim", "records"]

    saved: list[Path] = []
    for theme_name in themes:
        window.apply_theme(THEME_MAP[theme_name], save=False)
        for page_key in pages:
            window.switch_page(page_key)
            for _ in range(5):
                app.processEvents()
            pixmap = window.grab()
            target = out_dir / f"{theme_name}_{page_key}.png"
            pixmap.save(str(target), "PNG")
            saved.append(target)
    return saved


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    # Enable crisp HiDPI fractional scaling on Windows 10/11
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    if args.screenshot_dir and sys.platform != "win32" and not os.environ.get("QT_QPA_PLATFORM"):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"

    app = QApplication(sys.argv[:1])
    app.setApplicationName("AutoTowerEX Studio")
    app.setOrganizationName("AutoTowerEX")
    _ensure_windows_fonts_loaded(app)

    store = SettingsStore(project_root=_PROJECT_ROOT)
    is_shot_mode = bool(args.screenshot_dir)

    window = MainWindow(
        settings_store=store,
        initial_theme=args.theme,
        initial_page=args.page or "launch",
        persist_theme_override=not is_shot_mode,
    )

    if is_shot_mode:
        out_dir = Path(args.screenshot_dir).resolve()
        saved = _capture_screenshots(
            app,
            window,
            out_dir,
            requested_theme=args.theme,
            requested_page=args.page,
        )
        for p in saved:
            print(f"Saved screenshot: {p}")
        window.close()
        return 0

    window.show()
    window.schedule_startup_update_check(delay_ms=1800)
    return int(app.exec())


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as _exc:
        _report_startup_crash(_exc)
        raise SystemExit(1)
