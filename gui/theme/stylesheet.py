"""Dual-theme pure PySide6 QSS stylesheet generator and elevation helpers.

Strictly built on ``gui.contracts.ThemeTokens`` (Soft Astral Pearl light mode
and Soft Twilight Slate dark mode — zero pitch-black surfaces, zero GPL deps).
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import QGraphicsDropShadowEffect, QWidget

from gui.contracts import ThemeTokens


_CHEVRON_ICON_CACHE: dict[str, str] = {}


def _get_chevron_icon_url(hex_color: str, direction: str = "down") -> str:
    """Render a crisp 24x24 anti-aliased chevron PNG in system temp for QSS."""
    dir_key = "up" if direction == "up" else "down"
    key = f"{hex_color.strip().lower()}_{dir_key}"
    cached = _CHEVRON_ICON_CACHE.get(key)
    if cached and Path(cached).is_file():
        return cached.replace("\\", "/")

    safe_tag = hex_color.strip().lower().lstrip("#")
    out_path = Path(tempfile.gettempdir()) / f"autotowerex_chevron_{safe_tag}_{dir_key}.png"
    try:
        img = QImage(24, 24, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(
            QColor(hex_color),
            2.4,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        p.setPen(pen)
        if dir_key == "up":
            p.drawLine(QPointF(6.0, 15.0), QPointF(12.0, 9.0))
            p.drawLine(QPointF(12.0, 9.0), QPointF(18.0, 15.0))
        else:
            p.drawLine(QPointF(6.0, 9.5), QPointF(12.0, 15.5))
            p.drawLine(QPointF(12.0, 15.5), QPointF(18.0, 9.5))
        p.end()
        img.save(str(out_path), "PNG")
        _CHEVRON_ICON_CACHE[key] = str(out_path)
        return str(out_path).replace("\\", "/")
    except Exception:
        return ""


FONT_FAMILY_STACK = (
    '"Segoe UI Variable Text", "Microsoft YaHei UI", "Segoe UI", "PingFang SC", sans-serif'
)
MONO_FONT_STACK = (
    '"Cascadia Mono", "Consolas", "Microsoft YaHei UI", monospace'
)


def apply_card_shadow(widget: QWidget, tokens: ThemeTokens, *, subtle: bool = False) -> None:
    """Attach or update a gentle ambient shadow matching the active theme."""
    effect = widget.graphicsEffect()
    if not isinstance(effect, QGraphicsDropShadowEffect):
        effect = QGraphicsDropShadowEffect(widget)
        widget.setGraphicsEffect(effect)

    if tokens.is_dark:
        effect.setBlurRadius(14 if subtle else 20)
        effect.setOffset(0, 3 if subtle else 5)
        effect.setColor(QColor(12, 17, 29, 48 if subtle else 72))
    else:
        effect.setBlurRadius(16 if subtle else 24)
        effect.setOffset(0, 3 if subtle else 5)
        effect.setColor(QColor(30, 41, 59, 14 if subtle else 22))


def build_stylesheet(tokens: ThemeTokens) -> str:
    """Compile the complete application QSS stylesheet for ``tokens``."""
    t = tokens
    secondary_hover_bg = "#33405A" if t.is_dark else "#F8FAFC"
    secondary_pressed_bg = "#2A354C" if t.is_dark else "#EEF2F7"
    input_bg = "#232C40" if t.is_dark else "#F8FAFC"
    input_focus_border = t.accent if t.is_dark else t.primary
    combo_drop_bg = "#2B354B" if t.is_dark else "#FFFFFF"
    combo_sel_bg = "#35435E" if t.is_dark else "#FEF3DC"
    scroll_handle = "#475674" if t.is_dark else "#CBD5E1"
    scroll_handle_hover = "#5E7399" if t.is_dark else "#94A3B8"
    chip_hover_bg = "#34415A" if t.is_dark else "#EEF2F7"
    divider_color = "#35425C" if t.is_dark else "#E9EEF5"
    primary_pressed = "#D9B063" if t.is_dark else "#CF9A40"
    disabled_bg = "#2F3950" if t.is_dark else "#E2E8F0"
    disabled_text = "#64748B" if t.is_dark else "#94A3B8"
    tooltip_bg = "#1B2232" if t.is_dark else "#1E293B"
    tooltip_text = "#F8FAFC"
    chevron_url = _get_chevron_icon_url(t.text_muted, "down")
    chevron_up_url = _get_chevron_icon_url(t.text_muted, "up")
    chevron_rule = (
        f'image: url("{chevron_url}"); width: 12px; height: 12px;'
        if chevron_url
        else "image: none;"
    )
    spin_up_rule = (
        f'image: url("{chevron_up_url}"); width: 10px; height: 10px;'
        if chevron_up_url
        else "image: none;"
    )
    spin_down_rule = (
        f'image: url("{chevron_url}"); width: 10px; height: 10px;'
        if chevron_url
        else "image: none;"
    )

    return f"""
