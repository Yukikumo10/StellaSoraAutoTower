"""通用高速三卡潜能选牌处理器（宽幅 OCR + 物理不变量兜底 + 决策快照）与识别器。"""

from __future__ import annotations

import re
import time

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_recognition import CustomRecognition

from custom.climb_tower.climb_tower_potential.context import Potential, PotentialContext
from custom.climb_tower.climb_tower_potential.handler_json import AssistantPriorityHandler
from custom.climb_tower.climb_tower_potential.interactor import PotentialInteractor
from custom.climb_tower.climb_tower_potential.korean_level import KoreanPotentialInteractor
from custom.climb_tower.climb_tower_potential.main import ChoosePotentialRecognition
from custom.climb_tower.climb_tower_potential.state import State

from . import facade_attr, get_u650_logger
from .abort import _evaluate_650_from_coins_u650
from .ceiling_core import (
    build_ledger_from_runtime_state,
    build_screen_offers,
    update_enhance_streak_from_screen,
    update_observed_pity_from_screen,
)
from .potential import (
    _Donor,
    _Offer,
    _Pick,
    _PotentialDecision,
    _PotentialInventory,
    _SealCandidate,
    _donor_edit_gain,
)
from .progress import (
    _donor_inventory_reliable,
    _effective_donor_enabled,
    _hypercarry_progress,
    _normalize_owned_potentials,
    _potential_edit_inventory,
    _potential_identity,
)
from .screen import _ocr_region, _parse_refresh_cost_ocr, capture, click_box_center, read_wallet_coins
from .state import SHOP_POTENTIAL_SOURCES, Universal650State

logger = get_u650_logger()

