"""Main application window shell for SuperVita (pure PySide6, LGPLv3).

Provides:
- Soft Astral Pearl (light) and Soft Twilight Slate (dark) ambient gradient canvas
- Optional user-selected translucent background wallpaper (OFF by default)
- Slim 208px left navigation rail with vector icons and MaaFw status pill
- Top-right Sun/Moon day-night theme toggle pill synced with Windows 11 DWM
- Seamless integration with LaunchPage, LivePage, SimPage, and RecordsPage
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from gui.contracts import DARK_TOKENS, LIGHT_TOKENS, THEME_MAP, ThemeTokens
from gui.pages.launch_page import LaunchPage
from gui.pages.live_page import LivePage
from gui.settings_store import SettingsStore
from gui.theme.dwm import apply_window_titlebar_theme
from gui.theme.stylesheet import build_stylesheet
from runtime.maa_engine import (
    RunConfig,
    StandaloneMaaEngine,
    UNITY_16_9_LAUNCH_ARGS,
    is_running_as_admin,
    is_win32_controller,
    relaunch_as_admin,
)
from runtime.state_bridge import StateBridge


def _get_app_version() -> str:
    try:
        from tools.version import APP_VERSION

        return str(APP_VERSION)
    except Exception:
        return "2.0.0"


def _get_maafw_short_version() -> str:
    try:
        from maa.library import Library

        raw = str(Library.version() or "").strip().lstrip("vV")
        parts = raw.split(".")
        if len(parts) >= 2:
            return f"v{parts[0]}.{parts[1]}"
        if raw:
            return f"v{raw}"
    except Exception:
        pass
    return "v6.1"


class _FallbackStarLogoWidget(QWidget):
    """Crisp 4-point starlight brand emblem matching both Nano Banana concepts."""

    def __init__(self, size: int = 30, tokens: ThemeTokens = LIGHT_TOKENS, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._size = max(18, int(size))
        self._tokens = tokens
        self.setFixedSize(self._size, self._size)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = float(self._size)
        cx, cy = s * 0.46, s * 0.54
        outer_r = s * 0.42
        inner_r = s * 0.14

        star = QPainterPath()
        pts = [
            QPointF(cx, cy - outer_r),
            QPointF(cx + inner_r, cy - inner_r),
            QPointF(cx + outer_r, cy),
            QPointF(cx + inner_r, cy + inner_r),
            QPointF(cx, cy + outer_r),
            QPointF(cx - inner_r, cy + inner_r),
            QPointF(cx - outer_r, cy),
            QPointF(cx - inner_r, cy - inner_r),
        ]
        star.moveTo(pts[0])
        for pt in pts[1:]:
            star.lineTo(pt)
        star.closeSubpath()

        grad = QLinearGradient(0.0, s, s, 0.0)
        if self._tokens.is_dark:
            grad.setColorAt(0.0, QColor("#67E8F9"))
            grad.setColorAt(0.55, QColor("#A5D8F3"))
            grad.setColorAt(1.0, QColor("#E5BE73"))
            p.setPen(QPen(QColor("#F8FAFC"), 0.8))
            p.setBrush(grad)
        else:
            grad.setColorAt(0.0, QColor("#60A5FA"))
            grad.setColorAt(0.55, QColor("#94A3B8"))
            grad.setColorAt(1.0, QColor("#E5B562"))
            p.setPen(QPen(QColor("#475569"), 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(QColor(229, 181, 98, 42))
        p.drawPath(star)

        # Small secondary sparkle top-right
        sx, sy = s * 0.80, s * 0.22
        sr = s * 0.14
        si = s * 0.045
        spark = QPainterPath()
        spark.moveTo(sx, sy - sr)
        spark.lineTo(sx + si, sy - si)
        spark.lineTo(sx + sr, sy)
        spark.lineTo(sx + si, sy + si)
        spark.lineTo(sx, sy + sr)
        spark.lineTo(sx - si, sy + si)
        spark.lineTo(sx - sr, sy)
        spark.lineTo(sx - si, sy - si)
        spark.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self._tokens.primary))
        p.drawPath(spark)
        p.end()


def _create_star_logo(size: int, tokens: ThemeTokens, parent: QWidget | None = None) -> QWidget:
    try:
        from gui.widgets.charts import StarLogoWidget

        try:
            w = StarLogoWidget(size=size, parent=parent)
        except TypeError:
            w = StarLogoWidget(size)
            if parent is not None:
                w.setParent(parent)
        if hasattr(w, "apply_theme"):
            w.apply_theme(tokens)
        return w
    except Exception:
        return _FallbackStarLogoWidget(size=size, tokens=tokens, parent=parent)


def build_app_icon(tokens: ThemeTokens = DARK_TOKENS) -> QIcon:
    """Render a crisp 64×64 vector application icon via QPainter (zero external files)."""
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    bg_grad = QLinearGradient(0, 0, 64, 64)
    bg_grad.setColorAt(0.0, QColor("#253047"))
    bg_grad.setColorAt(1.0, QColor("#1D2537"))
    p.setPen(QPen(QColor("#475878"), 1.5))
    p.setBrush(bg_grad)
    p.drawRoundedRect(QRectF(2.0, 2.0, 60.0, 60.0), 14.0, 14.0)

    cx, cy = 30.0, 34.0
    outer_r, inner_r = 21.0, 6.5
    star = QPainterPath()
    star.moveTo(cx, cy - outer_r)
    star.lineTo(cx + inner_r, cy - inner_r)
    star.lineTo(cx + outer_r, cy)
    star.lineTo(cx + inner_r, cy + inner_r)
    star.lineTo(cx, cy + outer_r)
    star.lineTo(cx - inner_r, cy + inner_r)
    star.lineTo(cx - outer_r, cy)
    star.lineTo(cx - inner_r, cy - inner_r)
    star.closeSubpath()

    sg = QLinearGradient(10, 52, 52, 12)
    sg.setColorAt(0.0, QColor("#67E8F9"))
    sg.setColorAt(1.0, QColor("#E5BE73"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(sg)
    p.drawPath(star)

    # Sparkle
    sx, sy, sr, si = 48.0, 16.0, 7.5, 2.5
    sp = QPainterPath()
    sp.moveTo(sx, sy - sr)
    sp.lineTo(sx + si, sy - si)
    sp.lineTo(sx + sr, sy)
    sp.lineTo(sx + si, sy + si)
    sp.lineTo(sx, sy + sr)
    sp.lineTo(sx - si, sy + si)
    sp.lineTo(sx - sr, sy)
    sp.lineTo(sx - si, sy - si)
    sp.closeSubpath()
    p.setBrush(QColor("#F0CA7B"))
    p.drawPath(sp)
    p.end()
    return QIcon(pm)


class NavItemButton(QPushButton):
    """Left rail navigation button with custom vector icon and Concept 1/2 active styling."""

    def __init__(
        self,
        key: str,
        label: str,
        tokens: ThemeTokens = LIGHT_TOKENS,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(label, parent)
        self.nav_key = key
        self._label = label
        self._tokens = tokens
        self._hovered = False
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(42)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def enterEvent(self, event) -> None:  # type: ignore[override]
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def _draw_nav_icon(self, p: QPainter, rect: QRectF, color: QColor) -> None:
        pen = QPen(color, 1.55, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)

        x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
        cx, cy = rect.center().x(), rect.center().y()

        if self.nav_key == "launch":
            # Crisp home / launch studio icon
            roof = QPainterPath()
            roof.moveTo(x + 1.5, cy - 0.5)
            roof.lineTo(cx, y + 1.5)
            roof.lineTo(x + w - 1.5, cy - 0.5)
            p.drawPath(roof)
            body = QPainterPath()
            body.moveTo(x + 3.5, cy - 1.5)
            body.lineTo(x + 3.5, y + h - 2.0)
            body.lineTo(x + w - 3.5, y + h - 2.0)
            body.lineTo(x + w - 3.5, cy - 1.5)
            p.drawPath(body)
            p.drawLine(QPointF(cx, y + h - 6.0), QPointF(cx, y + h - 2.0))
        elif self.nav_key == "live":
            # Crisp monitor + pulse waveform icon
            p.drawRoundedRect(QRectF(x + 1.5, y + 2.0, w - 3.0, h - 6.5), 2.5, 2.5)
            wave = QPainterPath()
            wave.moveTo(x + 4.0, cy - 1.0)
            wave.lineTo(x + 6.8, cy - 1.0)
            wave.lineTo(x + 8.4, cy - 4.2)
            wave.lineTo(x + 10.6, cy + 2.0)
            wave.lineTo(x + 12.2, cy - 1.0)
            wave.lineTo(x + w - 4.0, cy - 1.0)
            p.drawPath(wave)
            p.drawLine(QPointF(cx - 3.5, y + h - 1.8), QPointF(cx + 3.5, y + h - 1.8))
        elif self.nav_key == "sim":
            # Crisp conical flask / lab icon matching Concept 1 & 2
            flask = QPainterPath()
            flask.moveTo(cx - 2.6, y + 2.0)
            flask.lineTo(cx + 2.6, y + 2.0)
            flask.moveTo(cx - 1.8, y + 2.0)
            flask.lineTo(cx - 1.8, y + 6.5)
            flask.lineTo(x + 2.4, y + h - 2.4)
            flask.quadTo(x + 2.0, y + h - 1.4, x + 3.4, y + h - 1.4)
            flask.lineTo(x + w - 3.4, y + h - 1.4)
            flask.quadTo(x + w - 2.0, y + h - 1.4, x + w - 2.4, y + h - 2.4)
            flask.lineTo(cx + 1.8, y + 6.5)
            flask.lineTo(cx + 1.8, y + 2.0)
            p.drawPath(flask)
            p.drawLine(QPointF(x + 5.0, y + h - 4.8), QPointF(x + w - 5.0, y + h - 4.8))
        else:
            # Crisp history / update circular arrow clock icon
            arc_r = QRectF(x + 2.0, y + 2.0, w - 4.0, h - 4.0)
            p.drawArc(arc_r, 40 * 16, 290 * 16)
            # Arrowhead near top-left
            p.drawLine(QPointF(x + 2.5, y + 4.5), QPointF(x + 2.5, y + 8.0))
            p.drawLine(QPointF(x + 2.5, y + 8.0), QPointF(x + 6.0, y + 7.5))
            # Clock hands
            p.drawLine(QPointF(cx, cy - 3.5), QPointF(cx, cy + 0.5))
            p.drawLine(QPointF(cx, cy + 0.5), QPointF(cx + 3.0, cy + 2.2))

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        t = self._tokens
        rect = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        radius = 10.0
        active = self.isChecked()

        if active:
            if t.is_dark:
                # Concept 2: soft luminous slate pill + aqua-to-gold gradient hairline border
                bg_grad = QLinearGradient(rect.left(), 0, rect.right(), 0)
                bg_grad.setColorAt(0.0, QColor("#2D3D54"))
                bg_grad.setColorAt(1.0, QColor("#333B4E"))
                p.setBrush(bg_grad)
                border_grad = QLinearGradient(rect.left(), 0, rect.right(), 0)
                border_grad.setColorAt(0.0, QColor("#67E8F9"))
                border_grad.setColorAt(0.5, QColor("#8CA6C7"))
                border_grad.setColorAt(1.0, QColor("#E5BE73"))
                p.setPen(QPen(border_grad, 1.35))
                p.drawRoundedRect(rect, radius, radius)
                icon_col = QColor("#67E8F9")
                text_col = QColor(t.text)
            else:
                # Concept 1: warm soft champagne pill + crisp left honey-gold accent bar
                bg_grad = QLinearGradient(rect.left(), 0, rect.right(), 0)
                bg_grad.setColorAt(0.0, QColor("#FDEFD4"))
                bg_grad.setColorAt(1.0, QColor("#FBF4E5"))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(bg_grad)
                p.drawRoundedRect(rect, radius, radius)
                # Left gold indicator pill
                p.setBrush(QColor(t.primary))
                p.drawRoundedRect(QRectF(rect.left() + 1.0, rect.top() + 8.0, 3.2, rect.height() - 16.0), 1.6, 1.6)
                icon_col = QColor("#B97E1F")
                text_col = QColor(t.text)
        else:
            if self._hovered:
                hover_col = QColor("#28334A") if t.is_dark else QColor("#EEF2F8")
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(hover_col)
                p.drawRoundedRect(rect, radius, radius)
            icon_col = QColor("#94A3B8") if t.is_dark else QColor("#64748B")
            text_col = QColor(t.text if self._hovered else t.text_muted)

        icon_rect = QRectF(16.0, (self.height() - 18.0) / 2.0, 18.0, 18.0)
        self._draw_nav_icon(p, icon_rect, icon_col)

        font = QFont(self.font())
        font.setPointSizeF(10.0)
        font.setBold(active)
        p.setFont(font)
        p.setPen(text_col)
        p.drawText(
            QRectF(44.0, 0.0, self.width() - 52.0, float(self.height())),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._label,
        )
        p.end()


class ThemeTogglePill(QPushButton):
    """Top-right Sun / Moon capsule theme switcher matching Concept 2."""

    theme_toggled = Signal(str)  # "light" | "dark"

    def __init__(self, tokens: ThemeTokens = LIGHT_TOKENS, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(68, 30)
        self.setToolTip("切换浅色 / 深色主题")
        self.clicked.connect(self._on_clicked)

    def _on_clicked(self) -> None:
        next_theme = "light" if self._tokens.is_dark else "dark"
        self.theme_toggled.emit(next_theme)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = self._tokens
        rect = QRectF(0.75, 0.75, self.width() - 1.5, self.height() - 1.5)
        radius = rect.height() / 2.0

        # Capsule shell
        pill_bg = QColor("#2B354B" if t.is_dark else "#FFFFFF")
        p.setPen(QPen(QColor(t.border_strong if t.is_dark else t.border), 1.0))
        p.setBrush(pill_bg)
        p.drawRoundedRect(rect, radius, radius)

        # Active thumb highlight circle
        thumb_d = rect.height() - 5.0
        thumb_x = (rect.right() - thumb_d - 2.5) if t.is_dark else (rect.left() + 2.5)
        thumb_bg = QColor("#3B4A68" if t.is_dark else "#FEF3DC")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(thumb_bg)
        p.drawEllipse(QRectF(thumb_x, rect.top() + 2.5, thumb_d, thumb_d))

        # Sun icon (left half)
        sun_cx, sun_cy = rect.left() + 16.5, rect.center().y()
        sun_col = QColor("#64748B" if t.is_dark else "#D99B26")
        p.setPen(QPen(sun_col, 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(sun_cx, sun_cy), 3.6, 3.6)
        for deg in range(0, 360, 45):
            rad = math.radians(deg)
            p.drawLine(
                QPointF(sun_cx + math.cos(rad) * 5.4, sun_cy + math.sin(rad) * 5.4),
                QPointF(sun_cx + math.cos(rad) * 7.0, sun_cy + math.sin(rad) * 7.0),
            )

        # Crescent Moon icon (right half)
        moon_cx, moon_cy = rect.right() - 16.5, rect.center().y()
        moon_col = QColor("#E5BE73" if t.is_dark else "#94A3B8")
        moon_outer = QPainterPath()
        moon_outer.addEllipse(QPointF(moon_cx, moon_cy), 5.6, 5.6)
        moon_cut = QPainterPath()
        moon_cut.addEllipse(QPointF(moon_cx + 2.5, moon_cy - 1.8), 4.6, 4.6)
        crescent = moon_outer.subtracted(moon_cut)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(moon_col)
        p.drawPath(crescent)
        p.end()


class _StatusDot(QWidget):
    """Small circular status indicator dot for the bottom sidebar MaaFw pill."""

    def __init__(self, color: str = "#16A34A", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = QColor(color)
        self.setFixedSize(10, 10)

    def set_color(self, color: str) -> None:
        self._color = QColor(color)
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        halo = QColor(self._color)
        halo.setAlpha(60)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QRectF(0.0, 0.0, 10.0, 10.0))
        p.setBrush(self._color)
        p.drawEllipse(QRectF(2.0, 2.0, 6.0, 6.0))
        p.end()


class _AmbientRootWidget(QWidget):
    """Central root container painting the Soft Astral Pearl / Twilight Slate gradient."""

    def __init__(self, tokens: ThemeTokens = LIGHT_TOKENS, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._wallpaper_pixmap: QPixmap | None = None
        self.setObjectName("CentralRoot")

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def set_wallpaper(self, path: Path | str | None) -> None:
        if not path:
            self._wallpaper_pixmap = None
            self.update()
            return
        p = Path(path)
        if p.is_file():
            pm = QPixmap(str(p))
            self._wallpaper_pixmap = pm if not pm.isNull() else None
        else:
            self._wallpaper_pixmap = None
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = self.rect()
        t = self._tokens

        # Base ambient diagonal gradient
        grad = QLinearGradient(0.0, 0.0, float(rect.width()), float(rect.height()))
        grad.setColorAt(0.0, QColor(t.window_grad_top))
        grad.setColorAt(0.55, QColor(t.window_bg))
        grad.setColorAt(1.0, QColor(t.window_grad_bottom))
        p.fillRect(rect, grad)

        # Subtle warm/astral ambient corner halo (matches Concept 1 & 2 depth without heaviness)
        halo = QRadialGradient(float(rect.width()) * 0.88, float(rect.height()) * 0.92, float(rect.width()) * 0.55)
        if t.is_dark:
            halo.setColorAt(0.0, QColor(103, 232, 249, 14))
            halo.setColorAt(1.0, QColor(35, 43, 62, 0))
        else:
            halo.setColorAt(0.0, QColor(229, 181, 98, 28))
            halo.setColorAt(1.0, QColor(245, 247, 251, 0))
        p.fillRect(rect, halo)

        # Optional faint user wallpaper underneath a clean high-contrast veil
        if self._wallpaper_pixmap is not None and not self._wallpaper_pixmap.isNull():
            scaled = self._wallpaper_pixmap.scaled(
                rect.size(),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            sx = max(0, (scaled.width() - rect.width()) // 2)
            sy = max(0, (scaled.height() - rect.height()) // 2)
            p.save()
            p.setOpacity(0.16 if t.is_dark else 0.14)
            p.drawPixmap(rect, scaled, QRectF(float(sx), float(sy), float(rect.width()), float(rect.height())).toRect())
            p.restore()
        p.end()


class _PlaceholderPage(QWidget):
    """Graceful fallback page only used if a sibling page module is not yet present."""

    summary_updated = Signal(dict)
    theme_changed = Signal(str)
    wallpaper_changed = Signal(str)

    def __init__(self, title: str, subtitle: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        card = QFrame(self)
        card.setObjectName("Card")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(24, 24, 24, 24)
        t_lbl = QLabel(title, card)
        t_lbl.setObjectName("PageTitle")
        s_lbl = QLabel(subtitle, card)
        s_lbl.setObjectName("MutedLabel")
        c_lay.addWidget(t_lbl)
        c_lay.addWidget(s_lbl)
        c_lay.addStretch(1)
        lay.addWidget(card)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        pass

    def set_preset(self, code: str, forbidden: tuple[str, ...] = (), lang: str = "cn") -> None:
        pass


class AspectRatioWarningDialog(QDialog):
    """Modal warning dialog shown when the target Stella Sora Win32 window is not 16:9."""

    def __init__(
        self,
        aspect_info: dict[str, Any],
        *,
        tokens: ThemeTokens = LIGHT_TOKENS,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._launch_args = UNITY_16_9_LAUNCH_ARGS
        self.setWindowTitle("游戏窗口比例不是 16:9")
        self.setModal(True)
        self.setMinimumWidth(520)

        w = int(aspect_info.get("width") or 0)
        h = int(aspect_info.get("height") or 0)
        rlabel = str(aspect_info.get("ratio_label") or "非 16:9")

        root_lay = QVBoxLayout(self)
        root_lay.setContentsMargins(20, 18, 20, 18)
        root_lay.setSpacing(12)

        title_lbl = QLabel(f"检测到当前游戏窗口为 {w}×{h}（{rlabel}）", self)
        title_lbl.setObjectName("CardTitle")
        root_lay.addWidget(title_lbl)

        body_lbl = QLabel(
            "脚本的识别区域与点击坐标基于 16:9 画面，在 16:10 或其他非 16:9 比例下直接运行容易偏移或卡住。\n"
            "游戏内设置无法跨比例切换，请右键游戏本体快捷方式 → 属性 → 在「目标」栏末尾加一个空格后追加以下启动参数，再通过该快捷方式启动游戏：",
            self,
        )
        body_lbl.setWordWrap(True)
        body_lbl.setObjectName("MutedLabel")
        root_lay.addWidget(body_lbl)

        cmd_row = QHBoxLayout()
        cmd_row.setSpacing(8)
        self.args_edit = QLineEdit(self._launch_args, self)
        self.args_edit.setReadOnly(True)
        self.args_edit.setCursorPosition(0)
        cmd_row.addWidget(self.args_edit, 1)

        self.copy_btn = QPushButton("复制参数", self)
        self.copy_btn.setObjectName("GhostButton")
        self.copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_btn.clicked.connect(self._on_copy_clicked)
        cmd_row.addWidget(self.copy_btn)
        root_lay.addLayout(cmd_row)

        hint_lbl = QLabel(
            "提示：如需更高清晰度可将宽高改为 1920 与 1080；也可改用设置为 16:9 分辨率的安卓模拟器。",
            self,
        )
        hint_lbl.setWordWrap(True)
        hint_lbl.setObjectName("SmallMutedLabel")
        root_lay.addWidget(hint_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch(1)

        self.confirm_btn = QPushButton("确认", self)
        self.confirm_btn.setObjectName("PrimaryButton")
        self.confirm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.confirm_btn.setDefault(True)
        self.confirm_btn.setAutoDefault(True)
        self.confirm_btn.clicked.connect(self.accept)
        btn_row.addWidget(self.confirm_btn)

        root_lay.addLayout(btn_row)
        self.confirm_btn.setFocus()
        apply_window_titlebar_theme(self, tokens)

    def _on_copy_clicked(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self._launch_args)
        self.args_edit.selectAll()
        self.copy_btn.setText("已复制")


class AdminElevationDialog(QDialog):
    """On-demand UAC elevation prompt shown only when starting a Win32 run without admin privileges."""

    def __init__(
        self,
        *,
        tokens: ThemeTokens = LIGHT_TOKENS,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self.setWindowTitle("需要管理员权限")
        self.setModal(True)
        self.setMinimumWidth(470)

        root_lay = QVBoxLayout(self)
        root_lay.setContentsMargins(20, 18, 20, 18)
        root_lay.setSpacing(12)

        title_lbl = QLabel("PC 桌面端需要管理员权限才能操控游戏窗口", self)
        title_lbl.setObjectName("CardTitle")
        root_lay.addWidget(title_lbl)

        body_lbl = QLabel(
            "星塔 PC 客户端通常会以管理员权限运行，Windows 权限隔离会拦截普通权限程序发送的后台点击和按键。\n\n"
            "点击下方按钮即可自动申请管理员权限并重启 SuperVita（预设码与本地配置会自动保留）。",
            self,
        )
        body_lbl.setWordWrap(True)
        body_lbl.setObjectName("MutedLabel")
        root_lay.addWidget(body_lbl)

        hint_lbl = QLabel(
            "提示：如果改用安卓模拟器（ADB），可在「连接与策略」中切换连接模式，无需管理员权限。",
            self,
        )
        hint_lbl.setWordWrap(True)
        hint_lbl.setObjectName("SmallMutedLabel")
        root_lay.addWidget(hint_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch(1)

        self.cancel_btn = QPushButton("取消", self)
        self.cancel_btn.setObjectName("GhostButton")
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.cancel_btn)

        self.elevate_btn = QPushButton("以管理员身份重启", self)
        self.elevate_btn.setObjectName("PrimaryButton")
        self.elevate_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.elevate_btn.setDefault(True)
        self.elevate_btn.setAutoDefault(True)
        self.elevate_btn.clicked.connect(self.accept)
        btn_row.addWidget(self.elevate_btn)

        root_lay.addLayout(btn_row)
        self.elevate_btn.setFocus()
        apply_window_titlebar_theme(self, tokens)


class MainWindow(QMainWindow):
    """Standalone desktop main window for SuperVita."""

    PAGE_ORDER: tuple[tuple[str, str], ...] = (
        ("launch", "出征台"),
        ("live", "实时监控"),
        ("records", "纪录与更新"),
    )

    def __init__(
        self,
        settings_store: SettingsStore | None = None,
        engine: StandaloneMaaEngine | None = None,
        state_bridge: StateBridge | None = None,
        *,
        initial_theme: str | None = None,
        initial_page: str = "launch",
        persist_theme_override: bool = True,
        is_admin_fn: Any = None,
        relaunch_admin_fn: Any = None,
    ) -> None:
        super().__init__()
        self.settings_store = settings_store or SettingsStore()
        self.state_bridge = state_bridge or (engine.state_bridge if engine is not None else StateBridge())
        self.engine = engine or StandaloneMaaEngine(
            project_root=self.settings_store.project_root,
            state_bridge=self.state_bridge,
        )
        self._persist_theme_override = persist_theme_override
        self._is_admin_fn = is_admin_fn if callable(is_admin_fn) else is_running_as_admin
        self._relaunch_admin_fn = relaunch_admin_fn if callable(relaunch_admin_fn) else relaunch_as_admin
        self._app_version = _get_app_version()
        self._maafw_ver = _get_maafw_short_version()

        chosen_theme = (initial_theme or self.settings_store.theme or "light").strip().lower()
        self._tokens: ThemeTokens = THEME_MAP.get(chosen_theme, LIGHT_TOKENS)
        self._nav_buttons: dict[str, NavItemButton] = {}
        self._page_indices: dict[str, int] = {}
        self._window_detected_count = 0

        self.setWindowTitle("SuperVita")
        self.setWindowIcon(build_app_icon(self._tokens))
        self.resize(1280, 720)
        self.setMinimumSize(1040, 640)

        self._build_ui()
        self._wire_signals()
        self.set_wallpaper(self.settings_store.resolved_wallpaper_path())
        self.apply_theme(self._tokens, save=False)
        self.switch_page(initial_page if initial_page in self._page_indices else "launch")

        # Periodic status sync for sidebar badge & LaunchPage running indicator
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(500)
        self._status_timer.timeout.connect(self._sync_engine_status)
        self._status_timer.start()

    def _build_ui(self) -> None:
        self._ambient_root = _AmbientRootWidget(self._tokens, self)
        self.setCentralWidget(self._ambient_root)

        outer = QHBoxLayout(self._ambient_root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ==================== Left Navigation Rail (208px) ====================
        self._sidebar = QFrame(self._ambient_root)
        self._sidebar.setObjectName("Sidebar")
        self._sidebar.setFixedWidth(208)
        sb_lay = QVBoxLayout(self._sidebar)
        sb_lay.setContentsMargins(14, 20, 14, 16)
        sb_lay.setSpacing(6)

        # Brand Block
        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(6, 0, 4, 14)
        brand_row.setSpacing(10)

        self._star_logo = _create_star_logo(30, self._tokens, self._sidebar)
        brand_row.addWidget(self._star_logo)

        brand_text = QVBoxLayout()
        brand_text.setSpacing(1)
        b_title = QLabel("SuperVita", self._sidebar)
        b_title.setObjectName("BrandTitle")
        b_sub = QLabel("星塔自动爬塔", self._sidebar)
        b_sub.setObjectName("BrandSubtitle")
        brand_text.addWidget(b_title)
        brand_text.addWidget(b_sub)
        brand_row.addLayout(brand_text)
        brand_row.addStretch(1)
        sb_lay.addLayout(brand_row)

        # 4 Navigation Items
        for key, label in self.PAGE_ORDER:
            btn = NavItemButton(key, label, self._tokens, self._sidebar)
            btn.clicked.connect(lambda _checked=False, k=key: self.switch_page(k))
            sb_lay.addWidget(btn)
            self._nav_buttons[key] = btn

        sb_lay.addStretch(1)

        # Bottom MaaFw Status Pill
        status_pill = QFrame(self._sidebar)
        status_pill.setObjectName("EngineStatusPill")
        sp_lay = QHBoxLayout(status_pill)
        sp_lay.setContentsMargins(10, 7, 10, 7)
        sp_lay.setSpacing(7)
        self._status_dot = _StatusDot(self._tokens.success, status_pill)
        self._status_lbl = QLabel(f"MaaFw {self._maafw_ver} · 就绪", status_pill)
        self._status_lbl.setObjectName("EngineStatusText")
        sp_lay.addWidget(self._status_dot)
        sp_lay.addWidget(self._status_lbl)
        sp_lay.addStretch(1)
        sb_lay.addWidget(status_pill)

        outer.addWidget(self._sidebar)

        # ==================== Right Main Content Column ====================
        right_col = QWidget(self._ambient_root)
        right_col.setObjectName("TransparentContainer")
        rc_lay = QVBoxLayout(right_col)
        rc_lay.setContentsMargins(0, 0, 0, 0)
        rc_lay.setSpacing(0)

        # Slim Top Header Bar with Sun/Moon theme switcher
        top_bar = QFrame(right_col)
        top_bar.setObjectName("TopHeaderBar")
        top_bar.setFixedHeight(42)
        tb_lay = QHBoxLayout(top_bar)
        tb_lay.setContentsMargins(24, 8, 24, 2)
        tb_lay.setSpacing(10)

        self._header_title = QLabel(f"SuperVita · v{self._app_version}", top_bar)
        self._header_title.setObjectName("HeaderTitle")
        tb_lay.addWidget(self._header_title)
        tb_lay.addStretch(1)

        self._theme_pill = ThemeTogglePill(self._tokens, top_bar)
        self._theme_pill.theme_toggled.connect(self.set_theme)
        tb_lay.addWidget(self._theme_pill)

        rc_lay.addWidget(top_bar)

        # Page Stack
        self._stack = QStackedWidget(right_col)
        self._stack.setObjectName("TransparentContainer")

        self.launch_page = LaunchPage(
            settings_store=self.settings_store,
            engine=self.engine,
            tokens=self._tokens,
            parent=self._stack,
            is_admin_fn=self._is_admin_fn,
        )
        self.live_page = LivePage(
            state_bridge=self.state_bridge,
            engine=self.engine,
            tokens=self._tokens,
            parent=self._stack,
        )
        self.records_page = self._instantiate_records_page()

        self._page_indices["launch"] = self._stack.addWidget(self.launch_page)
        self._page_indices["live"] = self._stack.addWidget(self.live_page)
        self._page_indices["records"] = self._stack.addWidget(self.records_page)

        rc_lay.addWidget(self._stack, 1)
        outer.addWidget(right_col, 1)

    def _instantiate_records_page(self) -> QWidget:
        try:
            from gui.pages.records_page import RecordsPage

            try:
                return RecordsPage(
                    settings_store=self.settings_store,
                    tokens=self._tokens,
                    parent=self._stack,
                    is_live_run_active_cb=lambda: bool(self.engine.status.get("running")),
                )
            except TypeError:
                try:
                    return RecordsPage(self.settings_store, self._tokens)
                except TypeError:
                    return RecordsPage()
        except Exception:
            return _PlaceholderPage(
                "纪录与更新",
                "正在加载纪录与更新页面...",
                self._stack,
            )

    def _wire_signals(self) -> None:
        self.launch_page.start_run_requested.connect(self._on_start_run)
        self.launch_page.resume_run_requested.connect(self._on_start_run)
        self.launch_page.engine_windows_refreshed.connect(self._on_windows_refreshed)
        self.launch_page.elevate_requested.connect(self._on_elevate_requested)

        if hasattr(self.records_page, "theme_changed"):
            try:
                self.records_page.theme_changed.connect(self.set_theme)  # type: ignore[attr-defined]
            except Exception:
                pass

        if hasattr(self.records_page, "wallpaper_changed"):
            try:
                self.records_page.wallpaper_changed.connect(self.set_wallpaper)  # type: ignore[attr-defined]
            except Exception:
                pass

        if hasattr(self.records_page, "update_available_signal"):
            try:
                self.records_page.update_available_signal.connect(self._on_update_available)  # type: ignore[attr-defined]
            except Exception:
                pass

        if hasattr(self.records_page, "auto_update_applied_signal"):
            try:
                self.records_page.auto_update_applied_signal.connect(self._on_auto_update_applied)  # type: ignore[attr-defined]
            except Exception:
                pass

    def schedule_startup_update_check(self, delay_ms: int = 1800) -> bool:
        """Schedule a non-blocking startup update check if enabled in settings."""
        if not bool(self.settings_store.get("auto_check_update", True)):
            return False
        if not hasattr(self.records_page, "check_for_updates"):
            return False
        QTimer.singleShot(
            max(0, int(delay_ms)),
            lambda: self.records_page.check_for_updates(auto_triggered=True),  # type: ignore[attr-defined]
        )
        return True

    def _on_update_available(self, remote_version: str, _size_kb: float) -> None:
        self._header_title.setText(f"SuperVita · v{self._app_version} · 发现新版本 v{remote_version}")

    def _on_auto_update_applied(self, new_version: str) -> None:
        self._header_title.setText(f"SuperVita · 已更新至 v{new_version}（重启生效）")

    def switch_page(self, key: str) -> None:
        idx = self._page_indices.get(key)
        if idx is None:
            return
        self._stack.setCurrentIndex(idx)
        for k, btn in self._nav_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(k == key)
            btn.blockSignals(False)
            btn.update()

    def current_page_key(self) -> str:
        cur = self._stack.currentIndex()
        for k, idx in self._page_indices.items():
            if idx == cur:
                return k
        return "launch"

    def set_theme(self, name: str) -> None:
        norm = str(name or "light").strip().lower()
        tokens = THEME_MAP.get(norm, LIGHT_TOKENS)
        self.apply_theme(tokens, save=self._persist_theme_override)

    def apply_theme(self, tokens: ThemeTokens, *, save: bool = False) -> None:
        self._tokens = tokens
        if save:
            self.settings_store.set("theme", tokens.name, auto_save=True)

        app = QApplication.instance()
        qss = build_stylesheet(tokens)
        if app is not None:
            app.setStyleSheet(qss)
        else:
            self.setStyleSheet(qss)

        self._ambient_root.apply_theme(tokens)
        if hasattr(self._star_logo, "apply_theme"):
            self._star_logo.apply_theme(tokens)  # type: ignore[attr-defined]
        self._theme_pill.apply_theme(tokens)
        for btn in self._nav_buttons.values():
            btn.apply_theme(tokens)
        self._status_dot.set_color(tokens.success)

        for page in (self.launch_page, self.live_page, self.records_page):
            if hasattr(page, "apply_theme"):
                try:
                    page.apply_theme(tokens)  # type: ignore[attr-defined]
                except Exception:
                    pass

        apply_window_titlebar_theme(self, tokens)

    def set_wallpaper(self, path: Path | str | None) -> None:
        if path is None or str(path).strip() == "":
            self._ambient_root.set_wallpaper(None)
            return
        p = Path(path)
        if not p.is_absolute():
            p = (self.settings_store.project_root / p).resolve()
        self._ambient_root.set_wallpaper(p if p.is_file() else None)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        apply_window_titlebar_theme(self, self._tokens)

    def _show_non_16_9_warning(self, aspect_info: dict[str, Any]) -> None:
        dlg = AspectRatioWarningDialog(aspect_info, tokens=self._tokens, parent=self)
        dlg.exec()

    def _prompt_admin_elevation(self) -> bool:
        dlg = AdminElevationDialog(tokens=self._tokens, parent=self)
        return dlg.exec() == int(QDialog.DialogCode.Accepted)

    def _trigger_admin_relaunch(self) -> bool:
        ok, err = self._relaunch_admin_fn(self.settings_store.project_root)
        if ok:
            self.close()
            return True
        if err:
            QMessageBox.information(self, "未能切换管理员权限", err)
        return False

    def _on_elevate_requested(self) -> None:
        if bool(self._is_admin_fn()):
            self.launch_page.refresh_admin_badge()
            return
        self._trigger_admin_relaunch()

    def _on_start_run(self, config: RunConfig) -> None:
        if self.engine.status.get("running"):
            self.switch_page("live")
            return
        if is_win32_controller(config.controller_type) and not bool(self._is_admin_fn()):
            if self._prompt_admin_elevation():
                self._trigger_admin_relaunch()
            return
        aspect_info = self.engine.inspect_target_window(config)
        if aspect_info is not None and not aspect_info.get("ok", True):
            issue = str(aspect_info.get("issue") or "")
            if issue == "minimized":
                QMessageBox.warning(
                    self,
                    "游戏窗口已最小化",
                    "检测到目标游戏窗口当前处于最小化状态，后台截图无法获取画面。\n\n请先还原游戏窗口后再点击启动。",
                )
                return
            if issue == "non_16_9":
                self._show_non_16_9_warning(aspect_info)
                return
        try:
            self.engine.start(config)
        except Exception as exc:
            QMessageBox.warning(self, "无法启动自动爬塔", f"启动失败：{exc}")
            return
        self.launch_page.set_running_state(True)
        self.switch_page("live")

    def _on_windows_refreshed(self, count: int) -> None:
        self._window_detected_count = int(count)
        self._sync_engine_status()

    def _sync_engine_status(self) -> None:
        st = self.engine.status
        running = bool(st.get("running"))
        stopping = bool(st.get("stopping"))
        self.launch_page.set_running_state(running)

        if stopping:
            self._status_dot.set_color(self._tokens.gold)
            self._status_lbl.setText(f"MaaFw {self._maafw_ver} · 停止中")
        elif running:
            fl = str(st.get("floor") or "运行中")
            self._status_dot.set_color(self._tokens.success)
            self._status_lbl.setText(f"MaaFw {self._maafw_ver} · {fl}")
        elif self._window_detected_count > 0:
            self._status_dot.set_color(self._tokens.success)
            self._status_lbl.setText(f"MaaFw {self._maafw_ver} · 已连接")
        else:
            self._status_dot.set_color(self._tokens.success)
            self._status_lbl.setText(f"MaaFw {self._maafw_ver} · 就绪")

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._status_timer.stop()
        self.live_page.stop_polling()
        if hasattr(self.records_page, "wait_for_updater"):
            try:
                self.records_page.wait_for_updater(1500)  # type: ignore[attr-defined]
            except Exception:
                pass
        try:
            if self.engine.status.get("running"):
                self.engine.stop(wait_timeout=1.5)
        except Exception:
            pass
        super().closeEvent(event)