/* ==================== Global Typography & Base ==================== */
* {{
    font-family: {FONT_FAMILY_STACK};
    color: {t.text};
    outline: none;
}}

QMainWindow, QDialog {{
    background-color: {t.window_bg};
}}

QWidget#CentralRoot, QWidget#PageViewport, QWidget#TransparentContainer {{
    background: transparent;
}}

QScrollArea {{
    background: transparent;
    border: none;
}}
QScrollArea > QWidget > QWidget {{
    background: transparent;
}}

QToolTip {{
    background-color: {tooltip_bg};
    color: {tooltip_text};
    border: 1px solid {t.border_strong};
    border-radius: 7px;
    padding: 6px 10px;
    font-size: 12px;
}}

/* ==================== Navigation Rail ==================== */
QFrame#Sidebar {{
    background-color: {t.sidebar_bg};
    border: none;
    border-right: 1px solid {t.border};
}}

QLabel#BrandTitle {{
    font-size: 16px;
    font-weight: 700;
    color: {t.text};
    letter-spacing: 0.2px;
}}

QLabel#BrandSubtitle {{
    font-size: 11px;
    font-weight: 500;
    color: {t.text_muted};
}}

QFrame#EngineStatusPill {{
    background-color: {t.card_bg};
    border: 1px solid {t.border};
    border-radius: 14px;
}}

QLabel#EngineStatusText {{
    font-size: 11.5px;
    font-weight: 500;
    color: {t.text_muted};
}}

/* ==================== Top Header Strip ==================== */
QFrame#TopHeaderBar {{
    background: transparent;
    border: none;
}}

QLabel#HeaderTitle {{
    font-size: 13px;
    font-weight: 600;
    color: {t.text_muted};
}}

/* ==================== Cards & Surfaces ==================== */
QFrame#Card {{
    background-color: {t.card_bg};
    border: 1px solid {t.border};
    border-radius: 14px;
}}

QFrame#CardAlt {{
    background-color: {t.card_alt_bg};
    border: 1px solid {t.border};
    border-radius: 12px;
}}

QFrame#SubTile {{
    background-color: {t.card_alt_bg};
    border: 1px solid {divider_color};
    border-radius: 10px;
}}

QFrame#HairlineDivider {{
    background-color: {divider_color};
    border: none;
    max-height: 1px;
    min-height: 1px;
}}

QFrame#InputPill {{
    background-color: {input_bg};
    border: 1px solid {t.border};
    border-radius: 10px;
}}

QFrame#InputPill[focused="true"] {{
    border: 1px solid {input_focus_border};
}}

/* ==================== Headings & Labels ==================== */
QLabel#PageTitle {{
    font-size: 19px;
    font-weight: 700;
    color: {t.text};
}}

QLabel#SectionTitle {{
    font-size: 15px;
    font-weight: 700;
    color: {t.text};
}}

QLabel#CardTitle {{
    font-size: 14px;
    font-weight: 700;
    color: {t.text};
}}

QLabel#MutedLabel {{
    font-size: 12px;
    color: {t.text_muted};
}}

QLabel#SmallMutedLabel {{
    font-size: 11px;
    color: {t.text_muted};
}}

QLabel#KpiLabel {{
    font-size: 12px;
    font-weight: 500;
    color: {t.text_muted};
}}