class Universal650PriorityHandler(AssistantPriorityHandler):
    """通用高速选牌器：单次宽幅 3 卡 OCR + 10 次 +3 保护 + 5 次强化 +2 防雷排序 + 禁抓过滤."""

    def __init__(self, screen, data):
        super().__init__(screen, data)
        self._cached_select_boxes: list[list[int]] | None = getattr(screen, "_u650_cached_select_boxes", None)
        self._prev_roll_sig: tuple[tuple[str, int, int], ...] | None = None
        self._screen_inventory: _PotentialInventory | None = None
        self._last_pity_roll: int = -1

    def choose_potential(self):
        if Universal650State.enable_ceiling_core:
            return self._ceiling_choose_card(allow_refresh=True)
        # 本体在同一调用内先筛优先表再查询 best_potential。
        self._screen_inventory = facade_attr("_potential_edit_inventory", _potential_edit_inventory)()
        try:
            return super().choose_potential()
        finally:
            self._screen_inventory = None

    def wait_for_item_list_gone(self):
        if self.data.params.potential_source in ("drink", "specified_drink", "enhance"):
            return
        for _ in range(16):
            if self.screen.check_item_list_visibility():
                time.sleep(0.25)
                self.screen.screenshot()
                continue
            break

    def initialize_potentials(self):
        if self._cached_select_boxes:
            potential_layouts = self.data.params.potential_layouts[self.data.potential_count]
            potentials = [Potential(potential_layouts[i]) for i in range(self.data.potential_count)]
            hit_x = self._cached_select_boxes[0][0]
            matched = next((i for i, (lo, hi) in enumerate(self.data.x_bounds) if lo <= hit_x <= hi), 0)
            self.data.selected_potential_index = matched
            self._cached_select_boxes = None
            for i, p in enumerate(potentials):
                p.index = i
                p.rarity = self.data.potential_rarities[i]
                if i == matched:
                    p.selected = True
                if p.core:
                    p.old_level = 0
                    p.new_level = 1
            self.data.potentials = potentials
            return
        super().initialize_potentials()

    def _fast_parse_3card_band(self) -> tuple[list[str], list[tuple[int, int]]]:
        names = ["", "", ""]
        levels: list[tuple[int, int]] = [(-1, -1), (-1, -1), (-1, -1)]
        hits = _ocr_region(self.screen.context, self.screen.image, roi=[175, 350, 935, 115], threshold=0.55)
        if not hits:
            return names, levels
        x_bounds = self.data.x_bounds
        sel_idx = self.data.selected_potential_index
        name_chunks: list[list[tuple[int, int, str]]] = [[], [], []]
        level_chunks: list[list[tuple[int, int, str]]] = [[], [], []]
        for hit in hits:
            txt = (hit.text or "").strip()
            if not txt:
                continue
            bx, by, bw, bh = hit.box
            cx, cy = bx + bw / 2.0, by + bh / 2.0
            card_idx = next((i for i, (lo, hi) in enumerate(x_bounds) if lo <= cx <= hi), -1)
            if card_idx < 0 or card_idx >= 3:
                continue
            if self.data.core_potential:
                y_min, y_max = (362.0, 428.0) if card_idx == sel_idx else (398.0, 463.0)
                if y_min <= cy <= y_max:
                    name_chunks[card_idx].append((by, bx, txt))
            else:
                if card_idx == sel_idx:
                    n_lo, n_hi, l_lo, l_hi = 352.0, 394.0, 394.0, 427.0
                else:
                    n_lo, n_hi, l_lo, l_hi = 388.0, 429.0, 429.0, 462.0
                if (
                    n_lo <= cy <= n_hi
                    and not txt.startswith(("等级", "等級", "レベル"))
                    and not re.match(r"^[lL][vV]\.?\s*\d", txt)
                ):
                    name_chunks[card_idx].append((by, bx, txt))
                elif l_lo < cy <= l_hi:
                    level_chunks[card_idx].append((by, bx, txt))
        for i in range(3):
            if name_chunks[i]:
                name_chunks[i].sort(key=lambda t: (t[0], t[1]))
                top_y = name_chunks[i][0][0]
                names[i] = "".join(t[2] for t in name_chunks[i] if t[0] <= top_y + 20).strip()
            if not self.data.core_potential and level_chunks[i]:
                level_chunks[i].sort(key=lambda t: (t[0], t[1]))
                top_lv_y = level_chunks[i][0][0]
                raw_lv = "".join(t[2] for t in level_chunks[i] if t[0] <= top_lv_y + 14)
                digits = re.sub(r"\D", "", re.sub(r"\+\d", "", raw_lv))
                if len(digits) == 1:
                    levels[i] = (0, int(digits[0]))
                elif len(digits) >= 2:
                    levels[i] = (int(digits[0]), int(digits[1]))
        return names, levels

    def read_potentials_info(self):
        self.data.parsed_priority_list = self._parse_priority_raw_list(
            self.data.params.priority_list, State.owned_potentials
        )
        # 国际服(英文多行断词)与韩服(专用 KoreanPotentialInteractor)直接走原生逐卡识别，避免宽幅单行截断
        if (
            Universal650State.lang in ("en", "kr")
            or self.data.potential_count != 3
            or self.screen is None
            or getattr(self.screen, "image", None) is None
        ):
            self._update_names()
            self._update_levels()
            return
        names, levels = self._fast_parse_3card_band()
        if self._prev_roll_sig is not None:
            cur_sig = tuple(
                (names[i], 0 if self.data.core_potential else levels[i][0], 1 if self.data.core_potential else levels[i][1])
                for i in range(3)
            )
            if cur_sig == self._prev_roll_sig and any(names):
                time.sleep(0.25)
                self.screen.screenshot()
                names, levels = self._fast_parse_3card_band()
            self._prev_roll_sig = None

        base_name_rois = self.data.core_potential_name_rois if self.data.core_potential else self.data.general_potential_name_rois
        adj_name_rois = self._get_adjusted_rois(base_name_rois)
        adj_level_rois = None if self.data.core_potential else self._get_adjusted_rois(self.data.general_potential_level_rois)
        max_fast_len = 14 if Universal650State.lang == "jp" else 8
        for i in range(3):
            if 2 <= len(names[i]) <= max_fast_len:
                self.data.potentials[i].name = names[i]
            else:
                self.data.potentials[i].name = self.screen.get_potential_name(adj_name_rois[i])
            if not self.data.core_potential:
                old_lv, new_lv = levels[i]
                span = new_lv - old_lv
                valid_lv = (
                    (old_lv == 0 and 1 <= new_lv <= 3 and self.data.params.potential_source != "enhance")
                    or (1 <= old_lv < new_lv <= 6 and 1 <= span <= 2)
                )
                if valid_lv and old_lv > 0 and self.data.params.potential_source != "enhance":
                    nm = self.data.potentials[i].name
                    if nm and any(AssistantPriorityHandler._match_potential_name(nm, c) for c in Universal650State.all_core_target_names):
                        if State.owned_potentials.find_level(nm, mode="CONTAINS") == 0:
                            valid_lv = False
                if valid_lv:
                    self.data.potentials[i].old_level, self.data.potentials[i].new_level = old_lv, new_lv
                else:
                    self.data.potentials[i].old_level, self.data.potentials[i].new_level = self.screen.get_potential_level(adj_level_rois[i])

    def refresh(self) -> bool:
        reserved = max(0, int(getattr(self.data.params, "reserved_coin", 0)))
        if (
            self.data.refresh_cost > 0
            and 0 <= self.data.current_coin < self.data.refresh_cost + reserved
        ):
            logger.warning(
                f"[通用650] 潜能刷新前复核余额不足（当前={self.data.current_coin}币 < 刷新费={self.data.refresh_cost}+保留={reserved}），放弃本次刷新"
            )
            self.data.refresh_cost = -1
            return False

        self._prev_roll_sig = tuple((p.name, p.old_level, p.new_level) for p in self.data.potentials)
        Universal650State.trace_add(
            "pot_refresh",
            {
                "src": getattr(self.data.params, "potential_source", ""),
                "cnt": int(getattr(self.data, "refresh_count", 0)) + 1,
                "coin": int(getattr(self.data, "current_coin", -1)),
                "offers": [f"{p.name}:{p.old_level}->{p.new_level}" for p in self.data.potentials],
            },
        )
        btn = self.screen.context.run_recognition("星塔_节点_选择潜能_识别刷新按钮_agent", self.screen.image)
        coin_before = self.data.current_coin
        if not (btn and btn.hit and btn.best_result):
            refreshed = super().refresh()
            if refreshed and 0 <= self.data.current_coin < coin_before:
                spent = coin_before - self.data.current_coin
                if spent > 0 and spent != self.data.refresh_cost:
                    logger.info(f"[通用650] 校准潜能刷新花费: OCR={self.data.refresh_cost} -> 实付={spent}币")
                    self.data.refresh_cost = spent
                self._log_paid_potential_refresh(spent)
            return refreshed
        click_box_center(self.screen.context, btn.best_result.box)
        time.sleep(0.22)
        new_coin = -1
        for _ in range(45):
            if self.screen.context.tasker.stopping:
                return False
            self.screen.screenshot()
            if new_coin < 0:
                coin = self.screen.get_current_coin()
                if 0 <= coin < self.data.current_coin:
                    new_coin = coin
                    time.sleep(0.36)
                    self.screen.screenshot()
            if new_coin >= 0:
                boxes = self.screen.get_select_button()
                if boxes:
                    self._cached_select_boxes = boxes
                    self.data.current_coin = new_coin
                    self.data.refresh_count += 1
                    spent = coin_before - new_coin
                    if spent > 0 and spent != self.data.refresh_cost:
                        logger.info(f"[通用650] 校准潜能刷新花费: OCR={self.data.refresh_cost} -> 实付={spent}币")
                        self.data.refresh_cost = spent
                    self._log_paid_potential_refresh(spent)
                    return True
            time.sleep(0.12)
        return False

    def _log_paid_potential_refresh(self, spent: int):
        plus3 = [p.name for p in self.data.potentials if (p.old_level, p.new_level) == (0, 3)]
        logger.info(f"[通用650] 选牌刷新实付={spent}币，已刷{self.data.refresh_count}次，刷掉开卡+3={plus3}")

    def pick(self, potential) -> bool:
        if potential.selected:
            return True
        ok = self.screen.click_potential(potential.box)
        if ok:
            time.sleep(0.10)
        return ok

    @staticmethod
    def _count_below(targets, level: int) -> int:
        """原生优先表兼容角色精确命中和名称包含匹配。"""
        find = State.owned_potentials.find_level
        return sum(
            find(name, mode="EXACT", trekker_name=role) < level and find(name, mode="CONTAINS") < level
            for role, names in targets.items() for name in names
        )

    @staticmethod
    def _matches_any(name, names) -> bool:
        return bool(name) and any(AssistantPriorityHandler._match_potential_name(name, n) for n in names)

    @classmethod
    def _is_optional_potential(cls, name: str | None) -> bool:
        return cls._matches_any(name, Universal650State.optional_names)

    @classmethod
    def _current_optional_total_levels(cls) -> int:
        """统计当前全队替补总级数（含 Lv.1+♥ 保机制卡超出 1 级的多余改档级，防重复刷溢出 5 点改档上限）."""
        total = 0
        for p in State.owned_potentials:
            if p.core or p.level <= 0 or not p.trekker.name:
                continue
            if cls._is_optional_potential(p.name):
                total += int(p.level)
            elif cls._matches_any(p.name, Universal650State.all_lv1_must_names):
                total += max(0, int(p.level) - 1)
        return total

    def _exceeds_optional_level_cap(self, potential) -> bool:
        """动态容量逐张保留首级，仅按可转增量放行。旧配置沿用全队六级上限。"""
        st = Universal650State
        if (self.data.core_potential or self.data.params.potential_source == "enhance"
                or not self._is_optional_potential(potential.name)
                or not self._count_below(st.trekker_core_targets, 6)):
            return False
        if st.shop_visits >= 3 and _effective_donor_enabled():
            inventory = self._screen_inventory or facade_attr("_potential_edit_inventory", _potential_edit_inventory)()
            return inventory.donor_gain(potential.old_level, potential.new_level) <= 0
        return self._current_optional_total_levels() + max(0, potential.level_span) > st.optional_total_level_cap

    def _should_protect_plus3_quota(self, pot_name: str, potential) -> bool:
        """这里只筛选原生优先表，备选仍进入同屏收益比较。"""
        st = Universal650State
        left = 10 - st.new_plus3_count
        if (self.data.core_potential or self.data.params.potential_source == "enhance"
                or potential.old_level or potential.level_span < 3 or left <= 0):
            return False
        missing = self._count_below(st.trekker_core_targets, 1)
        if missing and self._is_optional_potential(pot_name):
            reason = "基线留给未开六级核心"
        elif missing and self._matches_any(pot_name, st.all_lv1_must_names):
            # 必开机制卡迟早占一格；当改档池还能吃满 2 级且非偏主控主控缺核期时，直接放行 0->3 白嫖 2 点可转等级。
            if _donor_inventory_reliable():
                inv = self._screen_inventory or facade_attr("_potential_edit_inventory", _potential_edit_inventory)()
                protected = st.hypercarry_full_mode and inv.missing_for(st.main_trekker) > 0
                if not protected and inv.donor_gain(0, 3) >= 2:
                    return False
            reason = "机制卡留待低跨度开卡"
        else:
            return False
        st.plus3_rejection_reasons.add(reason)
        logger.info(f"[通用650] +3 优先表初筛：{pot_name}，{reason}，未开核心{missing}张")
        return True

    @classmethod
    def _should_lock_missing_core_lv1(cls, trekker: str | None, pot_name: str, source: str) -> bool:
        st = Universal650State
        targets = st.trekker_core_targets.get(trekker, ())
        if not trekker or not cls._matches_any(pot_name, targets):
            return False
        if st.shop_visits >= 3:
            return True
        main = trekker == st.main_trekker
        if main and st.hypercarry_full_mode and st.hc_enable_lock_7th:
            hp = _hypercarry_progress()
            if hp.reliable and hp.regular >= 6 and cls._matches_any(pot_name, hp.missing_names):
                return True
        levels = [State.owned_potentials.find_level(c, mode="EXACT", trekker_name=trekker) for c in targets]
        opened = sum(lv >= 1 for lv in levels)
        maxed = sum(lv >= 6 for lv in levels)
        if main and source == "specified_drink" and (opened >= 3 or maxed >= 2):
            return True
        if st.shop_visits < 2 or opened < len(targets) - 1:
            return False
        return maxed >= max(1, len(targets) - 2)

    def _is_trekker_restricted_draw(self) -> bool:
        """判断本次潜能抽取是否锁定单一角色（限定援护/限定主控/定向特饮/强化均不可通过刷新切换角色）."""
        src = (getattr(self.data.params, "potential_source", "") or "").lower()
        if src in ("enhance", "specified_drink") or "support" in src or "main" in src:
            return True
        if src == "drink" or getattr(self.data, "level_upped", False):
            return False
        scopes = set(getattr(self.data, "potential_scopes", []) or [])
        return bool(scopes & {"main", "support"})

    def _refresh_budget(self) -> int | None:
        """本次刷新后可支配的金币。先检查价格，本体按刷新费整除计算次数。"""
        cost = getattr(self.data, "refresh_cost", -1)
        coin = getattr(self.data, "current_coin", -1)
        reserve = getattr(self.data.params, "reserved_coin", 0)
        if cost <= 0 or coin < 0 or reserve < 0 or not self.data.refreshable:
            return None
        return coin - cost - reserve

    def _can_hypercarry_hunt_refresh(self) -> bool:
        if self.data.core_potential or self._is_trekker_restricted_draw() or self.data.refresh_count:
            return False
        budget = self._refresh_budget()
        return budget is not None and budget >= 0

    def _can_search_once_for_core(self) -> bool:
        if getattr(self.data, "refresh_count", 0) != 0:
            return False
        budget = self._refresh_budget()
        if budget is None:
            return False
        shop = Universal650State.donor_shop_context
        if shop is not None:
            if getattr(shop, "refresh_remaining", 0) <= 0 or shop.refresh_cost < 0:
                return False
            budget -= shop.refresh_threshold
        return budget >= 0

    def _is_entry_valid(self, entry: dict, potential) -> bool:
        if any(bad in (potential.name or "") for bad in Universal650State.forbidden_names):
            return False
        if self._exceeds_optional_level_cap(potential):
            return False
        if self._should_protect_plus3_quota(potential.name, potential):
            return False
        if super()._is_entry_valid(entry, potential):
            return True
        if (
            not self.data.core_potential
            and self.data.params.potential_source != "enhance"
            and potential.old_level == 0
            and potential.level_span == 1
            and entry["max_level"] == 1
            and entry["level_span"] >= 2
            and entry["refresh"] == 0
            and self._should_lock_missing_core_lv1(entry.get("trekker"), potential.name, self.data.params.potential_source)
        ):
            logger.info(f"[通用650] 后期/残核保护触发：直接锁定缺失Lv.6核心「{potential.name}」(0->1)")
            return True
        return False

    def _read_offer(self, index, p, inventory, hp, can_defer) -> _Offer:
        st = Universal650State
        role = getattr(getattr(p, "trekker", None), "name", "") or ""
        name = p.name or ""
        # 原生排名可能来自同名规则。供体与补开的角色必须能从名册独立确定。
        identity = _potential_identity(name, "", False)[:2]
        owner, canonical = identity
        main = st.main_trekker
        forbidden = any(bad in name for bad in st.forbidden_names)
        opening = ((p.old_level, p.new_level) == (0, 1) and not forbidden
                   and inventory.unopened.get(identity) == 6
                   and inventory.free_slots(owner, main) > 0
                   and self._role_in_scope(owner))
        if st.hypercarry_full_mode and owner != main and inventory.missing_for(main):
            opening = False
        defer = opening and can_defer and not p.in_preset

        def matches(names):
            return self._matches_any(name, names)

        direct_key = _potential_identity(name, role, False)[:2] if role else identity
        direct = p.old_level > 0 and direct_key in inventory.gaps
        frees = (p.new_level == 6 and inventory.missing_for(direct_key[0]) > 0
                 and inventory.free_slots(direct_key[0], main) <= 0)
        must = matches(st.all_lv1_must_names)
        return _Offer(
            index=index, role=role, old=p.old_level, new=p.new_level, span=p.level_span,
            rank=p.rank, sub_rank=p.sub_rank, in_preset=p.in_preset, in_owned=p.in_owned,
            optional=self._is_optional_potential(name), target=must or matches(st.all_core_target_names),
            must=must, lv6=name in st.trekker_core_targets.get(role, ()),
            main_target=role == main and matches(st.trekker_core_targets.get(main, ())),
            secondary=st.has_lv6_tier_split and not matches(st.t0_core_targets.get(role or owner, ())),
            missing_main=bool(hp and role == main and not p.old_level and matches(hp.missing_names)),
            forbidden=forbidden, identity=identity, opens_lv6=opening, defer_opening=defer,
            direct_gain=min(p.level_span, inventory.direct_room) if direct else 0,
            frees_slot=frees and direct,
        )

    def _role_in_scope(self, role: str) -> bool:
        if self.data.params.potential_source != "default" or not self._is_trekker_restricted_draw():
            return True
        return ("main" in self.data.potential_scopes) == (role == Universal650State.main_trekker)

    def _read_donors(self, offers, inventory):
        st = Universal650State
        priorities = {
            (t["name"], name): rank for t in st.decoded_preset.get("trekkers", ())
            for name, rank in t["optionals"] if not any(bad in name for bad in st.forbidden_names)
        }
        lv1_must_keys = {
            (tk, name) for tk, names in st.trekker_lv1_must_targets.items()
            for name in names if not any(bad in name for bad in st.forbidden_names)
        }
        for p in offers:
            if p.forbidden or not 0 <= p.old < p.new <= 6:
                continue
            is_opt = p.identity in priorities
            is_owned_lv1_must = p.old >= 1 and p.identity in lv1_must_keys
            if not is_opt and not is_owned_lv1_must:
                continue
            if p.old != inventory.levels.get(p.identity, 0):
                continue
            if not p.old and p.new > 3:
                continue
            if self.data.params.potential_source == "enhance" and (not p.old or p.span > 2):
                continue
            role, _ = p.identity
            if not self._role_in_scope(role):
                continue
            missing = inventory.missing_for(role)
            yield _Donor(
                card=p, gain=inventory.donor_gain(p.old, p.new),
                priority=priorities[p.identity] if is_opt else 0,
                pending=sum(tk == role for tk, _ in inventory.gaps), missing=missing,
                slot_blocked=not p.old and inventory.free_slots(role, st.main_trekker) <= missing,
                legacy_cap=(
                    not st.donor_effective_cap
                    and is_opt
                    and self._exceeds_optional_level_cap(self.data.potentials[p.index])
                ),
            )

    def _read_seal_candidates(self, offers, inventory) -> tuple[_SealCandidate, ...]:
        """筛选预设手标替补白名单（Lv.1~5 非♥）中可安全用于角色封口降权的新卡。
        仅在另一名队友仍有未开必需核时启用，绝不碰预设外未标卡、禁抓卡，且未满+3额度时不抢占0->3。
        """
        st = Universal650State
        if not st.enable_whitelist_sealing or not inventory.unopened:
            return ()
        opt_priorities = {
            (t["name"], name): rank
            for t in st.decoded_preset.get("trekkers", ())
            for name, rank in t["optionals"]
            if not any(bad in name for bad in st.forbidden_names)
        }
        if not opt_priorities:
            return ()
        team_unop_lv6 = sum(1 for g in inventory.unopened.values() if g == 6)
        protect_plus3 = team_unop_lv6 > 0 and (not st.plus3_count_reliable or st.new_plus3_count < 10)
        cands: list[_SealCandidate] = []
        for p in offers:
            if p.forbidden or p.old != 0 or p.new <= 0:
                continue
            if p.identity not in opt_priorities or inventory.levels.get(p.identity, 0) > 0:
                continue
            role, _ = p.identity
            if not self._role_in_scope(role):
                continue
            if inventory.missing_for(role) > 0:
                continue
            free = inventory.free_slots(role, st.main_trekker)
            if free <= 0:
                continue
            if not any(tk != role for tk, _ in inventory.unopened):
                continue
            role_gap = sum(v for (tk, _), v in inventory.gaps.items() if tk == role)
            can_seal = (role_gap == 0) or (
                st.hypercarry_full_mode
                and role != st.main_trekker
                and inventory.missing_for(st.main_trekker) > 0
            )
            if not can_seal:
                continue
            if p.new >= 3 and protect_plus3:
                continue
            cands.append(_SealCandidate(card=p, priority=opt_priorities[p.identity], free_slots=free))
        return tuple(cands)

    def _decision_snapshot(self) -> _PotentialDecision:
        """只在本屏取一次库存。每次刷新、购买、强化之后都重新取数。"""
        st = Universal650State
        data = self.data
        inventory = self._screen_inventory or facade_attr("_potential_edit_inventory", _potential_edit_inventory)()
        source = data.params.potential_source
        enhance = source == "enhance"
        visits = st.shop_visits
        refreshed = getattr(data, "refresh_count", 0) > 0
        hp = _hypercarry_progress() if st.hypercarry_full_mode and not data.core_potential else None
        if hp and (not hp.reliable or not hp.missing_names):
            hp = None
        regular = not data.core_potential and source in ("drink", "specified_drink", "default")
        late = visits in (3, 4)
        dynamic = st.donor_effective_cap
        restricted = self._is_trekker_restricted_draw()
        trusted = _donor_inventory_reliable(allow_empty=True)
        reliable = trusted and bool(State.owned_potentials)
        eligible = (regular and trusted and st.enable_donor_stop_loss
                    and (source != "default" or not restricted or (late and dynamic)))
        offers = tuple(self._read_offer(i, p, inventory, hp, eligible and visits < 3)
                       for i, p in enumerate(data.potentials))

        # 刷新前的第二店阶段只比较可见 +3。其余止损须等首次刷新后。
        early = (visits == 2 and st.donor_stop_loss_after_f12
                 and st.shop_stage != "in_shop" and source == "default")
        stop_loss = eligible and (late or early)
        if enhance:
            stop_loss = (not data.core_potential and late and reliable and st.enable_donor_stop_loss
                         and dynamic and not any(p.in_preset for p in offers))
        threshold = None
        if regular and reliable and any(p.plus3 and p.optional for p in offers):
            if not inventory.unopened and sum(inventory.gaps.values()) < 6:
                threshold = 0
            elif st.enable_donor_stop_loss and dynamic:
                threshold = 1

        donors = ()
        protected = st.hypercarry_full_mode and inventory.missing_for(st.main_trekker)
        owned_upgrade = reliable and not data.core_potential and (regular or enhance)
        if not protected and (threshold is not None or stop_loss or owned_upgrade):
            donors = tuple(self._read_donors(offers, inventory))
        seal_candidates = (
            self._read_seal_candidates(offers, inventory)
            if (regular and reliable and not enhance)
            else ()
        )
        shop = st.donor_shop_context
        remaining = 10 - st.new_plus3_count if st.plus3_count_reliable and 0 <= st.new_plus3_count <= 10 else None
        main_count = len(st.trekker_core_targets.get(st.main_trekker, ()))
        return _PotentialDecision(
            inventory=inventory, offers=offers, donors=donors, visits=visits, main=st.main_trekker,
            prefer_support=visits >= 2 and 0 < main_count <= min(5, len(st.all_core_target_names) - main_count),
            enhance=enhance, has_plus2=st.enhance_plus2_count < 5, plus3_threshold=threshold,
            compare_opening=eligible and ((dynamic and late) or (visits >= 2 and refreshed)),
            stop_loss=stop_loss, dynamic_cap=dynamic, restricted=restricted,
            can_search_once=bool(donors) and self._can_search_once_for_core(),
            refreshed=refreshed, remaining_plus3=remaining,
            final_tail=visits == 4 and getattr(shop, "shop_type", "") == "final" and not shop.should_refresh,
            hypercarry=hp, light_mode=st.hypercarry_light_mode and not st.hypercarry_full_mode,
            cross_span=st.hc_enable_cross_span_slot, lock_main=st.hc_enable_lock_7th,
            yield_assist=st.hc_enable_assist_yield,
            hunt_main=bool(hp and not enhance and st.hc_enable_assist_yield and visits < 3
                           and self._can_hypercarry_hunt_refresh()),
            rich_search=(st.god_roll_mode and not enhance and not data.core_potential and visits <= 1
                         and getattr(data, "refresh_cost", -1) != 0
                         and data.refreshable and int(data.current_coin) >= 1500
                         and self._count_below(st.trekker_core_targets, 1) > 1),
            seal_candidates=seal_candidates,
        )

    def _choose_preset_pink_core(self):
        st = Universal650State
        potentials = list(self.data.potentials or ())
        if not potentials:
            return None
        roster = st.decoded_preset.get("trekkers", [])
        pink_pools: list[tuple[str, list[str]]] = [
            (
                str(t.get("name", "") or ""),
                [c for c in (t.get("pink_cores") or ()) if not any(bad in c for bad in st.forbidden_names)],
            )
            for t in roster
        ]

        matched: list[tuple[tuple[int, int, int], object, str, str]] = []
        for idx, p in enumerate(potentials):
            nm = str(getattr(p, "name", "") or "").strip()
            if not nm or any(bad in nm for bad in st.forbidden_names):
                continue
            hint_role = str(getattr(getattr(p, "trekker", None), "name", "") or "")
            role_nm, canon_nm, _ = _potential_identity(nm, hint_role, True)
            sub_rank = -1
            if role_nm and canon_nm:
                for r_name, pinks in pink_pools:
                    if r_name == role_nm and canon_nm in pinks:
                        sub_rank = pinks.index(canon_nm)
                        break
            if sub_rank < 0:
                cleaned_ocr = re.sub(r"\W", "", nm).replace("ー", "")
                if len(cleaned_ocr) >= 2:
                    rev_hits: list[tuple[str, str, int]] = []
                    for r_name, pinks in pink_pools:
                        if hint_role and r_name != hint_role:
                            continue
                        for s_idx, canon in enumerate(pinks):
                            cleaned_rule = re.sub(r"\W", "", canon).replace("ー", "")
                            if len(cleaned_rule) >= 2 and cleaned_rule in cleaned_ocr:
                                rev_hits.append((r_name, canon, s_idx))
                    if len(rev_hits) == 1:
                        role_nm, canon_nm, sub_rank = rev_hits[0]
            if sub_rank >= 0 and role_nm and canon_nm:
                already_owned = bool(
                    State.owned_potentials.find(canon_nm, mode="EXACT", trekker_name=role_nm, core=True)
                )
                matched.append(((1 if already_owned else 0, sub_rank, idx), p, role_nm, canon_nm))

        offer_names = [str(getattr(x, "name", "") or "") for x in potentials]
        if matched:
            matched.sort(key=lambda row: row[0])
            _, chosen, role_nm, canon_nm = matched[0]
            chosen.trekker.name, chosen.name = role_nm, canon_nm
            chosen.in_preset = True
            logger.info(f"[通用650] 命中预设粉核：{role_nm}/{canon_nm}（同屏={offer_names}）")
            return chosen

        fallback = next(
            (p for p in potentials if not any(bad in str(getattr(p, "name", "") or "") for bad in st.forbidden_names)),
            potentials[0],
        )
        logger.warning(
            f"[通用650] 粉核界面未匹配到预设粉核，降级选择：{getattr(fallback, 'name', '')}（同屏={offer_names}）"
        )
        return fallback

    def _ceiling_choose_card(self, *, allow_refresh: bool):
        st = Universal650State
        if self.data.core_potential:
            return self._choose_preset_pink_core()

        src = str(getattr(self.data.params, "potential_source", "") or "")
        is_enh = (src == "enhance")
        roll_idx = int(getattr(self.data, "refresh_count", 0))
        if self._last_pity_roll != roll_idx:
            st.obs_pot_p, st.obs_pot_q = update_observed_pity_from_screen(
                list(self.data.potentials),
                is_core=bool(self.data.core_potential),
                is_enhance=is_enh,
                plus3_used=st.new_plus3_count,
                prev_p=st.obs_pot_p,
                prev_q=st.obs_pot_q,
            )
            self._last_pity_roll = roll_idx

        coins_now = max(0, int(getattr(self.data, "current_coin", 0)))
        ledger = build_ledger_from_runtime_state(
            coins=coins_now,
            in_shop=(src in SHOP_POTENTIAL_SOURCES),
            shop_type=st.shop_visit_type,
        )
        scr_offers = build_screen_offers(
            ledger,
            list(self.data.potentials),
            is_core_screen=bool(self.data.core_potential),
        )
        ref_cost = int(getattr(self.data, "refresh_cost", -1))
        can_ref = bool(
            allow_refresh
            and not self.data.core_potential
            and not is_enh
            and self.data.refreshable
            and ref_cost > 0
            and (coins_now - ref_cost) >= max(0, int(getattr(self.data.params, "reserved_coin", 0)))
        )
        rem_after = max(0, int(self.data.refresh_limit) - 1 - roll_idx) if can_ref else 0
        chosen_off, _sc, rsn = ledger.pot_engine.choose_on_screen(
            scr_offers,
            source=src,
            can_refresh=can_ref,
            refresh_cost=ref_cost,
            coins_now=coins_now,
            potential_scopes=self.data.potential_scopes,
            rem_refreshes_after=rem_after,
            refresh_count=roll_idx,
        )
        if chosen_off is None:
            logger.info(f"[通用650] {rsn}，转刷新或兜底")
            return None
        chosen = self.data.potentials[chosen_off.index]
        if chosen_off.role and chosen_off.name:
            chosen.trekker.name, chosen.name = chosen_off.role, chosen_off.name
            chosen.in_preset = chosen_off.kind in ("pink", "lv6", "must1", "opt")
        logger.info(f"[通用650] {rsn}：{chosen.name} {chosen_off.old_lv}->{chosen_off.new_lv}")
        return chosen

    @property
    def best_potential(self):
        if Universal650State.enable_ceiling_core:
            return self._ceiling_choose_card(allow_refresh=True)
        screen = self._decision_snapshot()
        action, reasons = screen.choose()
        Universal650State.plus3_rejection_reasons.update(reasons)
        card = action.card
        if card is None:
            logger.info(f"[通用650] {action.reason}，转刷新或兜底")
            return None
        chosen = self.data.potentials[card.index]
        if action.normalize:
            chosen.trekker.name, chosen.name = card.identity
            chosen.in_preset = True
        logger.info(f"[通用650] {action.reason}：{chosen.name} {card.old}->{card.new}")
        return chosen

    def _fallback_entries(self, relaxed: bool):
        """先用本体解析的优先表。仅在无法命中时使用原始规则。"""
        if not relaxed:
            yield from self.data.parsed_priority_list
            return
        for line, rule in enumerate(self.data.params.priority_list or (), start=1):
            names = rule.get("potential") or []
            yield {
                "names": names if isinstance(names, list) else [names],
                "no_enhance": rule.get("no_enhance", False),
                "no_upgrade": rule.get("no_upgrade", False),
                "max_level": int(rule.get("max_level", 6)),
                "priority": rule.get("priority"),
                "line_rank": line,
                "trekker": rule.get("trekker"),
            }

    def _fallback_matches(self, safe, entries):
        enhance = self.data.params.potential_source == "enhance"
        for p in safe:
            penalties = None
            span = max(0, p.level_span)
            for entry in entries:
                sub_rank = self._find_sub_rank(p.name, entry["names"])
                if sub_rank == -1 or p.old_level >= entry["max_level"] or (enhance and entry["no_enhance"]):
                    continue
                if penalties is None:
                    penalties = self._exceeds_optional_level_cap(p), self._should_protect_plus3_quota(p.name, p)
                rank = entry["priority"] if entry["priority"] is not None else entry["line_rank"]
                if not entry["no_upgrade"]:
                    rank -= span - 1
                split = self._is_optional_potential(p.name) and p.old_level < 1
                yield (*penalties, rank, split, -span, sub_rank), p, entry["trekker"]

    def choose_fallback_potential(self):
        self._used_fallback = True
        if Universal650State.enable_ceiling_core:
            chosen = self._ceiling_choose_card(allow_refresh=False)
            if chosen is not None:
                return chosen
        safe = [p for p in self.data.potentials
                if not any(bad in (p.name or "") for bad in Universal650State.forbidden_names)]
        for relaxed in (False, True):
            matches = self._fallback_matches(safe, tuple(self._fallback_entries(relaxed)))
            winner = min(matches, key=lambda row: row[0], default=None)
            if winner is not None:
                _, chosen, role = winner
                if role:
                    chosen.trekker.name = role
                chosen.in_preset = True
                logger.info(f"[通用650] 刷新耗尽兜底选中: {chosen.name} ({chosen.old_level}->{chosen.new_level})")
                return chosen

        # 所有规则都未命中，优先已有卡或跨度大者。
        if safe:
            owned_safe = [p for p in safe if p.old_level > 0]
            return max(owned_safe or safe, key=lambda p: (p.level_span, p.old_level))
        if Universal650State.hypercarry_full_mode:
            logger.error(
                f"[通用650] 完整偏主控兜底失败：全部候选均命中禁抓名单({[p.name for p in self.data.potentials]})，"
                f"拒绝复活禁抓卡并转入既有异常处理（不自动分解）"
            )
            return None
        return super().choose_fallback_potential()

    def cache_potential_data(self, potential):
        st = Universal650State
        pot_src = getattr(self.data.params, "potential_source", "")
        need_inventory = (
            potential is not None
            and not self.data.core_potential
            and pot_src != "enhance"
            and (
                potential.old_level == 0
                or any((p.old_level, p.new_level) == (0, 3) for p in self.data.potentials)
            )
        )
        inventory = facade_attr("_potential_edit_inventory", _potential_edit_inventory)() if need_inventory else None
        unopened_before = inventory.unopened if inventory is not None else {}
        if potential is not None and potential.name:
            tk_pools = {
                t["name"]: (t.get("all_normals", ()), t.get("pink_cores", ()))
                for t in (st.decoded_preset.get("trekkers") or ())
            }
            p_tk = potential.trekker.name if potential.trekker is not None else ""
            p_nm = potential.name
            p_core = bool(potential.core)
            if p_tk in tk_pools and p_nm in tk_pools[p_tk][1 if p_core else 0]:
                role, name, core = p_tk, p_nm, p_core
            else:
                role, name, core = _potential_identity(p_nm, p_tk or "", p_core)
            potential.trekker.name, potential.name = role, name
            seen_keys: set[tuple[str, str, bool]] = set()
            needs_norm = False
            for entry in State.owned_potentials:
                etk = entry.trekker.name if entry.trekker is not None else ""
                enm = entry.name
                ecore = bool(entry.core)
                ekey = (etk, enm, ecore)
                if not etk or etk not in tk_pools or enm not in tk_pools[etk][1 if ecore else 0] or ekey in seen_keys:
                    needs_norm = True
                    break
                seen_keys.add(ekey)
            if needs_norm:
                _normalize_owned_potentials()
            if role:
                owned = State.owned_potentials.find(name, mode="EXACT", trekker_name=role, core=core)
                if owned is not None:
                    owned.update(potential)
                else:
                    State.owned_potentials.add(potential)
            else:
                Universal650State.potentials_reliable = False
                if potential.old_level == 0:
                    State.owned_potentials.add(potential)
                logger.info(f"[通用650] 潜能归属未确认 {name}，标记持有清单不可信")
        if pot_src and pot_src not in SHOP_POTENTIAL_SOURCES:
            # 非商店来源的正常选潜能意味着已离开上一间商店进入后续楼层
            Universal650State.confirm_shop_exited()
        if pot_src == "enhance":
            _, Universal650State.enhance_streak_f = update_enhance_streak_from_screen(
                list(self.data.potentials),
                prev_plus2_used=Universal650State.enhance_plus2_count,
                prev_streak_f=Universal650State.enhance_streak_f,
            )
            if any(p.level_span >= 2 for p in self.data.potentials):
                Universal650State.enhance_plus2_count += 1
        elif (
            not self.data.core_potential
            and potential is not None
            and potential.old_level == 0
            and potential.level_span >= 3
        ):
            Universal650State.new_plus3_count += 1
            if Universal650State.new_plus3_count >= 10:
                Universal650State.obs_pot_q = False
        if potential is not None:
            if inventory is not None and not self.data.core_potential and pot_src != "enhance":
                chosen = (potential.trekker.name, potential.name)
                last_lv6 = (potential.old_level == 0 and unopened_before.get(chosen) == 6
                            and sum(gap == 6 for gap in unopened_before.values()) == 1)
                if potential.old_level == 0 and potential.new_level == 3:
                    category = ("必抓" if potential.name in st.all_core_target_names | st.all_lv1_must_names
                                else "备选" if self._is_optional_potential(potential.name) else "预设外")
                else:
                    category = "无"
                other_plus3 = [p.name for p in self.data.potentials if p is not potential
                               and (p.old_level, p.new_level) == (0, 3)]
                if last_lv6 or other_plus3 or category != "无":
                    transferable = inventory.transferable
                    logger.info(f"[通用650] 最终选牌 {potential.name} {potential.old_level}->{potential.new_level}，"
                                f"所选+3={category}，同屏未选+3={other_plus3}，选前可转={transferable}，"
                                f"第{st.shop_visits}店进度，来源={pot_src}，开齐六级核心={last_lv6}")
            Universal650State.trace_add(
                "pot_pick",
                {
                    "src": getattr(self.data.params, "potential_source", ""),
                    "core": bool(self.data.core_potential),
                    "refreshes": int(getattr(self.data, "refresh_count", 0)),
                    "fb": bool(getattr(self, "_used_fallback", False)),
                    "offers": [f"{p.name}:{p.old_level}->{p.new_level}" for p in self.data.potentials],
                    "pick": f"{potential.name}:{potential.old_level}->{potential.new_level}",
                },
            )
            self._used_fallback = False
        Universal650State.save_checkpoint()


