"""Pure PySide6 QPainter custom widgets for AutoTowerEX Studio.

All widgets follow the shared :class:`gui.contracts.ThemeTokens` design system
(Soft Astral Pearl light theme & Soft Twilight Slate dark theme) and expose
``apply_theme(tokens: ThemeTokens)`` with zero external plotting dependencies.
"""

from __future__ import annotations

import math
from typing import Any

from PySide6.QtCore import (
    QEasingCurve,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    Property,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QAbstractButton, QSizePolicy, QToolTip, QWidget

from gui.contracts import LIGHT_TOKENS, ThemeTokens

SCORE_BIN_LABELS: tuple[str, ...] = (
    "<8.0k",
    "8.0-8.5k",
    "8.5-9.0k",
    "9.0-9.5k",
    "9.5-10k",
    "10k+",
)

_BIN_FRIENDLY_RANGE: dict[str, str] = {
    "<8.0k": "< 8,000 分",
    "8.0-8.5k": "8,000 – 8,499 分",
    "8.5-9.0k": "8,500 – 8,999 分",
    "9.0-9.5k": "9,000 – 9,499 分 (彩评 Lv.31+)",
    "9.5-10k": "9,500 – 9,999 分 (彩评 Lv.32+)",
    "10k+": "≥ 10,000 分 (高彩评 Lv.34+)",
}


def _ui_font(point_size: float, *, bold: bool = False) -> QFont:
    font = QFont("Microsoft YaHei UI")
    font.setStyleHint(QFont.StyleHint.SansSerif)
    font.setPointSizeF(point_size)
    font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    return font


def _star_path(cx: float, cy: float, radius: float, waist: float) -> QPainterPath:
    """Create a crisp 4-point astral star with concave quadratic Bezier arms."""
    path = QPainterPath()
    top = QPointF(cx, cy - radius)
    right = QPointF(cx + radius, cy)
    bottom = QPointF(cx, cy + radius)
    left = QPointF(cx - radius, cy)

    path.moveTo(top)
    path.quadTo(QPointF(cx + waist, cy - waist), right)
    path.quadTo(QPointF(cx + waist, cy + waist), bottom)
    path.quadTo(QPointF(cx - waist, cy + waist), left)
    path.quadTo(QPointF(cx - waist, cy - waist), top)
    path.closeSubpath()
    return path


class StarLogoWidget(QWidget):
    """Crisp 4-point starlight emblem with subtle aqua-to-gold gradient."""

    def __init__(
        self,
        size: int = 28,
        tokens: ThemeTokens | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._size = max(16, int(size))
        self._tokens: ThemeTokens = tokens or LIGHT_TOKENS
        self.setFixedSize(self._size, self._size)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(self._size, self._size)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        s = float(min(self.width(), self.height()))
        cx = s * 0.45
        cy = s * 0.54
        main_r = s * 0.41
        main_w = main_r * 0.21

        # Subtle luminous halo behind star in dark mode
        if self._tokens.is_dark:
            halo = QRadialGradient(QPointF(cx, cy), main_r * 1.15)
            c_glow = QColor(self._tokens.toggle_on_start)
            c_glow.setAlpha(58)
            c_mid = QColor(self._tokens.gold)
            c_mid.setAlpha(24)
            c_end = QColor(self._tokens.gold)
            c_end.setAlpha(0)
            halo.setColorAt(0.0, c_glow)
            halo.setColorAt(0.55, c_mid)
            halo.setColorAt(1.0, c_end)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(halo))
            painter.drawEllipse(QPointF(cx, cy), main_r * 1.12, main_r * 1.12)

        # Aqua -> luminous pearl -> champagne-gold diagonal gradient
        grad = QLinearGradient(
            QPointF(cx - main_r, cy - main_r),
            QPointF(cx + main_r, cy + main_r),
        )
        grad.setColorAt(0.0, QColor(self._tokens.toggle_on_start))
        if self._tokens.is_dark:
            grad.setColorAt(0.48, QColor("#F8FAFC"))
            grad.setColorAt(1.0, QColor(self._tokens.gold))
        else:
            grad.setColorAt(0.45, QColor("#E9C477"))
            grad.setColorAt(1.0, QColor(self._tokens.gold))

        main_star = _star_path(cx, cy, main_r, main_w)
        edge_color = QColor("#FFFFFF" if self._tokens.is_dark else "#B47A19")
        edge_color.setAlpha(110 if self._tokens.is_dark else 95)
        painter.setPen(QPen(edge_color, max(0.75, s * 0.03)))
        painter.setBrush(QBrush(grad))
        painter.drawPath(main_star)

        # Inner highlight core
        inner_star = _star_path(cx, cy, main_r * 0.38, main_w * 0.45)
        inner_c = QColor("#FFFFFF")
        inner_c.setAlpha(185 if self._tokens.is_dark else 160)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(inner_c)
        painter.drawPath(inner_star)

        # Tiny secondary companion sparkle at upper-right
        sx = s * 0.80
        sy = s * 0.22
        sr = s * 0.145
        spark = _star_path(sx, sy, sr, sr * 0.26)
        painter.setBrush(QColor(self._tokens.gold))
        painter.drawPath(spark)

        painter.end()


class ToggleSwitch(QAbstractButton):
    """Smooth 44x24px pill toggle switch with aqua-to-champagne-gold ON gradient."""

    def __init__(
        self,
        checked: bool | QWidget = False,
        tokens: ThemeTokens | None = None,
        parent: QWidget | None = None,
    ) -> None:
        if isinstance(checked, QWidget) and parent is None:
            parent = checked
            checked = False
        super().__init__(parent)
        self._tokens: ThemeTokens = tokens or LIGHT_TOKENS
        self._thumb_pos: float = 1.0 if checked else 0.0

        self._anim = QPropertyAnimation(self, b"thumbPos", self)
        self._anim.setDuration(155)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self.setCheckable(True)
        self.setChecked(bool(checked))
        self.setFixedSize(44, 24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.toggled.connect(self._on_toggled)

    def _get_thumb_pos(self) -> float:
        return self._thumb_pos

    def _set_thumb_pos(self, pos: float) -> None:
        self._thumb_pos = max(0.0, min(1.0, float(pos)))
        self.update()

    thumbPos = Property(float, _get_thumb_pos, _set_thumb_pos)  # noqa: N815

    def _sync_thumb_immediately(self) -> None:
        anim = getattr(self, "_anim", None)
        if anim is not None:
            anim.stop()
        self._thumb_pos = 1.0 if self.isChecked() else 0.0
        self.update()

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        super().setChecked(bool(checked))
        if self.signalsBlocked() or not self.isVisible():
            self._sync_thumb_immediately()

    def checkStateSet(self) -> None:  # noqa: N802
        super().checkStateSet()
        if self.signalsBlocked() or not self.isVisible():
            self._sync_thumb_immediately()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self._anim.state() != QPropertyAnimation.State.Running:
            target = 1.0 if self.isChecked() else 0.0
            if abs(self._thumb_pos - target) > 1e-6:
                self._thumb_pos = target
                self.update()

    def _on_toggled(self, checked: bool) -> None:
        target = 1.0 if checked else 0.0
        self._anim.stop()
        if self.isVisible():
            self._anim.setStartValue(self._thumb_pos)
            self._anim.setEndValue(target)
            self._anim.start()
        else:
            self._thumb_pos = target
            self.update()

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(44, 24)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w = float(self.width())
        h = float(self.height())
        track_rect = QRectF(1.0, 1.0, w - 2.0, h - 2.0)
        radius = track_rect.height() / 2.0
        t = self._thumb_pos

        # Base OFF track
        off_bg = QColor(self._tokens.toggle_off_bg)
        if not self.isEnabled():
            off_bg.setAlpha(130)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(off_bg)
        painter.drawRoundedRect(track_rect, radius, radius)

        # Aqua -> Champagne-Gold ON track overlay scaled by thumb progress
        if t > 0.001:
            c_start = QColor(self._tokens.toggle_on_start)
            c_end = QColor(self._tokens.toggle_on_end)
            alpha = int(round(255 * t * (0.65 if not self.isEnabled() else 1.0)))
            c_start.setAlpha(alpha)
            c_end.setAlpha(alpha)
            grad = QLinearGradient(track_rect.left(), 0.0, track_rect.right(), 0.0)
            grad.setColorAt(0.0, c_start)
            grad.setColorAt(1.0, c_end)
            painter.setBrush(QBrush(grad))
            painter.drawRoundedRect(track_rect, radius, radius)

        # Crisp hairline track rim
        if t > 0.5:
            rim = QColor("#FFFFFF" if self._tokens.is_dark else "#D99B26")
            rim.setAlpha(72 if self._tokens.is_dark else 85)
        else:
            rim = QColor(self._tokens.border_strong if self._tokens.is_dark else self._tokens.border)
            rim.setAlpha(185)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(rim, 1.0))
        painter.drawRoundedRect(track_rect, radius, radius)

        # Thumb geometry
        margin = 3.0
        thumb_d = h - 2.0 * margin
        travel = w - 2.0 * margin - thumb_d
        tx = margin + travel * t
        ty = margin

        # Soft thumb drop shadow
        shadow_color = QColor(12, 18, 30, 75 if self._tokens.is_dark else 45)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(shadow_color)
        painter.drawEllipse(QRectF(tx, ty + 1.0, thumb_d, thumb_d))

        # Crisp luminous thumb
        thumb_color = QColor("#F8FAFC" if self._tokens.is_dark else "#FFFFFF")
        if not self.isEnabled():
            thumb_color.setAlpha(185)
        thumb_rim = QColor(255, 255, 255, 190) if self._tokens.is_dark else QColor(148, 163, 184, 90)
        painter.setPen(QPen(thumb_rim, 0.75))
        painter.setBrush(thumb_color)
        painter.drawEllipse(QRectF(tx, ty, thumb_d, thumb_d))

        painter.end()


class ThinProgressBar(QWidget):
    """Sleek rounded pill progress bar with customizable accent color."""

    def __init__(
        self,
        parent: QWidget | ThemeTokens | None = None,
        *,
        tokens: ThemeTokens | None = None,
        accent_color: str | None = None,
        bar_height: int = 8,
    ) -> None:
        if isinstance(parent, ThemeTokens) and tokens is None:
            tokens = parent
            parent = None
        super().__init__(parent)
        self._tokens: ThemeTokens = tokens or LIGHT_TOKENS
        self._accent_color: str | None = accent_color
        self._minimum: int = 0
        self._maximum: int = 100
        self._value: int = 0
        self._bar_height: int = max(4, int(bar_height))

        self.setMinimumWidth(64)
        self.setFixedHeight(self._bar_height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def setBarHeight(self, height: int) -> None:  # noqa: N802
        self._bar_height = max(4, int(height))
        self.setFixedHeight(self._bar_height)
        self.update()

    def setAccentColor(self, color: str | QColor | None) -> None:  # noqa: N802
        if isinstance(color, QColor):
            self._accent_color = color.name()
        else:
            self._accent_color = color
        self.update()

    def set_accent_color(self, color: str | QColor | None) -> None:
        self.setAccentColor(color)

    def setRange(self, minimum: int, maximum: int) -> None:  # noqa: N802
        self._minimum = int(minimum)
        self._maximum = max(self._minimum, int(maximum))
        self._value = max(self._minimum, min(self._maximum, self._value))
        self.update()

    def setValue(self, value: int) -> None:  # noqa: N802
        self._value = max(self._minimum, min(self._maximum, int(value)))
        self.update()

    def setProgress(self, ratio: float) -> None:  # noqa: N802
        clamped = max(0.0, min(1.0, float(ratio)))
        span = self._maximum - self._minimum
        if span <= 0:
            self._minimum = 0
            self._maximum = 1000
            span = 1000
        self._value = self._minimum + int(round(clamped * span))
        self.update()

    def set_progress(self, value: float, maximum: float | None = None) -> None:
        if maximum is None:
            self.setProgress(value)
        elif maximum <= 0:
            self.setProgress(0.0)
        else:
            self.setProgress(float(value) / float(maximum))

    def set_value(self, value: float, maximum: float | None = None) -> None:
        self.set_progress(value, maximum)

    def value(self) -> int:
        return self._value

    def minimum(self) -> int:
        return self._minimum

    def maximum(self) -> int:
        return self._maximum

    def ratio(self) -> float:
        span = self._maximum - self._minimum
        if span <= 0:
            return 0.0
        return max(0.0, min(1.0, (self._value - self._minimum) / float(span)))

    def sizeHint(self) -> QSize:
        return QSize(180, self._bar_height)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w = float(self.width())
        h = float(self.height())
        if w <= 2.0 or h <= 1.0:
            painter.end()
            return

        rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
        radius = rect.height() / 2.0

        # Track
        track_c = QColor("#1F2739" if self._tokens.is_dark else "#E7EDF6")
        border_c = QColor(self._tokens.border)
        border_c.setAlpha(125 if self._tokens.is_dark else 165)
        painter.setPen(QPen(border_c, 0.75))
        painter.setBrush(track_c)
        painter.drawRoundedRect(rect, radius, radius)

        # Fill
        ratio = self.ratio()
        if ratio > 0.0:
            fill_w = max(rect.height(), rect.width() * ratio)
            fill_w = min(rect.width(), fill_w)
            fill_rect = QRectF(rect.left(), rect.top(), fill_w, rect.height())

            grad = QLinearGradient(fill_rect.left(), 0.0, fill_rect.right(), 0.0)
            if self._accent_color:
                base_c = QColor(self._accent_color)
                hi_c = base_c.lighter(118 if self._tokens.is_dark else 112)
                grad.setColorAt(0.0, hi_c)
                grad.setColorAt(1.0, base_c)
            else:
                grad.setColorAt(0.0, QColor(self._tokens.toggle_on_start))
                grad.setColorAt(1.0, QColor(self._tokens.toggle_on_end))

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(grad))
            painter.drawRoundedRect(fill_rect, radius, radius)

        painter.end()


class GroupedBarChartWidget(QWidget):
    """Anti-aliased grouped bar histogram across the 6 Tower 8 score bins.

    Visualizes Baseline vs Candidate distributions with the signature vertical
    dashed champagne-gold threshold line and rounded ``9000 彩评线`` pill
    callout, hover tooltips, and instant light/dark theme switching.
    """

    def __init__(
        self,
        tokens: ThemeTokens | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens: ThemeTokens = tokens or LIGHT_TOKENS
        self._bins: tuple[str, ...] = SCORE_BIN_LABELS
        self._baseline_rates: list[float] = [0.0] * len(self._bins)
        self._candidate_rates: list[float] = [0.0] * len(self._bins)
        self._baseline_counts: list[int] = [0] * len(self._bins)
        self._candidate_counts: list[int] = [0] * len(self._bins)
        self._baseline_label: str = "对照组"
        self._candidate_label: str = "当前"
        self._threshold_label: str = "9000 彩评线"
        self._is_preview: bool = False
        self._hovered_bin: int = -1
        self._bin_rects: list[QRectF] = []

        self.setMouseTracking(True)
        self.setMinimumSize(320, 200)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def set_series_labels(self, baseline_label: str, candidate_label: str) -> None:
        self._baseline_label = str(baseline_label or "对照组")
        self._candidate_label = str(candidate_label or "当前")
        self.update()

    def set_threshold_label(self, label: str) -> None:
        self._threshold_label = str(label or "9000 彩评线")
        self.update()

    @staticmethod
    def _extract_bin(hist: dict[str, Any] | None, label: str) -> tuple[float, int]:
        if not hist or label not in hist:
            return 0.0, 0
        raw = hist[label]
        if isinstance(raw, dict):
            rate = float(raw.get("rate", 0.0) or 0.0)
            count = int(raw.get("count", 0) or 0)
            return max(0.0, min(1.0, rate)), max(0, count)
        if isinstance(raw, (int, float)):
            val = float(raw)
            if val > 1.0:
                val /= 100.0
            return max(0.0, min(1.0, val)), 0
        return 0.0, 0

    def set_data(
        self,
        baseline_hist: dict[str, Any] | None,
        candidate_hist: dict[str, Any] | None = None,
        *,
        is_preview: bool = False,
    ) -> None:
        """Load 6-bin histograms (accepts ``BenchmarkResult.score_histogram``)."""
        b_rates: list[float] = []
        b_counts: list[int] = []
        c_rates: list[float] = []
        c_counts: list[int] = []

        cand_src = candidate_hist if candidate_hist is not None else baseline_hist
        for label in self._bins:
            br, bc = self._extract_bin(baseline_hist, label)
            cr, cc = self._extract_bin(cand_src, label)
            b_rates.append(br)
            b_counts.append(bc)
            c_rates.append(cr)
            c_counts.append(cc)

        self._baseline_rates = b_rates
        self._baseline_counts = b_counts
        self._candidate_rates = c_rates
        self._candidate_counts = c_counts
        self._is_preview = bool(is_preview)
        self.update()

    def format_bin_tooltip(self, index: int) -> str:
        if not (0 <= index < len(self._bins)):
            return ""
        label = self._bins[index]
        friendly = _BIN_FRIENDLY_RANGE.get(label, label)
        br = self._baseline_rates[index] * 100.0
        cr = self._candidate_rates[index] * 100.0
        bc = self._baseline_counts[index]
        cc = self._candidate_counts[index]
        delta = cr - br
        b_cnt_str = f" ({bc} 局)" if bc > 0 else ""
        c_cnt_str = f" ({cc} 局)" if cc > 0 else ""
        preview_note = "<br/><span style='color:#94A3B8;'>示例数据</span>" if self._is_preview else ""
        return (
            f"<b>{friendly}</b><br/>"
            f"{self._baseline_label}: {br:.1f}%{b_cnt_str}<br/>"
            f"{self._candidate_label}: {cr:.1f}%{c_cnt_str}<br/>"
            f"差值: {delta:+.1f}%{preview_note}"
        )

    def _compute_y_ceiling(self) -> float:
        peak = max([0.0, *self._baseline_rates, *self._candidate_rates])
        if peak <= 0.01:
            return 0.40
        target = peak * 1.24
        for step in (0.16, 0.20, 0.24, 0.32, 0.40, 0.48, 0.60, 0.80, 1.00):
            if target <= step:
                return step
        return 1.0

    def _rounded_top_bar_path(self, rect: QRectF, radius: float) -> QPainterPath:
        r = min(radius, rect.width() / 2.0, rect.height())
        path = QPainterPath()
        if r <= 0.5 or rect.height() <= 1.0:
            path.addRect(rect)
            return path
        path.moveTo(rect.left(), rect.bottom())
        path.lineTo(rect.left(), rect.top() + r)
        path.quadTo(rect.left(), rect.top(), rect.left() + r, rect.top())
        path.lineTo(rect.right() - r, rect.top())
        path.quadTo(rect.right(), rect.top(), rect.right(), rect.top() + r)
        path.lineTo(rect.right(), rect.bottom())
        path.closeSubpath()
        return path

    def sizeHint(self) -> QSize:
        return QSize(560, 250)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position()
        hit = -1
        for idx, rect in enumerate(self._bin_rects):
            if rect.contains(pos):
                hit = idx
                break
        if hit != self._hovered_bin:
            self._hovered_bin = hit
            self.update()
        if hit >= 0:
            QToolTip.showText(event.globalPosition().toPoint(), self.format_bin_tooltip(hit), self)
        else:
            QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._hovered_bin != -1:
            self._hovered_bin = -1
            self.update()
        QToolTip.hideText()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        w = float(self.width())
        h = float(self.height())
        if w < 120 or h < 90:
            painter.end()
            return

        left_pad = 44.0
        right_pad = 14.0
        top_pad = 40.0
        bottom_pad = 30.0
        plot = QRectF(left_pad, top_pad, w - left_pad - right_pad, h - top_pad - bottom_pad)
        if plot.width() <= 20.0 or plot.height() <= 20.0:
            painter.end()
            return

        n_bins = len(self._bins)
        slot_w = plot.width() / float(n_bins)
        x_9000 = plot.left() + 3.0 * slot_w  # Exact boundary between 8.5-9.0k and 9.0-9.5k

        # Subtle warm highlight tint on >=9000 rainbow zone
        rainbow_zone = QRectF(x_9000, plot.top(), plot.right() - x_9000, plot.height())
        aura = QColor(self._tokens.chart_gold)
        aura.setAlpha(15 if self._tokens.is_dark else 18)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(aura)
        painter.drawRoundedRect(rainbow_zone, 6.0, 6.0)

        # Horizontal grid lines & Y-axis ticks (4 intervals)
        y_ceil = self._compute_y_ceiling()
        grid_steps = 4
        axis_font = _ui_font(8.5)
        painter.setFont(axis_font)
        fm_axis = QFontMetrics(axis_font)

        grid_c = QColor(self._tokens.chart_grid)
        grid_c.setAlpha(140 if self._tokens.is_dark else 190)
        muted_c = QColor(self._tokens.text_muted)

        for i in range(grid_steps + 1):
            frac = i / float(grid_steps)
            y = plot.bottom() - frac * plot.height()
            pen_grid = QPen(grid_c, 1.0 if i == 0 else 0.85)
            painter.setPen(pen_grid)
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))

            pct_txt = f"{int(round(y_ceil * frac * 100.0))}%"
            painter.setPen(muted_c)
            lbl_rect = QRectF(0.0, y - fm_axis.height() / 2.0, left_pad - 8.0, float(fm_axis.height()))
            painter.drawText(lbl_rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, pct_txt)

        # Top-left preview watermark badge (only before first real run)
        if self._is_preview:
            preview_font = _ui_font(8.0)
            painter.setFont(preview_font)
            p_color = QColor(self._tokens.text_muted)
            p_color.setAlpha(175)
            painter.setPen(p_color)
            painter.drawText(
                QRectF(plot.left(), 6.0, 120.0, 20.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                "示例数据",
            )

        # Top-right Legend (Baseline dot + label, Candidate dot + label)
        legend_font = _ui_font(9.0)
        painter.setFont(legend_font)
        fm_leg = QFontMetrics(legend_font)
        dot_d = 8.0
        leg_items = [
            (self._baseline_label, QColor(self._tokens.chart_baseline)),
            (self._candidate_label, QColor(self._tokens.chart_candidate)),
        ]
        leg_x = plot.right()
        leg_y = 16.0
        for label_txt, dot_col in reversed(leg_items):
            tw = float(fm_leg.horizontalAdvance(label_txt))
            leg_x -= tw
            painter.setPen(QColor(self._tokens.text_muted))
            painter.drawText(
                QRectF(leg_x, leg_y - fm_leg.height() / 2.0, tw + 2.0, float(fm_leg.height())),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                label_txt,
            )
            leg_x -= (dot_d + 6.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(dot_col)
            painter.drawEllipse(QRectF(leg_x, leg_y - dot_d / 2.0, dot_d, dot_d))
            leg_x -= 14.0

        # Grouped Bars across 6 score bins
        bar_w = max(8.0, min(24.0, slot_w * 0.28))
        bar_gap = max(3.0, min(7.0, slot_w * 0.08))
        pair_w = 2.0 * bar_w + bar_gap
        bar_radius = min(5.0, bar_w * 0.35)

        base_col = QColor(self._tokens.chart_baseline)
        cand_col = QColor(self._tokens.chart_candidate)

        self._bin_rects = []
        painter.setFont(axis_font)
        for idx, bin_lbl in enumerate(self._bins):
            slot_left = plot.left() + idx * slot_w
            slot_rect = QRectF(slot_left, plot.top(), slot_w, plot.height() + bottom_pad)
            self._bin_rects.append(slot_rect)

            # Hover backdrop highlight
            if idx == self._hovered_bin:
                hi_bg = QColor(self._tokens.text)
                hi_bg.setAlpha(14 if self._tokens.is_dark else 10)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(hi_bg)
                painter.drawRoundedRect(
                    QRectF(slot_left + 3.0, plot.top() + 2.0, slot_w - 6.0, plot.height() - 2.0),
                    6.0,
                    6.0,
                )

            pair_left = slot_left + (slot_w - pair_w) / 2.0
            for series_idx, (rate, col) in enumerate(
                ((self._baseline_rates[idx], base_col), (self._candidate_rates[idx], cand_col))
            ):
                bx = pair_left + series_idx * (bar_w + bar_gap)
                bh = (rate / y_ceil) * plot.height() if y_ceil > 0 else 0.0
                if rate > 0.0:
                    bh = max(3.0, min(plot.height(), bh))
                else:
                    bh = 0.0
                if bh > 0.0:
                    brect = QRectF(bx, plot.bottom() - bh, bar_w, bh)
                    bpath = self._rounded_top_bar_path(brect, bar_radius)
                    grad = QLinearGradient(brect.left(), brect.top(), brect.left(), brect.bottom())
                    top_c = col.lighter(116 if idx == self._hovered_bin else 108)
                    bot_c = col.darker(104 if self._tokens.is_dark else 102)
                    grad.setColorAt(0.0, top_c)
                    grad.setColorAt(1.0, bot_c)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QBrush(grad))
                    painter.drawPath(bpath)

            # X-axis bin label
            lbl_color = QColor(self._tokens.text if idx == self._hovered_bin else self._tokens.text_muted)
            painter.setPen(lbl_color)
            x_lbl_rect = QRectF(slot_left - 2.0, plot.bottom() + 6.0, slot_w + 4.0, bottom_pad - 6.0)
            painter.drawText(x_lbl_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, bin_lbl)

        # Signature 9000 Rainbow Threshold Vertical Dashed Gold Line + Pill Callout
        gold_c = QColor(self._tokens.chart_gold)
        pill_font = _ui_font(8.5, bold=True)
        painter.setFont(pill_font)
        fm_pill = QFontMetrics(pill_font)
        pill_w = float(fm_pill.horizontalAdvance(self._threshold_label)) + 20.0
        pill_h = 22.0
        pill_x = max(plot.left() + 2.0, min(plot.right() - pill_w - 2.0, x_9000 - pill_w / 2.0))
        pill_y = max(4.0, plot.top() - pill_h / 2.0 - 3.0)
        pill_rect = QRectF(pill_x, pill_y, pill_w, pill_h)

        dash_pen = QPen(gold_c, 1.6, Qt.PenStyle.CustomDashLine)
        dash_pen.setDashPattern([4.0, 3.5])
        painter.setPen(dash_pen)
        painter.drawLine(QPointF(x_9000, pill_rect.bottom() + 1.0), QPointF(x_9000, plot.bottom()))

        # Gold pill callout
        pill_grad = QLinearGradient(pill_rect.left(), pill_rect.top(), pill_rect.right(), pill_rect.bottom())
        pill_grad.setColorAt(0.0, gold_c.lighter(106))
        pill_grad.setColorAt(1.0, gold_c)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(pill_grad))
        painter.drawRoundedRect(pill_rect, pill_h / 2.0, pill_h / 2.0)

        painter.setPen(QColor("#1A202E"))
        painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, self._threshold_label)

        painter.end()