QLabel#KpiValue {{
    font-size: 24px;
    font-weight: 700;
    color: {t.text};
}}

QLabel#KpiValueCompact {{
    font-size: 21px;
    font-weight: 700;
    color: {t.text};
}}

QLabel#TabularCount {{
    font-size: 12px;
    font-weight: 600;
    color: {t.text_muted};
}}

/* ==================== Badges & Pills ==================== */
QLabel#BadgeSuccess {{
    background-color: {t.success_bg};
    color: {t.success};
    border-radius: 9px;
    padding: 3px 10px;
    font-size: 11.5px;
    font-weight: 600;
}}

QLabel#BadgeDanger {{
    background-color: {t.danger_bg};
    color: {t.danger};
    border-radius: 9px;
    padding: 3px 10px;
    font-size: 11.5px;
    font-weight: 600;
}}

QLabel#BadgeGold {{
    background-color: {t.gold_bg};
    color: {t.gold};
    border-radius: 9px;
    padding: 3px 10px;
    font-size: 11.5px;
    font-weight: 700;
}}

QLabel#BadgeAccent {{
    background-color: {t.accent_bg};
    color: {t.accent};
    border-radius: 9px;
    padding: 3px 10px;
    font-size: 11.5px;
    font-weight: 600;
}}

QLabel#BadgeMuted {{
    background-color: {t.card_alt_bg};
    color: {t.text_muted};
    border: 1px solid {t.border};
    border-radius: 9px;
    padding: 3px 10px;
    font-size: 11.5px;
    font-weight: 600;
}}

/* ==================== Buttons ==================== */
QPushButton#PrimaryButton {{
    background-color: {t.primary};
    color: {t.primary_text};
    border: none;
    border-radius: 10px;
    padding: 8px 18px;
    font-size: 13px;
    font-weight: 700;
    min-height: 22px;
}}

QPushButton#PrimaryButton:hover {{
    background-color: {t.primary_hover};
}}

QPushButton#PrimaryButton:pressed {{
    background-color: {primary_pressed};
}}

QPushButton#PrimaryButton:disabled {{
    background-color: {disabled_bg};
    color: {disabled_text};
}}

QPushButton#SecondaryButton {{
    background-color: {t.card_bg};
    color: {t.text};
    border: 1px solid {t.border};
    border-radius: 10px;
    padding: 8px 14px;
    font-size: 13px;
    font-weight: 600;
    min-height: 22px;
}}

QPushButton#SecondaryButton:hover {{
    background-color: {secondary_hover_bg};
    border-color: {t.border_strong};
}}

QPushButton#SecondaryButton:pressed {{
    background-color: {secondary_pressed_bg};
}}

QPushButton#SecondaryButton:disabled {{
    background-color: {t.card_alt_bg};
    color: {disabled_text};
    border-color: {t.border};
}}

QPushButton#SecondaryButton[highlight="true"] {{
    background-color: {t.gold_bg};
    border: 1px solid {t.primary};
    color: {t.gold};
}}

QPushButton#DangerButton {{
    background-color: {t.danger_bg};
    color: {t.danger};
    border: 1px solid {t.danger};
    border-radius: 10px;
    padding: 7px 14px;
    font-size: 13px;
    font-weight: 600;
    min-height: 22px;
}}

QPushButton#DangerButton:hover {{
    background-color: {t.danger};
    color: #FFFFFF;
}}

QPushButton#DangerButton:disabled {{
    background-color: {t.card_alt_bg};
    color: {disabled_text};
    border-color: {t.border};
}}

QPushButton#ChipButton {{
    background-color: {t.card_alt_bg};
    color: {t.text_muted};
    border: 1px solid {t.border};
    border-radius: 9px;
    padding: 3px 11px;
    min-height: 22px;
    font-size: 12px;
    font-weight: 500;
}}

QPushButton#ChipButton:hover {{
    background-color: {chip_hover_bg};
    color: {t.text};
    border-color: {t.border_strong};
}}

QPushButton#ChipButton:checked {{
    background-color: {t.gold_bg};
    color: {t.gold};
    border: 1px solid {t.primary};
    font-weight: 600;
}}

