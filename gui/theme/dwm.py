"""Windows 10/11 DWM titlebar dark/light mode and caption color synchronization.

Pure ctypes wrapper around ``dwmapi.dll`` (zero external dependencies) with safe
no-op behavior on non-Windows platforms or headless/offscreen Qt runs.
"""

from __future__ import annotations

import ctypes
import os
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget

    from gui.contracts import ThemeTokens

# Windows DWM window attributes
_DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1 = 19
_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_CAPTION_COLOR = 35
_DWMWA_TEXT_COLOR = 36


def _hex_to_colorref(hex_color: str) -> int | None:
    """Convert ``#RRGGBB`` hex string to Win32 ``COLORREF`` (``0x00BBGGRR``)."""
    raw = str(hex_color or "").strip().lstrip("#")
    if len(raw) != 6:
        return None
    try:
        r = int(raw[0:2], 16)
        g = int(raw[2:4], 16)
        b = int(raw[4:6], 16)
    except ValueError:
        return None
    return (b << 16) | (g << 8) | r


def _set_dwm_int_attr(dwmapi: ctypes.CDLL, hwnd: int, attr: int, value: int) -> bool:
    val = ctypes.c_int(int(value))
    try:
        hr = dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd),
            ctypes.c_uint(attr),
            ctypes.byref(val),
            ctypes.sizeof(val),
        )
        return hr == 0
    except Exception:
        return False


def apply_window_titlebar_theme(widget: QWidget, tokens: ThemeTokens) -> bool:
    """Synchronize the native Windows 11/10 titlebar appearance with ``tokens``.

    Returns ``True`` if at least the immersive dark-mode attribute succeeded,
    or ``False`` on unsupported/offscreen platforms without raising.
    """
    if sys.platform != "win32":
        return False
    if os.environ.get("QT_QPA_PLATFORM", "").strip().lower() in ("offscreen", "minimal"):
        return False
    try:
        hwnd = int(widget.winId())
    except Exception:
        return False
    if hwnd <= 0:
        return False

    try:
        dwmapi = ctypes.windll.dwmapi  # type: ignore[attr-defined]
    except Exception:
        return False

    dark_flag = 1 if tokens.is_dark else 0
    ok = _set_dwm_int_attr(dwmapi, hwnd, _DWMWA_USE_IMMERSIVE_DARK_MODE, dark_flag)
    if not ok:
        ok = _set_dwm_int_attr(dwmapi, hwnd, _DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1, dark_flag)

    # Windows 11 22H2+: blend caption background & text seamlessly with our palette
    caption_color = _hex_to_colorref(tokens.sidebar_bg if tokens.is_dark else tokens.window_grad_top)
    if caption_color is not None:
        _set_dwm_int_attr(dwmapi, hwnd, _DWMWA_CAPTION_COLOR, caption_color)

    text_color = _hex_to_colorref(tokens.text)
    if text_color is not None:
        _set_dwm_int_attr(dwmapi, hwnd, _DWMWA_TEXT_COLOR, text_color)

    return ok
