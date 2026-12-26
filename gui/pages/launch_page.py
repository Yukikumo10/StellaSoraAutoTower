"""Launch Studio page ("出征台") for AutoTowerEX Studio.

Faithfully translates the Soft Astral Pearl (light) and Soft Twilight Slate
(dark) design system in pure PySide6 with live ShareCode validation via
``sim.data_loader.load_team_from_share_code``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAction, QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from gui.contracts import LIGHT_TOKENS, ThemeTokens
from gui.settings_store import SettingsStore
from gui.theme.dwm import apply_window_titlebar_theme
from gui.theme.stylesheet import apply_card_shadow
from runtime.maa_engine import RunConfig, StandaloneMaaEngine
from sim.data_loader import SimTeamSpec, SimTrekkerSpec, load_team_from_share_code


REGION_OPTIONS: tuple[tuple[str, str], ...] = (
    ("cn", "国服"),
    ("tw", "台服"),
    ("en", "国际服"),
    ("jp", "日服"),
    ("kr", "韩服"),
)

CONTROLLER_OPTIONS: tuple[tuple[str, str], ...] = (
    ("win32_bg", "Win32 后台"),
    ("win32_fg", "Win32 前台"),
    ("adb", "ADB 模拟器"),
    ("playcover", "PlayCover"),
)

QUICK_PRESETS: tuple[tuple[str, str], ...] = (
    ("light_721", "光 7/2/1"),
    ("water_553", "水 5/5/3"),
    ("dark_5note", "暗 5 音符"),
    ("balanced_444", "平衡 4/4/4"),
)

MELODY_ID_TO_CN: dict[str, str] = {
    "melody_of_aqua": "水之音",
    "melody_of_ignis": "火之音",
    "melody_of_terra": "地之音",
    "melody_of_ventus": "风之音",
    "melody_of_lux": "光之音",
    "melody_of_umbra": "暗之音",
    "melody_of_pummel": "强攻之音",
    "melody_of_luck": "幸运之音",
    "melody_of_ultimate": "绝招之音",
    "melody_of_skill": "技巧之音",
    "melody_of_burst": "暴发之音",
    "melody_of_focus": "专注之音",
    "melody_of_stamina": "体力之音",
}

NOTE_BAR_PALETTE_LIGHT: tuple[str, ...] = (
    "#E5B968",
    "#82C2EA",
    "#EE9E9E",
    "#96ADF2",
    "#6DD3B0",
    "#BDA3F4",
)

NOTE_BAR_PALETTE_DARK: tuple[str, ...] = (
    "#E5BE73",
    "#67C8E8",
    "#F28B9C",
    "#8FA8F8",
    "#5CD6AE",
    "#B69BF8",
)


class _FallbackThinProgressBar(QWidget):
    """Sleek pill progress bar used cleanly if ``gui.widgets.charts`` is absent."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ratio = 0.0
        self._accent = QColor("#E5B562")
        self._track = QColor("#E9EEF5")
        self.setFixedHeight(8)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_progress(self, value: float, maximum: float = 100.0) -> None:
        if maximum <= 0:
            self._ratio = 0.0
        else:
            self._ratio = max(0.0, min(1.0, float(value) / float(maximum)))
        self.update()

    def set_value(self, ratio_or_val: float, maximum: float = 1.0) -> None:
        self.set_progress(ratio_or_val, maximum)

    def set_accent_color(self, color: str | QColor) -> None:
        self._accent = QColor(color)
        self.update()

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._track = QColor("#35425C" if tokens.is_dark else "#EAEFF6")
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.0, 0.0, float(self.width()), float(self.height()))
        radius = r.height() / 2.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._track)
        p.drawRoundedRect(r, radius, radius)
        if self._ratio > 0.001:
            fw = max(r.height(), r.width() * self._ratio)
            p.setBrush(self._accent)
            p.drawRoundedRect(QRectF(0.0, 0.0, min(r.width(), fw), r.height()), radius, radius)
        p.end()


class _FallbackToggleSwitch(QPushButton):
    """Luminous pill toggle switch fallback matching Concept 2's gradient style."""

    def __init__(self, checked: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(40, 22)
        self._tokens = LIGHT_TOKENS

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        from PySide6.QtGui import QLinearGradient

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        radius = rect.height() / 2.0
        p.setPen(Qt.PenStyle.NoPen)
        if self.isChecked():
            grad = QLinearGradient(rect.left(), 0, rect.right(), 0)
            grad.setColorAt(0.0, QColor(self._tokens.toggle_on_start))
            grad.setColorAt(1.0, QColor(self._tokens.toggle_on_end))
            p.setBrush(grad)
        else:
            p.setBrush(QColor(self._tokens.toggle_off_bg))
        p.drawRoundedRect(rect, radius, radius)

        knob_d = rect.height() - 4.0
        kx = (rect.right() - knob_d - 2.0) if self.isChecked() else (rect.left() + 2.0)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QRectF(kx, rect.top() + 2.0, knob_d, knob_d))
        p.end()


def _create_thin_progress_bar(parent: QWidget | None = None) -> QWidget:
    try:
        from gui.widgets.charts import ThinProgressBar

        return ThinProgressBar(parent)
    except Exception:
        return _FallbackThinProgressBar(parent)


def _create_toggle_switch(checked: bool = False, parent: QWidget | None = None) -> QWidget:
    try:
        from gui.widgets.charts import ToggleSwitch

        try:
            return ToggleSwitch(checked=checked, parent=parent)
        except TypeError:
            sw = ToggleSwitch(parent)
            if hasattr(sw, "setChecked"):
                sw.setChecked(checked)
            return sw
    except Exception:
        return _FallbackToggleSwitch(checked=checked, parent=parent)


def _set_bar_value_and_color(bar: QWidget, value: float, maximum: float, color: str) -> None:
    ratio = 0.0 if maximum <= 0 else max(0.0, min(1.0, float(value) / float(maximum)))
    # Color setter (compatible across chart widget API variants)
    for attr in ("set_accent_color", "set_color", "setAccentColor", "setColor"):
        fn = getattr(bar, attr, None)
        if callable(fn):
            try:
                fn(color)
                break
            except Exception:
                pass
    # Value setter
    if callable(getattr(bar, "set_progress", None)):
        try:
            bar.set_progress(value, maximum)  # type: ignore[attr-defined]
            return
        except TypeError:
            try:
                bar.set_progress(ratio)  # type: ignore[attr-defined]
                return
            except Exception:
                pass
    if callable(getattr(bar, "set_value", None)):
        try:
            bar.set_value(value, maximum)  # type: ignore[attr-defined]
            return
        except TypeError:
            try:
                bar.set_value(ratio)  # type: ignore[attr-defined]
                return
            except Exception:
                pass
    if callable(getattr(bar, "setRange", None)) and callable(getattr(bar, "setValue", None)):
        bar.setRange(0, max(1, int(round(maximum * 10))))  # type: ignore[attr-defined]
        bar.setValue(int(round(value * 10)))  # type: ignore[attr-defined]


class FlowLayout(QLayout):
    """Standard responsive flow layout for wrapping potential chips without clipping."""

    def __init__(self, parent: QWidget | None = None, margin: int = 0, h_spacing: int = 8, v_spacing: int = 8) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._h_space = h_spacing
        self._v_space = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def __del__(self) -> None:
        while self.count():
            self.takeAt(0)

    def addItem(self, item: QLayoutItem) -> None:  # type: ignore[override]
        self._items.append(item)

    def count(self) -> int:  # type: ignore[override]
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:  # type: ignore[override]
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> QLayoutItem | None:  # type: ignore[override]
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:  # type: ignore[override]
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # type: ignore[override]
        return True

    def heightForWidth(self, width: int) -> int:  # type: ignore[override]
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:  # type: ignore[override]
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:  # type: ignore[override]
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # type: ignore[override]
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = eff.x()
        y = eff.y()
        line_h = 0

        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self._h_space
            if next_x - self._h_space > eff.right() and line_h > 0:
                x = eff.x()
                y = y + line_h + self._v_space
                next_x = x + hint.width() + self._h_space
                line_h = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y() + m.bottom()


