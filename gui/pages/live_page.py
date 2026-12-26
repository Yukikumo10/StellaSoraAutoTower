"""Live Run Monitor page ("实时监控") for AutoTowerEX Studio.

Polls ``runtime.state_bridge.StateBridge`` every 250 ms via ``QTimer`` to show:
- 20-floor progress stepper marking Events (F2/F9/F16), Shops (F5/F12/F19/F20),
  and Bosses (F6/F13/F20), plus Pause/Stop controls
- 4 real-time KPI cards (Coins/Refreshes, 650 Gamble / 12F Check, Core Progress
  & +3 Quota, Estimated Build Rank)
- 6 Concerto live progress bars + filterable structured Chinese decision log feed
"""

from __future__ import annotations

import html
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from gui.contracts import LIGHT_TOKENS, ThemeTokens
from gui.pages.launch_page import (
    NOTE_BAR_PALETTE_DARK,
    NOTE_BAR_PALETTE_LIGHT,
    _create_thin_progress_bar,
    _set_bar_value_and_color,
)
from gui.theme.stylesheet import apply_card_shadow
from runtime.maa_engine import StandaloneMaaEngine
from runtime.state_bridge import StateBridge
from sim.data_loader import (
    AUTO_LOCK_SCORE,
    LV25_CLIFF_SCORE,
    RAINBOW_CLIFF_SCORE,
    compute_build_score,
    lookup_build_rank,
)


EVENT_FLOORS = frozenset({2, 9, 16})
SHOP_FLOORS = frozenset({5, 12, 19, 20})
BOSS_FLOORS = frozenset({6, 13, 20})

PHASE_LABELS: dict[str, str] = {
    "idle": "等待开始",
    "starting": "正在启动",
    "prep": "准备中",
    "party_select": "选择编队",
    "setup_scan": "识别秘纹",
    "climbing": "爬塔中",
    "potential": "选择潜能",
    "event": "处理事件",
    "shop": "商店购买",
    "aborting": "早退重开",
    "settlement": "结算中",
    "loop": "准备下一局",
    "stopping": "正在停止",
    "error": "运行出错",
}

LOG_FILTERS: tuple[tuple[str, str], ...] = (
    ("all", "全部"),
    ("decision", "决策"),
    ("shop", "商店"),
    ("potential", "潜能"),
    ("alert", "告警"),
)