QPushButton#ChipButton:pressed {{
    background-color: {secondary_pressed_bg};
}}

QPushButton#ChipButton:disabled {{
    background-color: transparent;
    color: {disabled_text};
    border-color: {divider_color};
}}

QPushButton#AddChipButton {{
    background-color: transparent;
    color: {t.text_muted};
    border: 1px dashed {t.border_strong};
    border-radius: 9px;
    padding: 3px 10px;
    min-height: 20px;
    font-size: 12px;
    font-weight: 600;
}}

QPushButton#AddChipButton:hover {{
    background-color: {t.gold_bg};
    color: {t.gold};
    border: 1px dashed {t.primary};
}}

QPushButton#ConcertoChipDefault {{
    background-color: {t.card_alt_bg};
    color: {t.text};
    border: 1px solid {t.border};
    border-radius: 8px;
    padding: 2px 8px;
    min-height: 20px;
    font-size: 11.5px;
    font-weight: 500;
}}

QPushButton#ConcertoChipDefault:hover {{
    background-color: {chip_hover_bg};
    border-color: {t.border_strong};
}}

QPushButton#ConcertoChipBoost {{
    background-color: {t.gold_bg};
    color: {t.gold};
    border: 1px solid {t.primary};
    border-radius: 8px;
    padding: 2px 8px;
    min-height: 20px;
    font-size: 11.5px;
    font-weight: 700;
}}

QPushButton#ConcertoChipBoost:hover {{
    border-color: {t.primary_hover};
}}

QPushButton#ConcertoChipSuppress {{
    background-color: {input_bg};
    color: {t.text_muted};
    border: 1px dashed {t.border_strong};
    border-radius: 8px;
    padding: 2px 8px;
    min-height: 20px;
    font-size: 11.5px;
    font-weight: 500;
}}

QPushButton#ConcertoChipSuppress:hover {{
    color: {t.text};
    border-color: {t.text_muted};
}}

QPushButton#AdminWarnPill {{
    background-color: {t.danger_bg};
    color: {t.danger};
    border: 1px solid {t.danger};
    border-radius: 9px;
    padding: 3px 10px;
    min-height: 20px;
    font-size: 11.5px;
    font-weight: 600;
}}

QPushButton#AdminWarnPill:hover {{
    background-color: {t.danger};
    color: #FFFFFF;
}}

QMenu {{
    background-color: {combo_drop_bg};
    color: {t.text};
    border: 1px solid {t.border_strong};
    border-radius: 10px;
    padding: 5px;
}}

QMenu::item {{
    padding: 6px 14px;
    border-radius: 6px;
    font-size: 12.5px;
}}

QMenu::item:selected {{
    background-color: {combo_sel_bg};
    color: {t.text};
}}

QMenu::item:disabled {{
    color: {disabled_text};
}}

QMenu::separator {{
    height: 1px;
    background-color: {divider_color};
    margin: 4px 8px;
}}

QDialog {{
    background-color: {t.card_bg};
    color: {t.text};
}}

QPushButton#GhostButton {{
    background: transparent;
    color: {t.text_muted};
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 5px 10px;
    font-size: 12px;
    font-weight: 600;
}}

QPushButton#GhostButton:hover {{
    background-color: {t.card_alt_bg};
    color: {t.text};
    border-color: {t.border};
}}

/* ==================== Inputs, Combos, SpinBoxes ==================== */
QLineEdit#InlineCodeEdit {{
    background: transparent;
    border: none;
    color: {t.text};
    font-family: {MONO_FONT_STACK};
    font-size: 12.5px;
    padding: 4px 4px;
    selection-background-color: {t.primary};
    selection-color: {t.primary_text};
}}

QLineEdit {{
    background-color: {input_bg};
    color: {t.text};
    border: 1px solid {t.border};
    border-radius: 9px;
    padding: 6px 10px;
    font-size: 12.5px;
    selection-background-color: {t.primary};
    selection-color: {t.primary_text};
}}

QLineEdit:focus {{
    border: 1px solid {input_focus_border};
}}