@AgentServer.custom_recognition("u650_choose_potential")
class Universal650ChoosePotentialRecognition(ChoosePotentialRecognition):
    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> CustomRecognition.AnalyzeResult:
        if Universal650State.need_early_abort and not Universal650State.aborted_this_run:
            return CustomRecognition.AnalyzeResult(box=None, detail={})

        # 650 赌输时不会弹奖励提示窗，下一次选潜能就是最早结算节点：立刻读币判负并原地触发早退，绝不白刷或拿牌
        if Universal650State.gamble_650_triggered and not Universal650State.gamble_650_resolved:
            img = getattr(argv, "image", None)
            if img is None:
                img = getattr(context.tasker.controller, "cached_image", None)
            if img is None:
                img = capture(context)
            coins_now = read_wallet_coins(context, img) if img is not None else -1
            won, reason = _evaluate_650_from_coins_u650(coins_now, after_popup=True)
            if won is True:
                logger.info(f"[通用650] 选牌界面复核确认 {reason}，继续爬塔！")
            elif won is False:
                logger.info(f"[通用650] 选牌界面复核确认 {reason}，不拿卡直接退出分解")
                if Universal650State.enable_650_abort:
                    Universal650State.need_early_abort = True
                    Universal650State.abort_reason = reason
                    # 原地直接点左上角退出，把「放弃」确认框提前弹出来，省去回到主循环后再二次识别的 2~3 秒
                    try:
                        if hasattr(context.tasker.controller, "post_click"):
                            click_box_center(context, [46, 20, 36, 36])
                    except Exception:
                        pass
                    return CustomRecognition.AnalyzeResult(box=None, detail={})

        params = self._get_params(context, argv.node_name)
        data = PotentialContext(params=params)
        interactor = KoreanPotentialInteractor(context) if params.lang == "kr" else PotentialInteractor(context)

        self._preload_data(interactor, data)
        handler = self._load_handler(interactor, data)
        handler.wait_for_item_list_gone()

        while True:
            handler.initialize_potentials()
            handler.read_potentials_info()
            potential = handler.choose_potential()
            handler.handle_draw_data(potential)

            if potential:
                break
            reserved = max(0, int(getattr(handler.data.params, "reserved_coin", 0)))
            live_affordable = (
                handler.data.refreshable
                and handler.data.refresh_cost > 0
                and (
                    handler.data.current_coin < 0
                    or handler.data.current_coin >= handler.data.refresh_cost + reserved
                )
            )
            if not live_affordable:
                logger.info(
                    "$agent.custom.reco.climb_tower_potential.main.analyze.no_matching_potential"
                )
                potential = handler.choose_fallback_potential()
                break
            logger.info(
                "$agent.custom.reco.climb_tower_potential.main.analyze.potential_no_matching_potential"
            )
            if not handler.refresh():
                if context.tasker.stopping:
                    return CustomRecognition.AnalyzeResult(box=None, detail={})
                if handler.data.potentials and handler.screen.get_select_button():
                    logger.warning(
                        "[通用650] 潜能刷新未扣币（余额不足或按钮不可用）且选牌界面仍在，改按当前屏直接兜底拿牌"
                    )
                    handler.data.refresh_cost = -1
                    potential = handler.choose_fallback_potential()
                    break
                return self._handle_fatal_error(context, "$agent.custom.reco.climb_tower_potential.main.refresh_failed")

        if not potential:
            return self._handle_fatal_error(context, "$agent.custom.reco.climb_tower_potential.main.selection_failed")

        if not handler.pick(potential):
            return self._handle_fatal_error(context, "$agent.custom.reco.climb_tower_potential.main.pick_failed")

        handler.cache_potential_data(potential)
        return CustomRecognition.AnalyzeResult(box=potential.box, detail={})

    @staticmethod
    def _get_params(context: Context, node_name: str):
        params = ChoosePotentialRecognition._get_params(context, node_name)
        if not params.priority_list and Universal650State.generated_priority_list:
            object.__setattr__(params, "priority_list", list(Universal650State.generated_priority_list))
        if Universal650State.enable_ceiling_core:
            object.__setattr__(params, "reserved_coin", 0)
            if params.potential_source == "specified_drink":
                object.__setattr__(params, "max_refresh_count", Universal650State.max_refresh_specified_drink)
            elif params.potential_source != "enhance" and int(params.max_refresh_count) > 0:
                object.__setattr__(
                    params,
                    "max_refresh_count",
                    max(int(params.max_refresh_count), Universal650State.max_refresh_general),
                )
            return params
        if params.potential_source == "specified_drink":
            # 定向特饮不可切角色，收尾期卡池极窄，保持 3 次刷新止损防烧穿 20 层经济
            cap = min(int(params.max_refresh_count), Universal650State.max_refresh_specified_drink)
            object.__setattr__(params, "max_refresh_count", cap)
        return params

    @staticmethod
    def _preload_data(interactor, data):
        if data.params.handler != "json":
            return ChoosePotentialRecognition._preload_data(interactor, data)
        data.core_potential = interactor.check_core_potential()
        can_refresh = not data.core_potential and data.params.potential_source != "enhance" and data.params.max_refresh_count > 0
        if can_refresh:
            data.initial_coin = interactor.get_current_coin()
            data.current_coin = data.initial_coin
            if hasattr(interactor, "_recognize"):
                ocr_hits = interactor._recognize("星塔_通用_识别刷新花费_agent")
                if hasattr(interactor, "_valid_ocr") and not interactor._valid_ocr("星塔_通用_识别刷新花费_agent", ocr_hits):
                    ocr_hits = []
                data.refresh_cost = _parse_refresh_cost_ocr(ocr_hits)
            else:
                data.refresh_cost = interactor.get_refresh_cost()
            if data.refresh_cost == 0:
                logger.warning("[通用650] 刷新费用识别为0，本轮按不可刷新处理")
                data.refresh_cost = -1  # 本体用负值表示不可刷新，避免以零作除数。
        else:
            data.initial_coin = data.current_coin = data.refresh_cost = -1
        if data.core_potential:
            data.potential_rarities = ["core", "core", "core"]
            return
        boxes = interactor.get_select_button()
        interactor._u650_cached_select_boxes = boxes
        if boxes:
            bx = boxes[0][0]
            if abs(bx - 214) <= 35 or abs(bx - 902) <= 35:
                data.potential_rarities = ["common", "common", "common"]
                return
            if abs(bx - 386) <= 35 or abs(bx - 730) <= 35:
                data.potential_rarities = ["common", "common"]
                return
            if data.params.potential_source != "enhance":
                data.potential_rarities = ["common", "common", "common"]
                return
            if sum(1 for p in State.owned_potentials if not p.core and p.level < 6) >= 3:
                data.potential_rarities = ["common", "common", "common"]
                return
        data.potential_rarities = interactor.get_potentials_rarity(False)

    @staticmethod
    def _load_handler(interactor, data):
        if data.params.handler == "json":
            return Universal650PriorityHandler(interactor, data)
        return ChoosePotentialRecognition._load_handler(interactor, data)
