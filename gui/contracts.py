"""Shared interface contracts between gui-shell, gui-sim-records, and updater-pack."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ThemeTokens:
    """Color and geometry tokens shared by stylesheets and QPainter custom widgets."""

    name: str  # "light" | "dark"
    label: str
    is_dark: bool
    window_bg: str
    window_grad_top: str
    window_grad_bottom: str
    sidebar_bg: str
    card_bg: str
    card_alt_bg: str
    border: str
    border_strong: str
    text: str
    text_muted: str
    primary: str
    primary_hover: str
    primary_text: str
    accent: str
    accent_bg: str
    gold: str
    gold_bg: str
    success: str
    success_bg: str
    danger: str
    danger_bg: str
    chart_baseline: str
    chart_candidate: str
    chart_gold: str
    chart_grid: str
    toggle_off_bg: str
    toggle_on_start: str
    toggle_on_end: str
    element_colors: dict[str, str] = field(default_factory=dict)


LIGHT_TOKENS = ThemeTokens(
    name="light",
    label="柔光星辉浅色",
    is_dark=False,
    window_bg="#F5F7FB",
    window_grad_top="#EEF4FC",
    window_grad_bottom="#FAF6EE",
    sidebar_bg="#F8FAFD",
    card_bg="#FFFFFF",
    card_alt_bg="#F4F6FA",
    border="#E2E8F0",
    border_strong="#CBD5E1",
    text="#1E293B",
    text_muted="#64748B",
    primary="#E5B562",
    primary_hover="#DDA84D",
    primary_text="#FFFFFF",
    accent="#3B82F6",
    accent_bg="#FEF3DC",
    gold="#D99B26",
    gold_bg="#FEF6E4",
    success="#16A34A",
    success_bg="#DCFCE7",
    danger="#E11D48",
    danger_bg="#FFE4E6",
    chart_baseline="#94A3B8",
    chart_candidate="#38BDF8",
    chart_gold="#E5B562",
    chart_grid="#E2E8F0",
    toggle_off_bg="#CBD5E1",
    toggle_on_start="#38BDF8",
    toggle_on_end="#E5B562",
    element_colors={
        "水": "#38BDF8",
        "火": "#FB7185",
        "地": "#D99B52",
        "风": "#34D399",
        "光": "#EAB308",
        "暗": "#8B5CF6",
    },
)

DARK_TOKENS = ThemeTokens(
    name="dark",
    label="轻透暮蓝深色",
    is_dark=True,
    window_bg="#232B3E",
    window_grad_top="#20283A",
    window_grad_bottom="#273147",
    sidebar_bg="#1F2738",
    card_bg="#2B354B",
    card_alt_bg="#242D41",
    border="#3D4B66",
    border_strong="#5E7399",
    text="#F1F5F9",
    text_muted="#94A3B8",
    primary="#E5BE73",
    primary_hover="#ECCB89",
    primary_text="#1A202E",
    accent="#67E8F9",
    accent_bg="#2E3B52",
    gold="#F0CA7B",
    gold_bg="#3C3732",
    success="#34D399",
    success_bg="#1E3A36",
    danger="#FB7185",
    danger_bg="#3D2634",
    chart_baseline="#68C7D6",
    chart_candidate="#E9C27B",
    chart_gold="#F0CA7B",
    chart_grid="#394660",
    toggle_off_bg="#3B465E",
    toggle_on_start="#67E8F9",
    toggle_on_end="#E8C678",
    element_colors={
        "水": "#38BDF8",
        "火": "#FB7185",
        "地": "#E0A458",
        "风": "#34D399",
        "光": "#FACC15",
        "暗": "#A78BFA",
    },
)

THEME_MAP: dict[str, ThemeTokens] = {
    "light": LIGHT_TOKENS,
    "dark": DARK_TOKENS,
}