QLineEdit#CompactSearchInput {{
    padding: 3px 10px;
    font-size: 12px;
}}

QLineEdit#CompactDrawerInput {{
    border-radius: 8px;
    padding: 2px 9px;
    font-size: 12px;
    min-height: 20px;
    max-height: 28px;
}}

QComboBox {{
    background-color: {input_bg};
    color: {t.text};
    border: 1px solid {t.border};
    border-radius: 10px;
    padding: 5px 18px 5px 9px;
    font-size: 13px;
    font-weight: 500;
    min-height: 22px;
}}

QComboBox#CompactCombo {{
    border-radius: 8px;
    padding: 2px 18px 2px 9px;
    font-size: 12px;
    font-weight: 500;
    min-height: 20px;
    max-height: 28px;
}}

QComboBox:hover {{
    border-color: {t.border_strong};
}}

QComboBox:focus {{
    border-color: {input_focus_border};
}}

QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 20px;
    border: none;
    background: transparent;
}}

QComboBox::down-arrow {{
    {chevron_rule}
    margin-right: 4px;
}}

QComboBox QAbstractItemView {{
    background-color: {combo_drop_bg};
    color: {t.text};
    border: 1px solid {t.border_strong};
    border-radius: 8px;
    padding: 4px;
    selection-background-color: {combo_sel_bg};
    selection-color: {t.text};
    outline: none;
}}

QSpinBox {{
    background-color: {input_bg};
    color: {t.text};
    border: 1px solid {t.border};
    border-radius: 10px;
    padding: 5px 4px 5px 10px;
    font-size: 13px;
    font-weight: 500;
    min-height: 22px;
}}

QSpinBox:hover {{
    border-color: {t.border_strong};
}}

QSpinBox:focus {{
    border-color: {input_focus_border};
}}

QSpinBox::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 22px;
    border: none;
    background: transparent;
    border-top-right-radius: 9px;
    margin-top: 2px;
    margin-right: 2px;
}}

QSpinBox::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 22px;
    border: none;
    background: transparent;
    border-bottom-right-radius: 9px;
    margin-bottom: 2px;
    margin-right: 2px;
}}

QSpinBox::up-button:hover, QSpinBox::down-button:hover {{
    background-color: {chip_hover_bg};
}}

QSpinBox::up-arrow {{
    {spin_up_rule}
}}

QSpinBox::down-arrow {{
    {spin_down_rule}
}}

QSpinBox#CompactSpinBox {{
    border-radius: 7px;
    padding: 0px 2px 0px 7px;
    font-size: 12px;
    font-weight: 500;
    min-height: 22px;
    max-height: 24px;
}}

QSpinBox#CompactSpinBox::up-button {{
    width: 18px;
    border-top-right-radius: 6px;
    margin-top: 1px;
    margin-right: 1px;
}}

QSpinBox#CompactSpinBox::down-button {{
    width: 18px;
    border-bottom-right-radius: 6px;
    margin-bottom: 1px;
    margin-right: 1px;
}}

QPlainTextEdit#LogViewer, QTextBrowser#LogViewer {{
    background-color: {t.card_alt_bg};
    color: {t.text};
    border: 1px solid {divider_color};
    border-radius: 10px;
    padding: 8px 10px;
    font-family: {MONO_FONT_STACK};
    font-size: 12px;
}}

/* ==================== Thin Pill Scrollbars ==================== */
QScrollBar:vertical {{
    background: transparent;
    width: 7px;
    margin: 2px 0px;
}}

QScrollBar::handle:vertical {{
    background-color: {scroll_handle};
    border-radius: 3px;
    min-height: 28px;
}}

QScrollBar::handle:vertical:hover {{
    background-color: {scroll_handle_hover};
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: transparent;
    height: 0px;
}}

QScrollBar:horizontal {{
    background: transparent;
    height: 7px;
    margin: 0px 2px;
}}

QScrollBar::handle:horizontal {{
    background-color: {scroll_handle};
    border-radius: 3px;
    min-width: 28px;
}}

QScrollBar::handle:horizontal:hover {{
    background-color: {scroll_handle_hover};
}}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: transparent;
    width: 0px;
}}
"""