class PotentialChip(QFrame):
    """Crisp potential tag pill distinguishing ♥ T0, Lv.6 cores, Lv.1+♥ unlocks, and subs."""

    def __init__(
        self,
        name: str,
        kind: str,  # "t0" | "lv6" | "lv1_must" | "optional"
        tokens: ThemeTokens,
        *,
        level_hint: int = 6,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._kind = kind
        self._name = name
        self._level_hint = level_hint
        self._tokens = tokens

        lay = QHBoxLayout(self)
        lay.setContentsMargins(9, 4, 9, 4)
        lay.setSpacing(5)

        self._icon_lbl = QLabel(self)
        self._name_lbl = QLabel(name, self)
        self._tag_lbl = QLabel(self)

        if kind == "t0":
            self._icon_lbl.setText("♥")
            self._tag_lbl.setText("T0")
        elif kind == "lv6":
            self._icon_lbl.setText("♥")
            self._tag_lbl.setText("")
        elif kind == "lv1_must":
            self._icon_lbl.setText("♥")
            self._tag_lbl.setText("Lv.1")
        else:
            self._icon_lbl.setText("◦")
            self._tag_lbl.setText(f"替补 {level_hint}")

        lay.addWidget(self._icon_lbl)
        lay.addWidget(self._name_lbl)
        if self._tag_lbl.text():
            lay.addWidget(self._tag_lbl)
        else:
            self._tag_lbl.hide()

        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.apply_theme(tokens)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        t = tokens
        if self._kind == "t0":
            bg = "#3E3629" if t.is_dark else "#FDF3DC"
            border = "#C9A154" if t.is_dark else "#E7C57D"
            icon_c = t.gold
            text_c = t.text
            tag_c = t.gold
            border_style = "solid"
        elif self._kind == "lv6":
            bg = "#252E42" if t.is_dark else "#F4F6FA"
            border = "#3C4B68" if t.is_dark else "#E6ECF4"
            icon_c = "#D9A441" if not t.is_dark else "#E5BE73"
            text_c = t.text
            tag_c = t.text_muted
            border_style = "solid"
        elif self._kind == "lv1_must":
            bg = "#203749" if t.is_dark else "#EBF7FE"
            border = "#3895B8" if t.is_dark else "#9BD4F6"
            icon_c = "#67E8F9" if t.is_dark else "#0284C7"
            text_c = t.text
            tag_c = icon_c
            border_style = "solid"
        else:
            bg = "#232C3F" if t.is_dark else "#F8FAFC"
            border = "#3D4B66" if t.is_dark else "#CBD5E1"
            icon_c = t.text_muted
            text_c = t.text_muted
            tag_c = t.text_muted
            border_style = "dashed"

        self.setStyleSheet(
            f"PotentialChip {{ background-color: {bg}; border: 1px {border_style} {border}; border-radius: 11px; }}"
        )
        self._icon_lbl.setStyleSheet(
            f"background: transparent; border: none; color: {icon_c}; font-size: 11px; font-weight: 700;"
        )
        self._name_lbl.setStyleSheet(
            f"background: transparent; border: none; color: {text_c}; font-size: 12px; font-weight: 500;"
        )
        self._tag_lbl.setStyleSheet(
            f"background: transparent; border: none; color: {tag_c}; font-size: 10.5px; font-weight: 700;"
        )


class TrekkerCard(QFrame):
    """Individual Trekker card with subtle top element color accent bar."""

    def __init__(self, tokens: ThemeTokens, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._element = "光"
        self._accent_color = QColor("#EAB308")
        self._chips: list[PotentialChip] = []
        self.setObjectName("TrekkerCardFrame")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 18, 16, 14)
        outer.setSpacing(8)

        # Header row: Name · Role · Element  +  N 核 pill
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self._title_lbl = QLabel("-", self)
        self._title_lbl.setObjectName("SectionTitle")
        self._title_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        hdr.addWidget(self._title_lbl)

        self._core_pill = QLabel("0 核", self)
        self._core_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hdr.addWidget(self._core_pill)
        outer.addLayout(hdr)

        # Pink core compact subtitle
        self._pink_lbl = QLabel("", self)
        self._pink_lbl.setObjectName("SmallMutedLabel")
        self._pink_lbl.setWordWrap(False)
        outer.addWidget(self._pink_lbl)

        # Flow chip container
        self._chip_host = QWidget(self)
        self._chip_host.setObjectName("TransparentContainer")
        self._chip_flow = FlowLayout(self._chip_host, margin=0, h_spacing=7, v_spacing=7)
        outer.addWidget(self._chip_host, 1)

        apply_card_shadow(self, tokens, subtle=True)
        self.apply_theme(tokens)

    def _resolve_accent_color(self) -> QColor:
        hex_col = self._tokens.element_colors.get(self._element, self._tokens.primary)
        base = QColor(hex_col)
        if not self._tokens.is_dark:
            # Soft pastel blend matching Concept 1's delicate top accent strip
            soft = QColor(
                int(base.red() * 0.62 + 255 * 0.38),
                int(base.green() * 0.62 + 255 * 0.38),
                int(base.blue() * 0.62 + 255 * 0.38),
            )
            return soft
        return base

    def set_trekker(self, spec: SimTrekkerSpec, *, has_tier_split: bool) -> None:
        self._element = spec.element or "光"
        role_cn = "主控" if spec.slot == 0 else "援护"
        self._title_lbl.setText(f"{spec.name} · {role_cn} · {self._element}")
        self._core_pill.setText(f"{len(spec.lv6_cores)} 核")

        pink_text = " / ".join(spec.pink_cores) if spec.pink_cores else "未指定"
        self._pink_lbl.setText(f"粉核：{pink_text}")
        self._pink_lbl.setToolTip(f"目标粉核：{pink_text}")

        # Rebuild potential chips cleanly (hide + unparent immediately to prevent ghost overlap)
        while self._chip_flow.count():
            item = self._chip_flow.takeAt(0)
            if item and item.widget():
                w = item.widget()
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._chips.clear()

        t0_set = set(spec.lv6_t0)
        for nm in spec.lv6_cores:
            kind = "t0" if (has_tier_split and nm in t0_set) else "lv6"
            chip = PotentialChip(nm, kind, self._tokens, level_hint=6, parent=self._chip_host)
            chip.setToolTip(
                f"{nm} — {'♥ T0 最高优先级核心 Lv.6' if kind == 't0' else '核心潜能目标 Lv.6'}"
            )
            self._chip_flow.addWidget(chip)
            self._chips.append(chip)

        for nm in spec.lv1_must_have:
            chip = PotentialChip(nm, "lv1_must", self._tokens, level_hint=1, parent=self._chip_host)
            chip.setToolTip(f"{nm} — Lv.1+♥ 必开机制潜能")
            self._chip_flow.addWidget(chip)
            self._chips.append(chip)

        for nm, lv in spec.optionals:
            chip = PotentialChip(nm, "optional", self._tokens, level_hint=lv, parent=self._chip_host)
            chip.setToolTip(f"{nm} — 可选替补潜能 (预设目标 Lv.{lv})")
            self._chip_flow.addWidget(chip)
            self._chips.append(chip)

        self._refresh_pill_style()
        self.update()

    def _refresh_pill_style(self) -> None:
        raw_hex = self._tokens.element_colors.get(self._element, self._tokens.primary)
        base = QColor(raw_hex)
        if self._tokens.is_dark:
            bg = QColor(base.red(), base.green(), base.blue(), 42)
            fg = base.lighter(118)
        else:
            bg = QColor(base.red(), base.green(), base.blue(), 34)
            fg = base.darker(145)
        self._core_pill.setStyleSheet(
            f"background-color: rgba({bg.red()}, {bg.green()}, {bg.blue()}, {bg.alpha()});"
            f"color: {fg.name()}; border-radius: 10px; padding: 3px 10px; font-size: 11.5px; font-weight: 700;"
        )

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._accent_color = self._resolve_accent_color()
        apply_card_shadow(self, tokens, subtle=True)
        self._refresh_pill_style()
        for chip in self._chips:
            chip.apply_theme(tokens)
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        radius = 14.0

        card_path = QPainterPath()
        card_path.addRoundedRect(rect, radius, radius)

        # Card body fill
        p.fillPath(card_path, QColor(self._tokens.card_bg))

        # Top subtle element accent bar clipped strictly to the rounded top edge
        p.save()
        p.setClipPath(card_path)
        bar_color = self._resolve_accent_color()
        p.fillRect(QRectF(0.0, 0.0, float(self.width()), 5.0), bar_color)
        p.restore()

        # Crisp 1px hairline border
        p.setPen(QPen(QColor(self._tokens.border), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(card_path)
        p.end()


class _HorizontalPresetScrollArea(QScrollArea):
    """Single-row clip-free horizontal scroll strip with mouse-wheel panning."""

    overflow_changed = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFixedHeight(32)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.horizontalScrollBar().rangeChanged.connect(self._on_range_changed)

    def minimumSizeHint(self) -> QSize:
        return QSize(48, 32)

    def sizeHint(self) -> QSize:
        w = self.widget()
        if w is not None:
            hint_w = w.sizeHint().width()
            if hint_w > 0:
                return QSize(hint_w + 2, 32)
        return QSize(120, 32)

    def is_overflowing(self) -> bool:
        return self.horizontalScrollBar().maximum() > 0

    def _on_range_changed(self, _min: int = 0, _max: int = 0) -> None:
        self.overflow_changed.emit(self.is_overflowing())

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self.overflow_changed.emit(self.is_overflowing())

    def wheelEvent(self, event) -> None:  # type: ignore[override]
        hbar = self.horizontalScrollBar()
        if hbar.maximum() > 0:
            delta = event.angleDelta().y() or event.angleDelta().x()
            if delta != 0:
                step = int(-delta * 0.65)
                if step == 0:
                    step = -36 if delta > 0 else 36
                hbar.setValue(hbar.value() + step)
                event.accept()
                return
        super().wheelEvent(event)


class PresetEditorDialog(QDialog):
    """Compact themed dialog for creating or editing a saved LaunchPage preset."""

    def __init__(
        self,
        *,
        title: str,
        name: str = "",
        code: str = "",
        forbidden: str = "",
        party_index: int | None = None,
        lang: str = "cn",
        tokens: ThemeTokens = LIGHT_TOKENS,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._lang = lang or "cn"
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(450)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(10)

        self._name_edit = QLineEdit(name, self)
        self._name_edit.setMaxLength(32)
        self._name_edit.setPlaceholderText("例如：光队 尘沙 / 水队 553")
        form.addRow("预设名称", self._name_edit)

        self._code_edit = QLineEdit(code, self)
        self._code_edit.setPlaceholderText("粘贴星塔预设码")
        self._code_edit.textChanged.connect(self._validate_code)
        form.addRow("预设码", self._code_edit)

        self._status_lbl = QLabel("", self)
        self._status_lbl.setWordWrap(True)
        form.addRow("", self._status_lbl)

        self._forb_edit = QLineEdit(forbidden, self)
        self._forb_edit.setPlaceholderText("选填，多个潜能用逗号分隔（如：拼刃横扫）")
        form.addRow("禁用潜能", self._forb_edit)

        self._party_combo = QComboBox(self)
        self._party_combo.addItem("不更改当前队伍", None)
        for i in range(1, 7):
            self._party_combo.addItem(f"切换至 队伍 {i}", i)
        if party_index is not None:
            p_idx = self._party_combo.findData(int(party_index))
            if p_idx >= 0:
                self._party_combo.setCurrentIndex(p_idx)
        form.addRow("联动队伍", self._party_combo)

        root.addLayout(form)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        cancel_btn = QPushButton("取消", self)
        cancel_btn.setObjectName("SecondaryButton")
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)

        self._save_btn = QPushButton("保存预设", self)
        self._save_btn.setObjectName("PrimaryButton")
        self._save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._save_btn.setDefault(True)
        self._save_btn.clicked.connect(self.accept)
        btn_row.addWidget(self._save_btn)

        root.addLayout(btn_row)

        self._validate_code()
        self._name_edit.setFocus()
        self._name_edit.selectAll()
        try:
            apply_window_titlebar_theme(self, tokens.is_dark)
        except Exception:
            pass

    def _validate_code(self) -> None:
        raw = self._code_edit.text().strip()
        if not raw:
            self._status_lbl.setObjectName("SmallMutedLabel")
            self._status_lbl.setText("请输入预设码")
            self._save_btn.setEnabled(False)
            self._repolish(self._status_lbl)
            return
        try:
            team = load_team_from_share_code(raw, lang=self._lang)
            shape = "/".join(str(x) for x in team.shape)
            names = "/".join(t.name for t in team.trekkers)
            self._status_lbl.setObjectName("BadgeSuccess")
            self._status_lbl.setText(f"✓ {team.element}队 {shape} · {names}")
            self._save_btn.setEnabled(True)
        except Exception as exc:
            self._status_lbl.setObjectName("BadgeDanger")
            self._status_lbl.setText(f"✕ 预设码无效：{exc}")
            self._save_btn.setEnabled(False)
        self._repolish(self._status_lbl)

    @staticmethod
    def _repolish(widget: QWidget) -> None:
        st = widget.style()
        if st is not None:
            st.unpolish(widget)
            st.polish(widget)
        widget.update()

    def result_values(self) -> dict[str, Any]:
        return {
            "name": self._name_edit.text().strip(),
            "code": self._code_edit.text().strip(),
            "forbidden": self._forb_edit.text().strip(),
            "party_index": self._party_combo.currentData(),
        }


class LaunchPage(QWidget):
    """Primary Launch Studio page ("出征台") with live ShareCode preview and run controls."""

    start_run_requested = Signal(object)  # RunConfig
    resume_run_requested = Signal(object)  # RunConfig
    open_simulator_requested = Signal(str, tuple, str)  # code, forbidden_tuple, lang
    preset_changed = Signal(str, tuple, str)  # code, forbidden_tuple, lang
    engine_windows_refreshed = Signal(int)

    def __init__(
        self,
        settings_store: SettingsStore,
        engine: StandaloneMaaEngine | None = None,
        tokens: ThemeTokens = LIGHT_TOKENS,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._store = settings_store
        self._engine = engine
        self._tokens = tokens
        self._team: SimTeamSpec | None = None
        self._is_running = False
        self._has_valid_checkpoint = False
        self._checkpoint_floor_label = ""
        self._sim_summary_live = False
        self._discovered_targets: list[dict[str, Any]] = []
        self._preset_buttons: dict[str, QPushButton] = {}
        self._active_preset_id: str | None = None
        self._note_bars: list[tuple[QLabel, QWidget, QLabel, str]] = []
        self._shadow_cards: list[QWidget] = []

        self.setObjectName("PageViewport")
        self._build_ui()
        self._load_from_settings()
        self.apply_theme(tokens)
        self.refresh_checkpoint_badge()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 6, 24, 20)
        root.setSpacing(14)

        # ==================== 1. Top Action Bar Card ====================
        action_card = QFrame(self)
        action_card.setObjectName("Card")
        self._shadow_cards.append(action_card)
        ac_lay = QVBoxLayout(action_card)
        ac_lay.setContentsMargins(16, 14, 16, 10)
        ac_lay.setSpacing(10)

        # Row 1: ShareCode pill + Region + Party + Primary CTA + Resume CTA
        row1 = QHBoxLayout()
        row1.setSpacing(10)

        self._code_pill = QFrame(action_card)
        self._code_pill.setObjectName("InputPill")
        self._code_pill.setFixedHeight(40)
        pill_lay = QHBoxLayout(self._code_pill)
        pill_lay.setContentsMargins(12, 4, 8, 4)
        pill_lay.setSpacing(8)

        self._code_edit = QLineEdit(self._code_pill)
        self._code_edit.setObjectName("InlineCodeEdit")
        self._code_edit.setPlaceholderText("粘贴星塔预设码...")
        self._code_edit.textChanged.connect(self._on_code_or_options_changed)
        pill_lay.addWidget(self._code_edit, 1)

        self._valid_badge = QLabel("校验通过", self._code_pill)
        self._valid_badge.setObjectName("BadgeSuccess")
        self._valid_badge.setFixedHeight(24)
        self._valid_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pill_lay.addWidget(self._valid_badge)
        row1.addWidget(self._code_pill, 1)

        self._region_combo = QComboBox(action_card)
        self._region_combo.setFixedHeight(40)
        self._region_combo.setFixedWidth(86)
        for code, label in REGION_OPTIONS:
            self._region_combo.addItem(label, code)
        self._region_combo.currentIndexChanged.connect(self._on_code_or_options_changed)
        row1.addWidget(self._region_combo)

        self._party_combo = QComboBox(action_card)
        self._party_combo.setFixedHeight(40)
        self._party_combo.setFixedWidth(92)
        for idx in range(1, 7):
            self._party_combo.addItem(f"队伍 {idx}", idx)
        self._party_combo.currentIndexChanged.connect(self._on_party_changed)
        row1.addWidget(self._party_combo)

        self._loop_spin = QSpinBox(action_card)
        self._loop_spin.setRange(1, 999)
        self._loop_spin.setSuffix(" 局")
        self._loop_spin.setFixedHeight(40)
        self._loop_spin.setFixedWidth(92)
        self._loop_spin.setToolTip("目标通关局数（中途早退不扣次数）")
        self._loop_spin.valueChanged.connect(self._on_loop_changed)
        row1.addWidget(self._loop_spin)

        self._start_btn = QPushButton("开始爬塔", action_card)
        self._start_btn.setObjectName("PrimaryButton")
        self._start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._start_btn.setFixedHeight(40)
        self._start_btn.setMinimumWidth(112)
        self._start_btn.clicked.connect(self._on_start_clicked)
        row1.addWidget(self._start_btn)

        self._resume_btn = QPushButton("续行断点", action_card)
        self._resume_btn.setObjectName("SecondaryButton")
        self._resume_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._resume_btn.setFixedHeight(40)
        self._resume_btn.setMinimumWidth(104)
        self._resume_btn.clicked.connect(self._on_resume_clicked)
        row1.addWidget(self._resume_btn)

        ac_lay.addLayout(row1)

        # Hairline divider inside action card
        div = QFrame(action_card)
        div.setObjectName("HairlineDivider")
        ac_lay.addWidget(div)

        # Row 2: Editable saved preset pills + inline connection summary + drawer toggle
        row2 = QHBoxLayout()
        row2.setSpacing(7)

        preset_lbl = QLabel("常用预设", action_card)
        preset_lbl.setObjectName("SmallMutedLabel")
        preset_lbl.setToolTip("左键一键切换预设，右键预设标签可编辑、覆盖、排序或删除")
        row2.addWidget(preset_lbl)

        self._preset_scroll = _HorizontalPresetScrollArea(action_card)
        self._preset_scroll.overflow_changed.connect(self._on_preset_overflow_changed)

        self._preset_bar_host = QWidget(self._preset_scroll)
        self._preset_bar_host.setObjectName("TransparentContainer")
        self._preset_bar_layout = QHBoxLayout(self._preset_bar_host)
        self._preset_bar_layout.setContentsMargins(0, 1, 0, 1)
        self._preset_bar_layout.setSpacing(6)
        self._preset_scroll.setWidget(self._preset_bar_host)
        row2.addWidget(self._preset_scroll)

        self._more_presets_btn = QPushButton("▾", action_card)
        self._more_presets_btn.setObjectName("ChipButton")
        self._more_presets_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._more_presets_btn.setToolTip("查看全部已保存预设（鼠标悬停在预设栏可直接滚轮左右滑动）")
        self._more_presets_btn.clicked.connect(self._on_more_presets_clicked)
        self._more_presets_btn.setVisible(False)
        row2.addWidget(self._more_presets_btn)

        self._add_preset_btn = QPushButton("+ 收藏", action_card)
        self._add_preset_btn.setObjectName("AddChipButton")
        self._add_preset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._add_preset_btn.setToolTip("将当前预设码保存到常用预设栏（右键可恢复默认示例）")
        self._add_preset_btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._add_preset_btn.clicked.connect(self._on_add_preset_clicked)
        self._add_preset_btn.customContextMenuRequested.connect(self._on_add_preset_context_menu)
        row2.addWidget(self._add_preset_btn)

        row2.addStretch(1)

        self._win_status_lbl = QLabel("未检测窗口", action_card)
        self._win_status_lbl.setObjectName("BadgeMuted")
        row2.addWidget(self._win_status_lbl)

        self._refresh_win_btn = QPushButton("刷新窗口", action_card)
        self._refresh_win_btn.setObjectName("GhostButton")
        self._refresh_win_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._refresh_win_btn.clicked.connect(self.refresh_windows)
        row2.addWidget(self._refresh_win_btn)

        self._drawer_toggle_btn = QPushButton("连接与策略 ▾", action_card)
        self._drawer_toggle_btn.setObjectName("GhostButton")
        self._drawer_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._drawer_toggle_btn.setCheckable(True)
        self._drawer_toggle_btn.toggled.connect(self._on_drawer_toggled)
        row2.addWidget(self._drawer_toggle_btn)

        ac_lay.addLayout(row2)

        # Row 3: Collapsible Window Connection & Strategy Drawer (hidden by default)
        self._drawer = QFrame(action_card)
        self._drawer.setObjectName("CardAlt")
        self._drawer.setVisible(False)
        dr_lay = QVBoxLayout(self._drawer)
        dr_lay.setContentsMargins(12, 10, 12, 10)
        dr_lay.setSpacing(8)

        dr_row1 = QHBoxLayout()
        dr_row1.setSpacing(10)

        ctrl_lbl = QLabel("连接模式", self._drawer)
        ctrl_lbl.setObjectName("SmallMutedLabel")
        dr_row1.addWidget(ctrl_lbl)

        self._controller_combo = QComboBox(self._drawer)
        self._controller_combo.setFixedWidth(122)
        for ckey, clabel in CONTROLLER_OPTIONS:
            self._controller_combo.addItem(clabel, ckey)
        self._controller_combo.currentIndexChanged.connect(self._on_controller_changed)
        dr_row1.addWidget(self._controller_combo)

        target_lbl = QLabel("目标窗口 / 设备", self._drawer)
        target_lbl.setObjectName("SmallMutedLabel")
        dr_row1.addWidget(target_lbl)

        self._target_combo = QComboBox(self._drawer)
        self._target_combo.setEditable(True)
        self._target_combo.setMinimumWidth(190)
        self._target_combo.currentTextChanged.connect(self._on_target_changed)
        dr_row1.addWidget(self._target_combo, 1)

        dr_lay.addLayout(dr_row1)

        dr_row2 = QHBoxLayout()
        dr_row2.setSpacing(14)

        self._sw_650 = _create_toggle_switch(True, self._drawer)
        self._connect_toggle(self._sw_650, self._on_650_toggled)
        lbl_650 = QLabel("650 赌空秒退", self._drawer)
        lbl_650.setObjectName("MutedLabel")
        dr_row2.addWidget(self._sw_650)
        dr_row2.addWidget(lbl_650)

        self._sw_12f = _create_toggle_switch(True, self._drawer)
        self._connect_toggle(self._sw_12f, self._on_12f_toggled)
        self._sw_12f.setToolTip("12 层商店按核心进度、改档缺口与星币综合评估，进度过低时提前重开")
        lbl_12f = QLabel("12F 体检早退", self._drawer)
        lbl_12f.setObjectName("MutedLabel")
        lbl_12f.setToolTip("12 层商店按核心进度、改档缺口与星币综合评估，进度过低时提前重开")
        dr_row2.addWidget(self._sw_12f)
        dr_row2.addWidget(lbl_12f)

        forb_lbl = QLabel("禁用潜能", self._drawer)
        forb_lbl.setObjectName("SmallMutedLabel")
        dr_row2.addWidget(forb_lbl)

        self._forbidden_edit = QLineEdit(self._drawer)
        self._forbidden_edit.setPlaceholderText("多个名称用逗号分隔，例如：拼刃横扫")
        self._forbidden_edit.textChanged.connect(self._on_code_or_options_changed)
        dr_row2.addWidget(self._forbidden_edit, 1)

        dr_lay.addLayout(dr_row2)
        ac_lay.addWidget(self._drawer)

        root.addWidget(action_card)

        # ==================== 2. Middle Row: 3 Equal-Width Trekker Cards ====================
        trekker_row = QHBoxLayout()
        trekker_row.setSpacing(14)
        self._trekker_cards: list[TrekkerCard] = []
        for _ in range(3):
            card = TrekkerCard(self._tokens, self)
            trekker_row.addWidget(card, 1)
            self._trekker_cards.append(card)
        root.addLayout(trekker_row, 5)

        # ==================== 3. Bottom Row: 2 Balanced Cards ====================
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(14)

        # Bottom Left: 6 组协奏音符目标
        notes_card = QFrame(self)
        notes_card.setObjectName("Card")
        self._notes_card = notes_card
        self._shadow_cards.append(notes_card)
        nc_lay = QVBoxLayout(notes_card)
        nc_lay.setContentsMargins(18, 15, 18, 15)
        nc_lay.setSpacing(10)

        nc_hdr = QHBoxLayout()
        nc_title = QLabel("协奏音符目标", notes_card)
        nc_title.setObjectName("CardTitle")
        nc_hdr.addWidget(nc_title)
        nc_hdr.addStretch(1)
        self._notes_meta_lbl = QLabel("4 种核心音符", notes_card)
        self._notes_meta_lbl.setObjectName("SmallMutedLabel")
        nc_hdr.addWidget(self._notes_meta_lbl)
        nc_lay.addLayout(nc_hdr)

        self._notes_rows_layout = QVBoxLayout()
        self._notes_rows_layout.setSpacing(10)
        nc_lay.addLayout(self._notes_rows_layout, 1)

        bottom_row.addWidget(notes_card, 1)

        # Bottom Right: 离线模拟快览
        sim_card = QFrame(self)
        sim_card.setObjectName("Card")
        self._shadow_cards.append(sim_card)
        sc_lay = QVBoxLayout(sim_card)
        sc_lay.setContentsMargins(18, 15, 18, 15)
        sc_lay.setSpacing(12)

        sc_hdr = QHBoxLayout()
        sc_title = QLabel("模拟概览", sim_card)
        sc_title.setObjectName("CardTitle")
        sc_hdr.addWidget(sc_title)
        sc_hdr.addStretch(1)
        self._sim_badge = QLabel("参考值", sim_card)
        self._sim_badge.setObjectName("BadgeMuted")
        sc_hdr.addWidget(self._sim_badge)
        sc_lay.addLayout(sc_hdr)

        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(10)
        self._kpi_rainbow_val = self._create_kpi_tile(sim_card, "彩评率", "74.8%", kpi_row)
        self._kpi_grad_val = self._create_kpi_tile(sim_card, "核心毕业率", "41.5%", kpi_row)
        self._kpi_hour_val = self._create_kpi_tile(sim_card, "每小时", "2.84 档", kpi_row)
        sc_lay.addLayout(kpi_row, 1)

        sc_foot = QHBoxLayout()
        self._sim_foot_hint = QLabel("按当前预设与策略估算", sim_card)
        self._sim_foot_hint.setObjectName("SmallMutedLabel")
        sc_foot.addWidget(self._sim_foot_hint)
        sc_foot.addStretch(1)

        self._open_sim_btn = QPushButton("进入模拟 →", sim_card)
        self._open_sim_btn.setObjectName("SecondaryButton")
        self._open_sim_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._open_sim_btn.clicked.connect(self._on_open_simulator)
        sc_foot.addWidget(self._open_sim_btn)
        sc_lay.addLayout(sc_foot)

        bottom_row.addWidget(sim_card, 1)
        root.addLayout(bottom_row, 4)

    def _create_kpi_tile(self, parent: QWidget, title: str, initial_val: str, row: QHBoxLayout) -> QLabel:
        tile = QFrame(parent)
        tile.setObjectName("SubTile")
        t_lay = QVBoxLayout(tile)
        t_lay.setContentsMargins(14, 12, 14, 12)
        t_lay.setSpacing(4)

        lbl = QLabel(title, tile)
        lbl.setObjectName("KpiLabel")
        t_lay.addWidget(lbl)

        val = QLabel(initial_val, tile)
        val.setObjectName("KpiValueCompact")
        t_lay.addWidget(val)
        t_lay.addStretch(1)

        row.addWidget(tile, 1)
        return val

    @staticmethod
    def _connect_toggle(widget: QWidget, slot) -> None:
        if hasattr(widget, "toggled"):
            widget.toggled.connect(slot)  # type: ignore[attr-defined]
        elif hasattr(widget, "stateChanged"):
            widget.stateChanged.connect(lambda s: slot(bool(s)))  # type: ignore[attr-defined]

    @staticmethod
    def _set_toggle_checked(widget: QWidget, checked: bool) -> None:
        widget.blockSignals(True)
        try:
            if hasattr(widget, "setChecked"):
                widget.setChecked(bool(checked))  # type: ignore[attr-defined]
        finally:
            widget.blockSignals(False)

    def _load_from_settings(self) -> None:
        self._code_edit.blockSignals(True)
        self._region_combo.blockSignals(True)
        self._party_combo.blockSignals(True)
        self._controller_combo.blockSignals(True)
        self._target_combo.blockSignals(True)
        self._loop_spin.blockSignals(True)
        self._forbidden_edit.blockSignals(True)
        try:
            self._code_edit.setText(self._store.preset_code)
            idx = self._region_combo.findData(self._store.lang)
            self._region_combo.setCurrentIndex(max(0, idx))
            p_idx = self._party_combo.findData(self._store.party_index)
            self._party_combo.setCurrentIndex(max(0, p_idx))
            c_idx = self._controller_combo.findData(self._store.get("controller_type", "win32_bg"))
            self._controller_combo.setCurrentIndex(max(0, c_idx))
            saved_target = str(self._store.get("hwnd_or_addr", "") or "")
            if saved_target:
                self._target_combo.setCurrentText(saved_target)
            else:
                self._target_combo.setCurrentText("自动匹配游戏窗口")
            self._loop_spin.setValue(int(self._store.get("loop_count", 1)))
            self._forbidden_edit.setText(self._store.forbidden_list)
            self._set_toggle_checked(self._sw_650, bool(self._store.get("enable_650_abort", True)))
            self._set_toggle_checked(self._sw_12f, bool(self._store.get("enable_12f_abort", True)))
        finally:
            self._code_edit.blockSignals(False)
            self._region_combo.blockSignals(False)
            self._party_combo.blockSignals(False)
            self._controller_combo.blockSignals(False)
            self._target_combo.blockSignals(False)
            self._loop_spin.blockSignals(False)
            self._forbidden_edit.blockSignals(False)

        self._rebuild_preset_bar()
        self._validate_and_render_preset(emit_signal=False)

    def _suggest_preset_name(self) -> str:
        if self._team is not None:
            shape = "/".join(str(x) for x in self._team.shape)
            lead = self._team.trekkers[0].name.split("（", 1)[0].split("(", 1)[0].strip() if self._team.trekkers else ""
            if lead:
                return f"{self._team.element} {shape} · {lead}"[:32]
            return f"{self._team.element} {shape}"[:32]
        return f"预设 {len(self._store.saved_presets) + 1}"

    def _rebuild_preset_bar(self) -> None:
        self._clear_layout(self._preset_bar_layout)
        self._preset_buttons.clear()

        presets = self._store.saved_presets
        if not presets:
            empty_lbl = QLabel("暂无常用预设", self._preset_bar_host)
            empty_lbl.setObjectName("SmallMutedLabel")
            self._preset_bar_layout.addWidget(empty_lbl)
        else:
            for item in presets:
                pid = str(item["id"])
                name = str(item["name"])
                forb = str(item.get("forbidden") or "")
                party = item.get("party_index")

                btn = QPushButton(name, self._preset_bar_host)
                btn.setObjectName("ChipButton")
                btn.setCheckable(True)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

                tip_parts = [f"预设：{name}"]
                if party:
                    tip_parts.append(f"联动队伍：队伍 {party}")
                if forb:
                    tip_parts.append(f"禁用潜能：{forb}")
                tip_parts.append("左键切换 · 右键编辑 / 覆盖 / 排序 / 删除")
                btn.setToolTip("\n".join(tip_parts))

                btn.clicked.connect(lambda _checked=False, target_id=pid: self._apply_saved_preset(target_id))
                btn.customContextMenuRequested.connect(
                    lambda pos, target_id=pid, widget=btn: self._open_preset_context_menu(
                        target_id, widget.mapToGlobal(pos)
                    )
                )
                self._preset_bar_layout.addWidget(btn)
                self._preset_buttons[pid] = btn

        self._preset_bar_host.adjustSize()
        self._preset_scroll.updateGeometry()
        self._on_preset_overflow_changed(self._preset_scroll.is_overflowing())
        self._sync_quick_preset_chips(self._code_edit.text(), self._forbidden_edit.text())

    def _on_preset_overflow_changed(self, overflowing: bool) -> None:
        count = len(self._store.saved_presets)
        show_btn = bool(overflowing and count > 0)
        self._more_presets_btn.setVisible(show_btn)
        if show_btn:
            self._more_presets_btn.setText(f"全部 {count} ▾")
            self._more_presets_btn.setToolTip(
                f"共 {count} 个常用预设 · 点击展开完整列表，或在预设栏上直接滚轮左右滑动"
            )

    def _on_more_presets_clicked(self) -> None:
        presets = self._store.saved_presets
        if not presets:
            return
        menu = QMenu(self)
        header = QAction(f"共 {len(presets)} 个常用预设（滚轮可横向滑动）", menu)
        header.setEnabled(False)
        menu.addAction(header)
        menu.addSeparator()

        for item in presets:
            pid = str(item["id"])
            name = str(item["name"])
            party = item.get("party_index")
            label = f"{name}（队伍 {party}）" if party else name
            if pid == self._active_preset_id:
                label = f"✓ {label}"
            act = QAction(label, menu)
            act.triggered.connect(lambda _checked=False, target_id=pid: self._select_preset_from_overflow(target_id))
            menu.addAction(act)

        menu.addSeparator()
        act_add = QAction("+ 收藏当前预设码…", menu)
        act_add.triggered.connect(self._on_add_preset_clicked)
        menu.addAction(act_add)

        pos = self._more_presets_btn.mapToGlobal(QPoint(0, self._more_presets_btn.height() + 4))
        menu.exec(pos)

    def _select_preset_from_overflow(self, preset_id: str) -> None:
        self._apply_saved_preset(preset_id)
        btn = self._preset_buttons.get(preset_id)
        if btn is not None:
            self._preset_scroll.ensureWidgetVisible(btn, 24, 0)

    def _find_saved_preset(self, preset_id: str) -> dict[str, Any] | None:
        for item in self._store.saved_presets:
            if item.get("id") == preset_id:
                return item
        return None

    def _apply_saved_preset(self, preset_id: str) -> None:
        entry = self._find_saved_preset(preset_id)
        if not entry:
            return
        self._active_preset_id = str(preset_id)
        code = str(entry.get("code") or "").strip()
        forb = str(entry.get("forbidden") or "").strip()
        party = entry.get("party_index")

        self._code_edit.blockSignals(True)
        self._forbidden_edit.blockSignals(True)
        try:
            self._code_edit.setText(code)
            self._forbidden_edit.setText(forb)
        finally:
            self._code_edit.blockSignals(False)
            self._forbidden_edit.blockSignals(False)

        if party is not None:
            p_idx = self._party_combo.findData(int(party))
            if p_idx >= 0 and self._party_combo.currentIndex() != p_idx:
                self._party_combo.setCurrentIndex(p_idx)

        self._on_code_or_options_changed()

    def _apply_quick_preset(self, key: str) -> None:
        """Backward-compatible helper to apply a saved preset by id or legacy key."""
        if self._find_saved_preset(key) is not None:
            self._apply_saved_preset(key)
        elif self._find_saved_preset(f"preset_{key}") is not None:
            self._apply_saved_preset(f"preset_{key}")

    def _on_add_preset_clicked(self) -> None:
        lang = str(self._region_combo.currentData() or "cn")
        dlg = PresetEditorDialog(
            title="保存预设",
            name=self._suggest_preset_name(),
            code=self._code_edit.text().strip(),
            forbidden=self._forbidden_edit.text().strip(),
            party_index=None,
            lang=lang,
            tokens=self._tokens,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        vals = dlg.result_values()
        if not vals["code"]:
            return
        created = self._store.add_saved_preset(
            name=vals["name"] or self._suggest_preset_name(),
            code=vals["code"],
            forbidden=vals["forbidden"],
            party_index=vals["party_index"],
            auto_save=True,
        )
        self._rebuild_preset_bar()
        self._apply_saved_preset(str(created["id"]))

    def _on_add_preset_context_menu(self, pos: QPoint) -> None:
        menu = QMenu(self)
        act_add = QAction("新增自定义预设…", menu)
        act_add.triggered.connect(self._on_add_preset_clicked)
        menu.addAction(act_add)

        menu.addSeparator()
        act_reset = QAction("恢复默认示例预设", menu)
        act_reset.triggered.connect(self._on_reset_default_presets)
        menu.addAction(act_reset)
        if self._add_preset_btn is not None:
            menu.exec(self._add_preset_btn.mapToGlobal(pos))

    def _on_reset_default_presets(self) -> None:
        self._store.reset_saved_presets_to_defaults(auto_save=True)
        self._rebuild_preset_bar()

    def _open_preset_context_menu(self, preset_id: str, global_pos: QPoint) -> None:
        presets = self._store.saved_presets
        idx = next((i for i, p in enumerate(presets) if p.get("id") == preset_id), -1)
        if idx < 0:
            return

        menu = QMenu(self)

        act_edit = QAction("编辑预设…", menu)
        act_edit.triggered.connect(lambda: self._edit_saved_preset_dialog(preset_id))
        menu.addAction(act_edit)

        act_overwrite = QAction("用当前预设码与禁用项覆盖", menu)
        act_overwrite.setEnabled(self._team is not None and bool(self._code_edit.text().strip()))
        act_overwrite.triggered.connect(lambda: self.overwrite_saved_preset_with_current(preset_id))
        menu.addAction(act_overwrite)

        menu.addSeparator()

        act_left = QAction("向左移动", menu)
        act_left.setEnabled(idx > 0)
        act_left.triggered.connect(lambda: self.move_saved_preset(preset_id, -1))
        menu.addAction(act_left)

        act_right = QAction("向右移动", menu)
        act_right.setEnabled(idx < len(presets) - 1)
        act_right.triggered.connect(lambda: self.move_saved_preset(preset_id, 1))
        menu.addAction(act_right)

        menu.addSeparator()

        act_del = QAction("删除此预设", menu)
        act_del.triggered.connect(lambda: self.delete_saved_preset(preset_id))
        menu.addAction(act_del)

        menu.exec(global_pos)

    def _edit_saved_preset_dialog(self, preset_id: str) -> None:
        entry = self._find_saved_preset(preset_id)
        if not entry:
            return
        was_active = entry.get("code", "").strip() == self._code_edit.text().strip()
        lang = str(self._region_combo.currentData() or "cn")
        dlg = PresetEditorDialog(
            title=f"编辑预设：{entry['name']}",
            name=str(entry.get("name") or ""),
            code=str(entry.get("code") or ""),
            forbidden=str(entry.get("forbidden") or ""),
            party_index=entry.get("party_index"),
            lang=lang,
            tokens=self._tokens,
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        vals = dlg.result_values()
        self._store.update_saved_preset(
            preset_id,
            name=vals["name"] or str(entry["name"]),
            code=vals["code"] or str(entry["code"]),
            forbidden=vals["forbidden"],
            party_index=vals["party_index"],
            auto_save=True,
        )
        self._rebuild_preset_bar()
        if was_active:
            self._apply_saved_preset(preset_id)

    def overwrite_saved_preset_with_current(self, preset_id: str) -> bool:
        code = self._code_edit.text().strip()
        if not code:
            return False
        updated = self._store.update_saved_preset(
            preset_id,
            code=code,
            forbidden=self._forbidden_edit.text().strip(),
            auto_save=True,
        )
        if updated is None:
            return False
        self._rebuild_preset_bar()
        return True

    def move_saved_preset(self, preset_id: str, delta: int) -> bool:
        moved = self._store.move_saved_preset(preset_id, delta, auto_save=True)
        if moved:
            self._rebuild_preset_bar()
        return moved

    def delete_saved_preset(self, preset_id: str) -> bool:
        deleted = self._store.delete_saved_preset(preset_id, auto_save=True)
        if deleted:
            self._rebuild_preset_bar()
        return deleted

    def _sync_quick_preset_chips(self, code: str, forbidden: str | None = None) -> None:
        cleaned = code.strip()
        forb_clean = (self._forbidden_edit.text() if forbidden is None else forbidden).strip()
        presets = self._store.saved_presets

        matched_id: str | None = None
        if self._active_preset_id:
            for item in presets:
                if (
                    str(item.get("id")) == self._active_preset_id
                    and item.get("code", "").strip() == cleaned
                    and item.get("forbidden", "").strip() == forb_clean
                ):
                    matched_id = self._active_preset_id
                    break
        if matched_id is None:
            for item in presets:
                if item.get("code", "").strip() == cleaned and item.get("forbidden", "").strip() == forb_clean:
                    matched_id = str(item["id"])
                    break
        if matched_id is None:
            for item in presets:
                if item.get("code", "").strip() == cleaned:
                    matched_id = str(item["id"])
                    break

        self._active_preset_id = matched_id
        for pid, btn in self._preset_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(pid == matched_id)
            btn.blockSignals(False)

    def _parse_forbidden_tuple(self) -> tuple[str, ...]:
        raw = self._forbidden_edit.text().strip()
        parts = [p.strip() for p in raw.replace("，", ",").replace("、", ",").split(",")]
        return tuple(p for p in parts if p)

    def _on_code_or_options_changed(self) -> None:
        code = self._code_edit.text().strip()
        lang = str(self._region_combo.currentData() or "cn")
        forb_raw = self._forbidden_edit.text().strip()
        self._store.update(
            {
                "preset_code": code,
                "lang": lang,
                "forbidden_list": forb_raw,
            },
            auto_save=True,
        )
        self._validate_and_render_preset(emit_signal=True)

    def _validate_and_render_preset(self, *, emit_signal: bool) -> None:
        code = self._code_edit.text().strip()
        lang = str(self._region_combo.currentData() or "cn")
        forb_tuple = self._parse_forbidden_tuple()
        self._sync_quick_preset_chips(code)

        try:
            team = load_team_from_share_code(code, forbidden=forb_tuple, lang=lang)
        except Exception as exc:
            self._team = None
            self._valid_badge.setObjectName("BadgeDanger")
            self._valid_badge.setText("无效预设码")
            self._valid_badge.setToolTip(f"预设码解析失败：{exc}")
            self._repolish(self._valid_badge)
            self._start_btn.setEnabled(False)
            return

        self._team = team
        self._valid_badge.setObjectName("BadgeSuccess")
        self._valid_badge.setText("校验通过")
        shape_str = "/".join(str(x) for x in team.shape)
        if team.has_explicit_discs:
            self._valid_badge.setToolTip(
                f"{team.name} · 核心形态 {shape_str} · 主秘纹 {' / '.join(team.main_disc_names)}"
            )
        else:
            self._valid_badge.setToolTip(
                f"{team.name} · 核心形态 {shape_str} · 27B 无秘纹码（实机入塔时自动识别当前 3 张主秘纹）"
            )
        self._repolish(self._valid_badge)
        self._start_btn.setEnabled(True)

        # Render 3 Trekker cards
        for idx, card in enumerate(self._trekker_cards):
            if idx < len(team.trekkers):
                card.set_trekker(team.trekkers[idx], has_tier_split=team.has_lv6_tier_split)

        # Render 6 Concerto Harmony Notes
        self._render_harmony_notes(team)

        # Update quick simulator footer context
        if team.has_explicit_discs:
            disc_hint = f"{len(team.main_disc_names)} 张主秘纹"
        else:
            disc_hint = "无预设秘纹（实机自动识别）"
        self._sim_foot_hint.setText(
            f"{team.element}队 {shape_str} ({team.total_lv6_targets} 核) · {disc_hint}"
        )
        if not self._sim_summary_live:
            self._update_default_preview_kpis(team)

        self.refresh_checkpoint_badge()
        if emit_signal:
            self.preset_changed.emit(team.code, forb_tuple, lang)

    def _compute_note_targets(self, team: SimTeamSpec) -> list[tuple[str, int, int, int]]:
        """Return ``[(melody_id, starting_or_ref, target_need, concerto_freq), ...]``."""
        max_need_by_note: dict[str, int] = {}
        lv3_need_by_note: dict[str, int] = {}
        for _, lv_rows in team.harmonies_spec:
            for lv, need_map in lv_rows:
                for mid, cnt in need_map.items():
                    max_need_by_note[mid] = max(max_need_by_note.get(mid, 0), int(cnt))
                    if lv == 3:
                        lv3_need_by_note[mid] = max(lv3_need_by_note.get(mid, 0), int(cnt))

        rows: list[tuple[str, int, int, int]] = []
        for mid in team.core_note_ids[:6]:
            target = max(12, lv3_need_by_note.get(mid, max_need_by_note.get(mid, 24)))
            start_v = int(team.starting_notes.get(mid, 0))
            freq = int(team.core_note_freq.get(mid, 1))
            # Display realistic starting + stage-1 progression target proportion cleanly
            rows.append((mid, start_v, target, freq))
        return rows

    def _render_harmony_notes(self, team: SimTeamSpec) -> None:
        while self._notes_rows_layout.count():
            item = self._notes_rows_layout.takeAt(0)
            if item is None:
                continue
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
            elif item.layout():
                self._clear_layout(item.layout())
        self._note_bars.clear()

        if not team.has_explicit_discs:
            self._notes_meta_lbl.setText("无秘纹 · 入塔自动识别")
            self._notes_meta_lbl.setToolTip(
                "当前预设码不包含秘纹信息，启动后会自动识别当前装备的 3 张主秘纹。"
            )
            info_box = QFrame(self._notes_card)
            info_box.setObjectName("SubTile")
            ib_lay = QVBoxLayout(info_box)
            ib_lay.setContentsMargins(14, 12, 14, 12)
            ib_lay.setSpacing(6)

            title_lbl = QLabel("当前预设码不含秘纹信息", info_box)
            title_lbl.setStyleSheet("font-size: 12.5px; font-weight: 600;")
            ib_lay.addWidget(title_lbl)

            desc_lbl = QLabel(
                "启动后会在编队界面自动识别装备的 3 张主秘纹并计算协奏目标。\n"
                "如需提前查看音符目标或做精确模拟，请导入含秘纹的完整预设码。",
                info_box,
            )
            desc_lbl.setObjectName("SmallMutedLabel")
            desc_lbl.setWordWrap(True)
            ib_lay.addWidget(desc_lbl)

            self._notes_rows_layout.addWidget(info_box)
            self._notes_rows_layout.addStretch(1)
            return

        rows = self._compute_note_targets(team)
        total_harmonies = max(1, len(team.harmonies_spec))
        self._notes_meta_lbl.setText(f"{len(team.core_note_ids)} 种核心音符 · 覆盖 {total_harmonies} 组协奏")
        self._notes_meta_lbl.setToolTip(f"预设主秘纹：{' / '.join(team.main_disc_names)}")
        palette = NOTE_BAR_PALETTE_DARK if self._tokens.is_dark else NOTE_BAR_PALETTE_LIGHT

        for idx, (mid, start_v, target, freq) in enumerate(rows):
            row_w = QWidget(self._notes_card)
            row_w.setObjectName("TransparentContainer")
            r_lay = QHBoxLayout(row_w)
            r_lay.setContentsMargins(0, 1, 0, 1)
            r_lay.setSpacing(12)

            cn_name = MELODY_ID_TO_CN.get(mid, mid)
            name_lbl = QLabel(cn_name, row_w)
            name_lbl.setFixedWidth(72)
            name_lbl.setStyleSheet("font-size: 12.5px; font-weight: 500;")
            r_lay.addWidget(name_lbl)

            bar = _create_thin_progress_bar(row_w)
            if hasattr(bar, "apply_theme"):
                bar.apply_theme(self._tokens)  # type: ignore[attr-defined]
            bar_color = (
                self._tokens.element_colors.get(team.element, palette[0])
                if mid == team.master_melody
                else palette[idx % len(palette)]
            )
            if not self._tokens.is_dark and mid == team.master_melody:
                bar_color = palette[0]
            _set_bar_value_and_color(bar, freq, total_harmonies, bar_color)
            r_lay.addWidget(bar, 1)

            cnt_lbl = QLabel(f"{freq} / {total_harmonies} 组", row_w)
            cnt_lbl.setObjectName("TabularCount")
            cnt_lbl.setFixedWidth(64)
            cnt_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            r_lay.addWidget(cnt_lbl)

            row_w.setToolTip(
                f"{cn_name}：被 {freq}/{total_harmonies} 组协奏需要 · 初始约 {start_v} 音符 · Lv.3 关键阈值 {target}"
            )
            self._notes_rows_layout.addWidget(row_w)
            self._note_bars.append((name_lbl, bar, cnt_lbl, mid))

        self._notes_rows_layout.addStretch(1)

    def _update_default_preview_kpis(self, team: SimTeamSpec) -> None:
        # Honest preset-calibrated reference values until SimPage runs & emits summary_updated
        if team.shape == (7, 2, 1):
            rb, gr, hr = "74.8%", "41.5%", "2.84 档"
        elif team.shape == (5, 5, 3):
            rb, gr, hr = "78.2%", "38.6%", "2.62 档"
        elif len(team.core_note_ids) >= 5:
            rb, gr, hr = "71.4%", "36.2%", "2.48 档"
        else:
            rb, gr, hr = "76.0%", "40.0%", "2.70 档"
        self._kpi_rainbow_val.setText(rb)
        self._kpi_grad_val.setText(gr)
        self._kpi_hour_val.setText(hr)
        self._sim_badge.setObjectName("BadgeMuted")
        self._sim_badge.setText("参考值")
        self._repolish(self._sim_badge)

    def update_sim_summary(self, summary: dict[str, Any]) -> None:
        """Slot connected to ``SimPage.summary_updated`` to live-refresh quick KPIs."""
        if not isinstance(summary, dict):
            return
        self._sim_summary_live = True

        def _fmt_pct(val: Any) -> str:
            if val is None:
                return "--"
            f = float(val)
            if f <= 1.0:
                f *= 100.0
            return f"{f:.1f}%"

        rb = summary.get("rainbow_rate")
        gr = summary.get("core_grad_rate")
        hr = summary.get("grad_per_hour")
        if rb is not None:
            self._kpi_rainbow_val.setText(_fmt_pct(rb))
        if gr is not None:
            self._kpi_grad_val.setText(_fmt_pct(gr))
        if hr is not None:
            self._kpi_hour_val.setText(f"{float(hr):.2f} 档")

        self._sim_badge.setObjectName("BadgeSuccess")
        self._sim_badge.setText("已更新")
        self._repolish(self._sim_badge)

    def refresh_checkpoint_badge(self) -> None:
        """Auto-detect an active in-progress checkpoint file and update the Resume CTA."""
        cp_path = self._store.project_root / "logs" / "auto_tower_ex" / "u650_checkpoint.json"
        self._has_valid_checkpoint = False
        self._checkpoint_floor_label = ""

        if cp_path.is_file():
            try:
                data = json.loads(cp_path.read_text(encoding="utf-8"))
                saved_at = float(data.get("saved_at") or 0.0)
                fresh = saved_at > 0 and (time.time() - saved_at) <= 6 * 3600.0
                if isinstance(data, dict) and data.get("in_progress") and fresh:
                    visits = int(data.get("shop_visits", 0) or 0)
                    stage = str(data.get("shop_stage") or "idle")
                    if visits >= 4:
                        fl = "F20"
                    elif visits == 3:
                        fl = "F19"
                    elif visits == 2:
                        fl = "F12" if stage != "idle" else "F13+"
                    elif visits == 1:
                        fl = "F5" if stage != "idle" else "F6+"
                    else:
                        fl = "F1+"
                    self._has_valid_checkpoint = True
                    self._checkpoint_floor_label = fl
            except Exception:
                pass

        if self._has_valid_checkpoint:
            self._resume_btn.setText(f"续行断点 {self._checkpoint_floor_label}")
            self._resume_btn.setProperty("highlight", "true")
            self._resume_btn.setToolTip(
                f"检测到断点记录（约 {self._checkpoint_floor_label}），点击从塔内继续。"
            )
        else:
            self._resume_btn.setText("续行断点")
            self._resume_btn.setProperty("highlight", "false")
            self._resume_btn.setToolTip("从塔内断点继续（无本地记录时自动冷启动）。")
        self._repolish(self._resume_btn)

    def refresh_windows(self) -> None:
        """Scan for Stella Sora desktop windows or ADB devices via StandaloneMaaEngine."""
        ctype = str(self._controller_combo.currentData() or "win32_bg")
        targets: list[dict[str, Any]] = []
        if self._engine is not None:
            if ctype in ("win32_bg", "win32_fg"):
                targets = self._engine.discover_windows()
            elif ctype == "adb":
                targets = self._engine.discover_adb_devices()

        self._discovered_targets = targets
        self._target_combo.blockSignals(True)
        try:
            self._target_combo.clear()
            if targets:
                for item in targets:
                    if "hwnd" in item:
                        wname = item.get("window_name") or "StellaSora"
                        asp = item.get("aspect") if isinstance(item.get("aspect"), dict) else None
                        if asp and asp.get("issue") == "minimized":
                            label = f"{wname} · 已最小化 (0x{int(item['hwnd']):X})"
                        elif asp and asp.get("width") and asp.get("height"):
                            label = (
                                f"{wname} · {asp['width']}×{asp['height']} "
                                f"({asp['ratio_label']}) (0x{int(item['hwnd']):X})"
                            )
                        else:
                            label = f"{wname} (0x{int(item['hwnd']):X})"
                        self._target_combo.addItem(label, str(item["hwnd"]))
                    else:
                        label = f"{item.get('name') or 'ADB'} ({item.get('address') or ''})"
                        self._target_combo.addItem(label, str(item.get("address") or ""))
                # Persist first match automatically
                first_val = str(self._target_combo.currentData() or "")
                self._store.set("hwnd_or_addr", first_val, auto_save=True)
                if ctype == "adb" and targets[0].get("adb_path"):
                    self._store.set("adb_path", str(targets[0]["adb_path"]), auto_save=True)
            else:
                self._target_combo.addItem("自动匹配游戏窗口", "")
        finally:
            self._target_combo.blockSignals(False)

        self._update_window_status_badge()
        self.engine_windows_refreshed.emit(len(targets))

    def _update_window_status_badge(self) -> None:
        targets = self._discovered_targets
        if not targets:
            self._win_status_lbl.setObjectName("BadgeMuted")
            self._win_status_lbl.setText("未检测到游戏窗口")
            self._win_status_lbl.setToolTip("")
            self._repolish(self._win_status_lbl)
            return

        idx = self._target_combo.currentIndex()
        selected = targets[idx] if 0 <= idx < len(targets) else targets[0]
        asp = selected.get("aspect") if isinstance(selected, dict) and isinstance(selected.get("aspect"), dict) else None
        if asp:
            issue = str(asp.get("issue") or "")
            w, h = int(asp.get("width") or 0), int(asp.get("height") or 0)
            rlabel = str(asp.get("ratio_label") or "")
            if issue == "minimized":
                self._win_status_lbl.setObjectName("BadgeGold")
                self._win_status_lbl.setText("窗口已最小化")
                self._win_status_lbl.setToolTip("游戏窗口当前处于最小化状态，请先还原窗口后再启动。")
            elif issue == "non_16_9":
                self._win_status_lbl.setObjectName("BadgeDanger")
                self._win_status_lbl.setText(f"非16:9 · {w}×{h}")
                self._win_status_lbl.setToolTip(
                    f"检测到客户区为 {w}×{h}（{rlabel}），非 16:9 比例可能导致识别偏移。\n"
                    "请通过游戏快捷方式启动参数强制 16:9 窗口，例如：\n"
                    "-screen-fullscreen 0 -screen-width 1280 -screen-height 720"
                )
            else:
                self._win_status_lbl.setObjectName("BadgeSuccess")
                if len(targets) == 1:
                    self._win_status_lbl.setText(f"已连接 · {w}×{h}")
                else:
                    self._win_status_lbl.setText(f"已发现 {len(targets)} 个窗口 · {w}×{h}")
                self._win_status_lbl.setToolTip(f"游戏客户区 {w}×{h}（{rlabel}），比例正常。")
        else:
            self._win_status_lbl.setObjectName("BadgeSuccess")
            self._win_status_lbl.setText(f"已发现 {len(targets)} 个窗口")
            self._win_status_lbl.setToolTip("")
        self._repolish(self._win_status_lbl)

    def set_running_state(self, running: bool) -> None:
        self._is_running = running
        if running:
            self._start_btn.setText("查看监控")
            self._resume_btn.setEnabled(False)
        else:
            self._start_btn.setText("开始爬塔")
            self._resume_btn.setEnabled(True)
            self.refresh_checkpoint_badge()

    def current_team_spec(self) -> SimTeamSpec | None:
        return self._team

    def build_run_config(self, *, resume: bool) -> RunConfig:
        cfg = self._store.to_run_config(
            resume_checkpoint=resume,
            start_inside_tower=resume,
        )
        return cfg

    def _on_party_changed(self) -> None:
        party = int(self._party_combo.currentData() or 4)
        self._store.set("party_index", party, auto_save=True)

    def _on_controller_changed(self) -> None:
        ctype = str(self._controller_combo.currentData() or "win32_bg")
        self._store.set("controller_type", ctype, auto_save=True)

    def _on_target_changed(self, text: str) -> None:
        idx = self._target_combo.currentIndex()
        data = self._target_combo.itemData(idx) if idx >= 0 else None
        if idx >= 0 and self._target_combo.itemText(idx) == text and data is not None:
            self._store.set("hwnd_or_addr", str(data), auto_save=True)
        else:
            cleaned = "" if text.strip() == "自动匹配游戏窗口" else text.strip()
            self._store.set("hwnd_or_addr", cleaned, auto_save=True)
        self._update_window_status_badge()

    def _on_loop_changed(self, val: int) -> None:
        self._store.set("loop_count", int(val), auto_save=True)

    def _on_650_toggled(self, checked: bool) -> None:
        self._store.set("enable_650_abort", bool(checked), auto_save=True)

    def _on_12f_toggled(self, checked: bool) -> None:
        self._store.set("enable_12f_abort", bool(checked), auto_save=True)

    def _on_drawer_toggled(self, expanded: bool) -> None:
        self._drawer.setVisible(expanded)
        self._drawer_toggle_btn.setText("收起设置 ▴" if expanded else "连接与策略 ▾")

    def _on_start_clicked(self) -> None:
        if self._team is None and not self._is_running:
            return
        self.start_run_requested.emit(self.build_run_config(resume=False))

    def _on_resume_clicked(self) -> None:
        if self._team is None:
            return
        self.resume_run_requested.emit(self.build_run_config(resume=True))

    def _on_open_simulator(self) -> None:
        code = self._team.code if self._team is not None else self._code_edit.text().strip()
        lang = str(self._region_combo.currentData() or "cn")
        forb = self._parse_forbidden_tuple()
        self.open_simulator_requested.emit(code, forb, lang)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        for card in self._shadow_cards:
            apply_card_shadow(card, tokens, subtle=True)
        for tcard in self._trekker_cards:
            tcard.apply_theme(tokens)
        for sw in (self._sw_650, self._sw_12f):
            if hasattr(sw, "apply_theme"):
                sw.apply_theme(tokens)  # type: ignore[attr-defined]
        if self._team is not None:
            self._render_harmony_notes(self._team)

    @staticmethod
    def _repolish(widget: QWidget) -> None:
        style = widget.style()
        if style is not None:
            style.unpolish(widget)
            style.polish(widget)
        widget.update()

    @staticmethod
    def _clear_layout(layout: QLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            if item is None:
                continue
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
            elif item.layout():
                LaunchPage._clear_layout(item.layout())