class FloorStepperWidget(QWidget):
    """Anti-aliased 20-floor progress stepper highlighting Events, Shops, and Bosses."""

    def __init__(self, tokens: ThemeTokens = LIGHT_TOKENS, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._current_floor = 0
        self._running = False
        self.setMinimumHeight(74)
        self.setMaximumHeight(78)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_floor(self, floor_num: int, *, running: bool = False) -> None:
        clamped = max(0, min(20, int(floor_num)))
        if clamped != self._current_floor or running != self._running:
            self._current_floor = clamped
            self._running = running
            self.update()

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        t = self._tokens
        w = float(self.width())
        pad_x = 30.0
        usable_w = max(200.0, w - 2.0 * pad_x)
        step = usable_w / 19.0
        track_y = 38.0

        # Background track
        track_color = QColor("#35425C" if t.is_dark else "#E5EBF3")
        p.setPen(QPen(track_color, 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(pad_x, track_y), QPointF(pad_x + usable_w, track_y))

        # Active progress track
        if self._current_floor >= 1:
            prog_x = pad_x + step * (self._current_floor - 1)
            grad = QLinearGradient(pad_x, track_y, max(pad_x + 1.0, prog_x), track_y)
            grad.setColorAt(0.0, QColor(t.toggle_on_start))
            grad.setColorAt(1.0, QColor(t.primary))
            p.setPen(QPen(grad, 3.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(pad_x, track_y), QPointF(prog_x, track_y))

        tag_font = QFont(self.font())
        tag_font.setPointSizeF(8.0)
        tag_font.setBold(True)
        num_font = QFont(self.font())
        num_font.setPointSizeF(8.5)

        event_col = QColor("#A78BFA" if t.is_dark else "#7C3AED")
        shop_col = QColor(t.gold)
        boss_col = QColor(t.danger)
        muted_col = QColor(t.text_muted)
        card_bg = QColor(t.card_bg)
        border_col = QColor(t.border_strong)

        for fl in range(1, 21):
            cx = pad_x + step * (fl - 1)
            is_event = fl in EVENT_FLOORS
            is_shop = fl in SHOP_FLOORS
            is_boss = fl in BOSS_FLOORS
            is_special = is_event or is_shop or is_boss
            is_done = self._current_floor > fl
            is_cur = self._current_floor == fl

            # Top milestone tag
            tag = ""
            tag_color = muted_col
            if fl == 20:
                tag, tag_color = "王·终店", boss_col
            elif is_boss:
                tag, tag_color = "王", boss_col
            elif is_shop:
                tag, tag_color = ("12体检" if fl == 12 else "商"), shop_col
            elif is_event:
                tag, tag_color = ("650" if fl == 2 else "事"), event_col

            if tag:
                p.setFont(tag_font)
                p.setPen(tag_color)
                tw = 56.0 if len(tag) > 1 else 22.0
                p.drawText(
                    QRectF(cx - tw / 2.0, 4.0, tw, 16.0),
                    Qt.AlignmentFlag.AlignCenter,
                    tag,
                )

            # Current floor halo
            if is_cur:
                halo = QColor(t.primary)
                halo.setAlpha(68 if t.is_dark else 84)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(halo)
                p.drawEllipse(QPointF(cx, track_y), 11.0, 11.0)

            # Node circle / diamond (Boss = diamond)
            r = 6.2 if is_special or is_cur else 4.2
            if is_done or is_cur:
                fill = QColor(t.primary) if is_cur else QColor(t.toggle_on_start)
                if is_shop and is_done:
                    fill = shop_col
                elif is_boss and is_done:
                    fill = boss_col
                pen_col = fill
            else:
                fill = card_bg
                pen_col = tag_color if is_special else border_col

            p.setPen(QPen(pen_col, 1.8 if (is_special or is_cur) else 1.3))
            p.setBrush(fill)

            if is_boss:
                poly = QPolygonF(
                    [
                        QPointF(cx, track_y - r - 1.0),
                        QPointF(cx + r + 1.0, track_y),
                        QPointF(cx, track_y + r + 1.0),
                        QPointF(cx - r - 1.0, track_y),
                    ]
                )
                p.drawPolygon(poly)
            else:
                p.drawEllipse(QPointF(cx, track_y), r, r)

            # Floor index label below track
            show_num = is_special or is_cur or fl in (1, 10, 15, 20)
            if show_num:
                p.setFont(num_font)
                p.setPen(QColor(t.text) if is_cur else muted_col)
                p.drawText(
                    QRectF(cx - 14.0, track_y + 12.0, 28.0, 16.0),
                    Qt.AlignmentFlag.AlignCenter,
                    f"F{fl}",
                )

        p.end()


class LivePage(QWidget):
    """Real-time AutoTowerEX monitor wired to ``StateBridge`` via 250 ms ``QTimer``."""

    pause_requested = Signal()
    stop_requested = Signal()

    def __init__(
        self,
        state_bridge: StateBridge,
        engine: StandaloneMaaEngine | None = None,
        tokens: ThemeTokens = LIGHT_TOKENS,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._bridge = state_bridge
        self._engine = engine
        self._tokens = tokens
        self._active_filter = "all"
        self._last_logs_signature: tuple[int, str] = (-1, "")
        self._last_logs: list[dict[str, Any]] = []
        self._shadow_cards: list[QWidget] = []
        self._concerto_rows: list[tuple[QLabel, QWidget, QLabel]] = []
        self._filter_buttons: dict[str, QPushButton] = {}
        self._latest_snapshot: dict[str, Any] = {}

        self.setObjectName("PageViewport")
        self._build_ui()
        self.apply_theme(tokens)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(250)
        self._poll_timer.timeout.connect(self.poll_once)
        self._poll_timer.start()
        self.poll_once()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 6, 24, 20)
        root.setSpacing(14)

        # ==================== 1. Top Header + 20-Floor Stepper Card ====================
        top_card = QFrame(self)
        top_card.setObjectName("Card")
        self._shadow_cards.append(top_card)
        tc_lay = QVBoxLayout(top_card)
        tc_lay.setContentsMargins(18, 14, 18, 12)
        tc_lay.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setSpacing(10)

        self._run_badge = QLabel("待机", top_card)
        self._run_badge.setObjectName("BadgeMuted")
        self._run_badge.setFixedHeight(24)
        self._run_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hdr.addWidget(self._run_badge)

        self._phase_lbl = QLabel("等待开始", top_card)
        self._phase_lbl.setObjectName("SectionTitle")
        hdr.addWidget(self._phase_lbl)

        self._node_lbl = QLabel("", top_card)
        self._node_lbl.setObjectName("SmallMutedLabel")
        hdr.addWidget(self._node_lbl)

        hdr.addStretch(1)

        self._elapsed_lbl = QLabel("00:00", top_card)
        self._elapsed_lbl.setObjectName("TabularCount")
        hdr.addWidget(self._elapsed_lbl)

        self._pause_btn = QPushButton("暂停", top_card)
        self._pause_btn.setToolTip("暂停并保存断点")
        self._pause_btn.setObjectName("SecondaryButton")
        self._pause_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pause_btn.setFixedHeight(34)
        self._pause_btn.clicked.connect(self._on_pause_clicked)
        hdr.addWidget(self._pause_btn)

        self._stop_btn = QPushButton("停止", top_card)
        self._stop_btn.setObjectName("DangerButton")
        self._stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._stop_btn.setFixedHeight(34)
        self._stop_btn.clicked.connect(self._on_stop_clicked)
        hdr.addWidget(self._stop_btn)

        tc_lay.addLayout(hdr)

        self._stepper = FloorStepperWidget(self._tokens, top_card)
        tc_lay.addWidget(self._stepper)

        root.addWidget(top_card)

        # ==================== 2. Middle Row: 4 KPI Cards ====================
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(14)

        # KPI 1: 星币 / 刷新
        c1, l1 = self._make_kpi_card("星币 / 刷新")
        self._kpi_coins_val = QLabel("--", c1)
        self._kpi_coins_val.setObjectName("KpiValue")
        self._kpi_refresh_badge = QLabel("刷新 2/2", c1)
        self._kpi_refresh_badge.setObjectName("BadgeGold")
        self._kpi_refresh_badge.setFixedHeight(22)
        self._kpi_refresh_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        r1 = QHBoxLayout()
        r1.addWidget(self._kpi_coins_val)
        r1.addStretch(1)
        r1.addWidget(self._kpi_refresh_badge)
        l1.addLayout(r1)
        self._kpi_coins_sub = QLabel("商店 0 / 4", c1)
        self._kpi_coins_sub.setObjectName("SmallMutedLabel")
        l1.addWidget(self._kpi_coins_sub)
        kpi_row.addWidget(c1, 1)

        # KPI 2: 650 / 12F 状态
        c2, l2 = self._make_kpi_card("650 / 12F")
        r2 = QHBoxLayout()
        r2.setSpacing(6)
        self._kpi_650_badge = QLabel("650 未触发", c2)
        self._kpi_650_badge.setObjectName("BadgeMuted")
        self._kpi_650_badge.setFixedHeight(24)
        self._kpi_12f_badge = QLabel("12F 待检", c2)
        self._kpi_12f_badge.setObjectName("BadgeMuted")
        self._kpi_12f_badge.setFixedHeight(24)
        r2.addWidget(self._kpi_650_badge)
        r2.addWidget(self._kpi_12f_badge)
        r2.addStretch(1)
        l2.addLayout(r2)
        self._kpi_gate_sub = QLabel("完成 0 · 早退 0", c2)
        self._kpi_gate_sub.setObjectName("SmallMutedLabel")
        l2.addWidget(self._kpi_gate_sub)
        kpi_row.addWidget(c2, 1)

        # KPI 3: 核心进度 / +3 额度
        c3, l3 = self._make_kpi_card("核心进度 / +3 额度")
        self._kpi_core_val = QLabel("0 / 0", c3)
        self._kpi_core_val.setObjectName("KpiValue")
        self._kpi_plus3_badge = QLabel("+3 0/10", c3)
        self._kpi_plus3_badge.setObjectName("BadgeAccent")
        self._kpi_plus3_badge.setFixedHeight(22)
        self._kpi_plus3_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        r3 = QHBoxLayout()
        r3.addWidget(self._kpi_core_val)
        r3.addStretch(1)
        r3.addWidget(self._kpi_plus3_badge)
        l3.addLayout(r3)
        self._kpi_core_sub = QLabel("满级 0 · 强化+2 0/5", c3)
        self._kpi_core_sub.setObjectName("SmallMutedLabel")
        l3.addWidget(self._kpi_core_sub)
        kpi_row.addWidget(c3, 1)

        # KPI 4: 预估评级
        c4, l4 = self._make_kpi_card("预估评级")
        self._kpi_rank_val = QLabel("--", c4)
        self._kpi_rank_val.setObjectName("KpiValue")
        self._kpi_rank_badge = QLabel("待统计", c4)
        self._kpi_rank_badge.setObjectName("BadgeMuted")
        self._kpi_rank_badge.setFixedHeight(22)
        self._kpi_rank_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        r4 = QHBoxLayout()
        r4.addWidget(self._kpi_rank_val)
        r4.addStretch(1)
        r4.addWidget(self._kpi_rank_badge)
        l4.addLayout(r4)
        self._kpi_rank_sub = QLabel("彩评线 9,000 (Lv.31)", c4)
        self._kpi_rank_sub.setObjectName("SmallMutedLabel")
        l4.addWidget(self._kpi_rank_sub)
        kpi_row.addWidget(c4, 1)

        root.addLayout(kpi_row)

        # ==================== 3. Bottom Split: Concertos + Log Feed ====================
        bottom = QHBoxLayout()
        bottom.setSpacing(14)

        # Left (42%): 6 Concerto Live Progress Bars
        conc_card = QFrame(self)
        conc_card.setObjectName("Card")
        self._shadow_cards.append(conc_card)
        cc_lay = QVBoxLayout(conc_card)
        cc_lay.setContentsMargins(18, 15, 18, 14)
        cc_lay.setSpacing(10)

        cc_hdr = QHBoxLayout()
        cc_title = QLabel("协奏进度", conc_card)
        cc_title.setObjectName("CardTitle")
        cc_hdr.addWidget(cc_title)
        cc_hdr.addStretch(1)
        self._conc_total_badge = QLabel("总计 Lv.0", conc_card)
        self._conc_total_badge.setObjectName("BadgeGold")
        cc_hdr.addWidget(self._conc_total_badge)
        cc_lay.addLayout(cc_hdr)

        self._discs_lbl = QLabel("等待识别主秘纹", conc_card)
        self._discs_lbl.setObjectName("SmallMutedLabel")
        cc_lay.addWidget(self._discs_lbl)

        for idx in range(6):
            row = QHBoxLayout()
            row.setSpacing(10)
            name_lbl = QLabel(f"协奏组 {idx + 1}", conc_card)
            name_lbl.setFixedWidth(114)
            name_lbl.setStyleSheet("font-size: 12.5px; font-weight: 500;")
            row.addWidget(name_lbl)

            bar = _create_thin_progress_bar(conc_card)
            row.addWidget(bar, 1)

            lv_lbl = QLabel("Lv.0", conc_card)
            lv_lbl.setObjectName("TabularCount")
            lv_lbl.setFixedWidth(36)
            lv_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(lv_lbl)

            cc_lay.addLayout(row)
            self._concerto_rows.append((name_lbl, bar, lv_lbl))

        cc_lay.addStretch(1)

        self._notes_footer_lbl = QLabel("总音符 0 · 废音符 0 · 音符档位 T2", conc_card)
        self._notes_footer_lbl.setObjectName("SmallMutedLabel")
        cc_lay.addWidget(self._notes_footer_lbl)

        bottom.addWidget(conc_card, 42)

        # Right (58%): Structured Chinese Decision Log Feed
        log_card = QFrame(self)
        log_card.setObjectName("Card")
        self._shadow_cards.append(log_card)
        lc_lay = QVBoxLayout(log_card)
        lc_lay.setContentsMargins(18, 15, 18, 14)
        lc_lay.setSpacing(10)

        lc_hdr = QHBoxLayout()
        lc_hdr.setSpacing(6)
        lc_title = QLabel("运行日志", log_card)
        lc_title.setObjectName("CardTitle")
        lc_hdr.addWidget(lc_title)
        lc_hdr.addStretch(1)

        for fkey, flabel in LOG_FILTERS:
            btn = QPushButton(flabel, log_card)
            btn.setObjectName("ChipButton")
            btn.setCheckable(True)
            btn.setChecked(fkey == "all")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, k=fkey: self._set_log_filter(k))
            lc_hdr.addWidget(btn)
            self._filter_buttons[fkey] = btn

        clear_btn = QPushButton("清空", log_card)
        clear_btn.setObjectName("GhostButton")
        clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_btn.clicked.connect(self._on_clear_logs)
        lc_hdr.addWidget(clear_btn)
        lc_lay.addLayout(lc_hdr)

        self._log_view = QTextBrowser(log_card)
        self._log_view.setObjectName("LogViewer")
        self._log_view.setOpenExternalLinks(False)
        self._log_view.setReadOnly(True)
        lc_lay.addWidget(self._log_view, 1)

        bottom.addWidget(log_card, 58)
        root.addLayout(bottom, 1)

    def _make_kpi_card(self, title: str) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame(self)
        card.setObjectName("Card")
        self._shadow_cards.append(card)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 13, 16, 13)
        lay.setSpacing(6)
        lbl = QLabel(title, card)
        lbl.setObjectName("KpiLabel")
        lay.addWidget(lbl)
        return card, lay

    def stop_polling(self) -> None:
        if self._poll_timer.isActive():
            self._poll_timer.stop()

    def poll_once(self) -> None:
        try:
            snap = self._bridge.get_live_snapshot(log_limit=120)
        except Exception:
            return
        self.apply_snapshot(snap)

    def apply_snapshot(self, snap: dict[str, Any]) -> None:
        """Render a ``StateBridge.get_live_snapshot()`` payload onto the dashboard."""
        self._latest_snapshot = snap
        running = bool(snap.get("running"))
        stopping = bool(snap.get("stopping"))
        phase = str(snap.get("phase") or "idle")
        node = str(snap.get("current_node") or "")
        floor_label = str(snap.get("floor") or "-")
        floor_num = int(snap.get("floor_num") or 0)
        elapsed = float(snap.get("elapsed_sec") or 0.0)

        # Header status
        if stopping:
            self._set_badge(self._run_badge, "正在停止", "BadgeGold")
        elif running:
            self._set_badge(self._run_badge, f"运行中 · {floor_label}", "BadgeSuccess")
        elif phase == "error" or snap.get("last_error"):
            self._set_badge(self._run_badge, "异常中止", "BadgeDanger")
        else:
            self._set_badge(self._run_badge, "待机", "BadgeMuted")

        self._phase_lbl.setText(PHASE_LABELS.get(phase, phase))
        self._node_lbl.setText(f"节点：{node}" if node else "")
        mins = int(elapsed) // 60
        secs = int(elapsed) % 60
        self._elapsed_lbl.setText(f"{mins:02d}:{secs:02d}")

        self._pause_btn.setEnabled(running and not stopping)
        self._stop_btn.setEnabled(running and not stopping)
        self._stepper.set_floor(floor_num, running=running)

        # KPI 1: Coins & Refreshes
        coins = snap.get("coins")
        self._kpi_coins_val.setText(f"{int(coins):,}" if isinstance(coins, int) and coins >= 0 else "--")
        ref_left = int(snap.get("refresh_left", 2) or 0)
        self._set_badge(self._kpi_refresh_badge, f"刷新 {ref_left}/2", "BadgeGold" if ref_left > 0 else "BadgeMuted")
        visits = int(snap.get("shop_visits", 0) or 0)
        stage = str(snap.get("shop_stage") or "idle")
        stage_cn = "店内采购" if stage == "in_shop" else ("准备上楼" if stage == "pending_exit" else "探图中")
        self._kpi_coins_sub.setText(f"商店 {visits} / 4 · {stage_cn}")

        # KPI 2: 650 Gamble / 12F Check
        g650 = snap.get("gamble_650") or {}
        g_status = str(g650.get("status") or "idle")
        if g_status == "won":
            self._set_badge(self._kpi_650_badge, "650 中奖 ✓", "BadgeSuccess")
        elif g_status == "lost":
            self._set_badge(self._kpi_650_badge, "650 赌空 ✕", "BadgeDanger")
        elif g_status == "pending":
            self._set_badge(self._kpi_650_badge, "650 押注中", "BadgeGold")
        else:
            self._set_badge(self._kpi_650_badge, "650 未触发", "BadgeMuted")

        f12 = snap.get("f12_status") or {}
        if f12.get("evaluated"):
            if f12.get("passed"):
                self._set_badge(self._kpi_12f_badge, "12F 通过", "BadgeSuccess")
            else:
                self._set_badge(self._kpi_12f_badge, "12F 未过", "BadgeDanger")
            self._kpi_12f_badge.setToolTip(str(f12.get("reason") or ""))
        else:
            self._set_badge(self._kpi_12f_badge, "12F 待检", "BadgeMuted")
            self._kpi_12f_badge.setToolTip("")

        counters = snap.get("counters") or {}
        decomp_cnt = int(counters.get("decomposed_runs", 0) or 0)
        decomp_tail = f" · 销毁 {decomp_cnt}" if decomp_cnt > 0 else ""
        self._kpi_gate_sub.setText(
            f"本次：完成 {int(counters.get('completed_runs', 0))}{decomp_tail} · 早退 {int(counters.get('aborted_runs', 0))}"
        )

        # KPI 3: Core Progress & +3 Quota
        cp = snap.get("core_progress") or {}
        total_t = int(cp.get("total_targets", 0) or 0)
        opened = int(cp.get("opened", 0) or 0)
        maxed = int(cp.get("maxed", 0) or 0)
        missing = int(cp.get("missing_levels", 0) or 0)
        self._kpi_core_val.setText(f"{opened} / {total_t}" if total_t > 0 else "0 / 0")
        p3_used = int(snap.get("plus3_used", 0) or 0)
        p3_cap = int(snap.get("plus3_cap", 10) or 10)
        enh = int(snap.get("enhance_plus2_count", 0) or 0)
        enh_cap = int(snap.get("enhance_plus2_cap", 5) or 5)
        self._set_badge(self._kpi_plus3_badge, f"+3 {p3_used}/{p3_cap}", "BadgeAccent" if p3_used < p3_cap else "BadgeGold")
        self._kpi_core_sub.setText(f"满级 {maxed} · 缺 {missing} 级 · 强化+2 {enh}/{enh_cap}")

        # KPI 4: Estimated Build Rank
        notes_info = snap.get("notes") or {}
        note_counts = notes_info.get("counts") or {}
        conc = snap.get("concertos") or {}
        h_total = int(conc.get("total_levels", 0) or 0)
        by_tk = cp.get("by_trekker") or {}
        reg_lvs = 0
        for tk_row in by_tk.values():
            for pot in tk_row.get("potentials") or []:
                reg_lvs += max(0, int(pot.get("level", 0) or 0))
        pink_est = 6 if floor_num >= 13 else (4 if floor_num >= 6 else (2 if floor_num >= 1 else 0))

        if note_counts or h_total > 0 or reg_lvs > 0:
            est_score = compute_build_score(note_counts, h_total, reg_lvs, pink_est)
            rank_lv, atk_bonus = lookup_build_rank(est_score)
            self._kpi_rank_val.setText(f"Lv.{rank_lv}")
            if est_score >= RAINBOW_CLIFF_SCORE:
                self._set_badge(self._kpi_rank_badge, f"{est_score:,} 彩评", "BadgeGold")
            elif est_score >= LV25_CLIFF_SCORE:
                self._set_badge(self._kpi_rank_badge, f"{est_score:,} 达标", "BadgeSuccess")
            elif est_score >= AUTO_LOCK_SCORE:
                self._set_badge(self._kpi_rank_badge, f"{est_score:,} 锁档", "BadgeAccent")
            else:
                self._set_badge(self._kpi_rank_badge, f"{est_score:,} 分", "BadgeMuted")
            self._kpi_rank_sub.setText(f"预估攻击加成 +{atk_bonus:,} · 彩评线 9,000")
        else:
            self._kpi_rank_val.setText("--")
            self._set_badge(self._kpi_rank_badge, "待统计", "BadgeMuted")
            self._kpi_rank_sub.setText("彩评线 9,000 (Lv.31)")

        # Bottom Left: 6 Concerto Progress Bars
        discs = conc.get("discs") or []
        if discs:
            self._discs_lbl.setText("主位秘纹：" + " / ".join(str(d) for d in discs[:3]))
        else:
            self._discs_lbl.setText("等待识别主秘纹")

        self._conc_total_badge.setText(f"总计 Lv.{h_total}")
        levels = conc.get("levels") or []
        palette = NOTE_BAR_PALETTE_DARK if self._tokens.is_dark else NOTE_BAR_PALETTE_LIGHT
        for idx, (name_lbl, bar, lv_lbl) in enumerate(self._concerto_rows):
            if idx < len(levels):
                item = levels[idx]
                raw_nm = str(item.get("name") or f"协奏组 {idx + 1}")
                w = int(item.get("weight", 1) if item.get("weight") is not None else 1)
                nm = f"★ {raw_nm}" if w >= 4 else (f"↓ {raw_nm}" if w == -2 else raw_nm)
                lv = max(0, min(5, int(item.get("level", 0) or 0)))
            else:
                nm = f"协奏组 {idx + 1}"
                lv = 0
            name_lbl.setText(nm)
            name_lbl.setToolTip(nm)
            lv_lbl.setText(f"Lv.{lv}")
            _set_bar_value_and_color(bar, lv, 5, palette[idx % len(palette)])

        total_notes = int(notes_info.get("total", 0) or 0)
        junk_notes = int(notes_info.get("junk_count", 0) or 0)
        tier = int(notes_info.get("tier", 2) or 2)
        self._notes_footer_lbl.setText(f"总音符 {total_notes} · 废音符 {junk_notes} · 音符档位 T{tier}")

        # Bottom Right: Filtered Log Feed (diff-checked to avoid flicker)
        logs = snap.get("recent_logs") or []
        sig = (len(logs), str(logs[-1].get("ts", "") + logs[-1].get("message", "")) if logs else "")
        if sig != self._last_logs_signature:
            self._last_logs_signature = sig
            self._last_logs = list(logs)
            self._render_logs()

    def _matches_filter(self, entry: dict[str, Any]) -> bool:
        if self._active_filter == "all":
            return True
        msg = str(entry.get("message") or "")
        node = str(entry.get("node") or "")
        lvl = str(entry.get("level") or "info").lower()
        combined = f"{node} {msg}"
        if self._active_filter == "alert":
            return lvl in ("warning", "error", "critical") or any(k in combined for k in ("早退", "熔断", "失败", "异常", "错误"))
        if self._active_filter == "shop":
            return any(k in combined for k in ("商店", "购买", "刷新", "强化", "音符包", "饮料", "星币"))
        if self._active_filter == "potential":
            return any(k in combined for k in ("潜能", "核心", "三选一", "+3", "T0", "粉核", "替补"))
        if self._active_filter == "decision":
            return any(k in combined for k in ("决策", "650", "12F", "体检", "选择", "协奏", "策略", "续行"))
        return True

    def _render_logs(self) -> None:
        t = self._tokens
        filtered = [row for row in self._last_logs if self._matches_filter(row)]
        if not filtered:
            empty_msg = (
                "暂无日志，在「出征台」点击「开始爬塔」后会显示实时运行记录。"
                if not self._last_logs
                else "当前筛选分类下暂无日志记录。"
            )
            self._log_view.setHtml(
                f"<div style='color:{t.text_muted}; padding:14px 6px; line-height:1.7;'>{html.escape(empty_msg)}</div>"
            )
            return

        lines: list[str] = []
        for row in filtered[-100:]:
            ts = html.escape(str(row.get("ts") or ""))
            lvl = str(row.get("level") or "info").lower()
            msg = html.escape(str(row.get("message") or ""))
            if lvl in ("error", "critical"):
                badge_col = t.danger
                tag = "ERR"
            elif lvl == "warning":
                badge_col = t.gold
                tag = "WRN"
            else:
                badge_col = t.accent if t.is_dark else "#3B82F6"
                tag = "LOG"
            lines.append(
                f"<div style='margin-bottom:4px; line-height:1.5;'>"
                f"<span style='color:{t.text_muted};'>[{ts}]</span> "
                f"<span style='color:{badge_col}; font-weight:600;'>{tag}</span> "
                f"<span style='color:{t.text};'>{msg}</span>"
                f"</div>"
            )
        self._log_view.setHtml("".join(lines))
        sb = self._log_view.verticalScrollBar()
        if sb is not None:
            sb.setValue(sb.maximum())

    def _set_log_filter(self, key: str) -> None:
        self._active_filter = key
        for k, btn in self._filter_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(k == key)
            btn.blockSignals(False)
        self._render_logs()

    def _on_clear_logs(self) -> None:
        self._bridge.clear_logs()
        self._last_logs_signature = (-1, "")
        self._last_logs = []
        self._render_logs()

    def _on_pause_clicked(self) -> None:
        self._bridge.append_log("info", "已请求暂停，等待当前步骤结束并保存断点。", logger_name="gui.live_page")
        self.pause_requested.emit()
        if self._engine is not None:
            self._engine.stop(wait_timeout=0.1)

    def _on_stop_clicked(self) -> None:
        self._bridge.append_log("warning", "用户请求停止当前爬塔任务。", logger_name="gui.live_page")
        self.stop_requested.emit()
        if self._engine is not None:
            self._engine.stop(wait_timeout=0.1)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        for card in self._shadow_cards:
            apply_card_shadow(card, tokens, subtle=True)
        self._stepper.apply_theme(tokens)
        for _, bar, _ in self._concerto_rows:
            if hasattr(bar, "apply_theme"):
                bar.apply_theme(tokens)  # type: ignore[attr-defined]
        if self._latest_snapshot:
            self.apply_snapshot(self._latest_snapshot)
        else:
            self._render_logs()

    @staticmethod
    def _set_badge(label: QLabel, text: str, obj_name: str) -> None:
        label.setText(text)
        if label.objectName() != obj_name:
            label.setObjectName(obj_name)
            style = label.style()
            if style is not None:
                style.unpolish(label)
                style.polish(label)
        label.update()
