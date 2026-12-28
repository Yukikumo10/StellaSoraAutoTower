"""商店运行时处理器（单次开背包读协奏、5 层偏主控前置、19 层刷新核销）与商店动作。"""

from __future__ import annotations

import time
from typing import Any

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction

from custom.climb_tower.climb_tower_potential.state import State
from custom.climb_tower.climb_tower_shop import pipeline as shop_pipeline
from custom.climb_tower.climb_tower_shop.handler import ShopHandler
from custom.climb_tower.climb_tower_shop.interactor import ShopInteractor
from custom.climb_tower.climb_tower_shop.main import ShopAction

from . import facade_attr, get_u650_logger
from .abort import _evaluate_650_from_coins_u650
from .ceiling_core import EconomyEngine, build_ledger_from_runtime_state
from .discs import _discover_concertos_from_bag_image
from .harmony import NOTE_COUNT_LIMIT
from .progress import (
    NOTE_WEIGHT_PROFILES,
    _core_progress,
    _effective_donor_enabled,
    _evaluate_12f_checkpoint_universal,
    _hypercarry_progress,
    _missing_core_levels_u650,
    _potential_edit_inventory,
    _resolve_effective_note_tier,
    _role_can_supply_levels,
)
from .screen import (
    _parse_enhancement_cost_ocr,
    _parse_refresh_cost_ocr,
    _parse_refresh_remaining_ocr,
    _sanitize_shop_item_price,
    capture,
)
from .shop_strategy import (
    U650_DRINK_BUY_STRATEGY,
    U650_HC_F20_SPEC_DRINK_STRATEGY,
    U650_HIGH_PRICE_DRINKS_STRATEGY,
    U650_POST_NOTE_HIGH_PRICE_DRINKS_STRATEGY,
    UNIVERSAL650_MELODY_STRATEGY,
    URGENT_REMAINING_DRINKS_STRATEGY,
    _f19_hypercarry_refresh_blocked,
    _final_harmony_floor_reserve,
    _shop_harmony_stock,
    _universal650_select_melody_item,
)
from .state import U650_SHOP_ABORT_NODE, Universal650State

logger = get_u650_logger()

class Universal650ShopHandler(ShopHandler):
    """继承原生 ShopHandler：
    1) 进店单次开背包同时自动识别 3 张主秘纹 + 6 协奏阈值 + 全 9 音符与杂音符库存（0 额外点击）；
    2) 接入两阶段动态买音符策略 UNIVERSAL650_MELODY_STRATEGY；
    3) 分楼层控卡池强化时机 + 19F 富余刷新 & 260 币暴富强化 + 主控满级跳过主控定向特饮。
    """

    strategies = [
        U650_HC_F20_SPEC_DRINK_STRATEGY,
        U650_DRINK_BUY_STRATEGY,
        U650_HIGH_PRICE_DRINKS_STRATEGY,
        URGENT_REMAINING_DRINKS_STRATEGY,
        UNIVERSAL650_MELODY_STRATEGY,
        U650_POST_NOTE_HIGH_PRICE_DRINKS_STRATEGY,
        shop_pipeline.REMAINING_DRINKS_STRATEGY,
        shop_pipeline.FINAL_REMAINDER_STRATEGY,
    ]

    def __init__(self, interactor: ShopInteractor, data):
        super().__init__(interactor, data)
        self._f12_displaced_note = None
        self.bag_notes_verified: bool = False
        self.f19_refreshes_done: int = (
            int(Universal650State.f19_refreshes_used) if Universal650State.shop_visits == 3 else 0
        )
        self.enhanced_this_shop: bool = False
        self.page_index: int = 0
        self._page_tier: int | None = None
        self._page_pot_sig: tuple[tuple[str, int], ...] | None = None
        self._f1_prephase_done: bool = False
        self._hc_enhanced_first_on_page: bool = False
        self._entered_shopping_ok: bool = True
        Universal650State.shop_f19_refreshes_done = self.f19_refreshes_done
        Universal650State.shop_tier_locked_on_page = False
        Universal650State.bag_notes_verified = False
        Universal650State.verified_note_ids = set()

    def _is_main_trekker_fully_maxed(self) -> bool:
        hp = _hypercarry_progress()
        if not hp.reliable:
            return False
        return hp.main_full

    @staticmethod
    def _has_upgradeable_main_target() -> bool:
        """检查主控当前是否持有未满级 (1<=lv<6) 的 Lv.6 核心目标（按角色去重，绝不误把援护/粉卡算进主控）."""
        st = Universal650State
        main_tk = st.main_trekker
        targets = st.trekker_core_targets.get(main_tk, [])
        if not main_tk or not targets:
            return False
        for cname in targets:
            lv = State.owned_potentials.find_level(cname, mode="EXACT", trekker_name=main_tk)
            if 1 <= lv < 6:
                return True
        # 容错：若持有记录缺 trekker_name，仅在属于主控唯一池的记录中查找
        hp = _hypercarry_progress()
        return hp.reliable and hp.opened > hp.maxed

    def _has_single_enhance_main_finish_target(self) -> bool:
        """检查主控是否存在可由单次常规强化直接升满 Lv.6 的目标（Lv.5，或仍有 +2 时 Lv.4）."""
        st = Universal650State
        main_tk = st.main_trekker
        targets = st.trekker_core_targets.get(main_tk, [])
        min_lv = 4 if st.enhance_plus2_count < 5 else 5
        for cname in targets:
            lv = State.owned_potentials.find_level(cname, mode="EXACT", trekker_name=main_tk)
            if min_lv <= lv < 6:
                return True
        return False

    def _activate_discovered_melodies_in_context(self, parsed_counts: dict[str, int]) -> None:
        core_ids = Universal650State.core_note_ids or ([Universal650State.master_note] if Universal650State.master_note else [])
        for mid in core_ids:
            m = self.data.melodies.get(mid)
            if m is not None and m.required_count <= 0:
                m.required_count = 75
        verified_keys = {
            k for k, v in (parsed_counts or {}).items()
            if v is not None and 0 <= int(v) <= NOTE_COUNT_LIMIT
        }
        Universal650State.verified_note_ids = verified_keys
        Universal650State.bag_notes_verified = (
            len(Universal650State.harmonies_spec) >= 3
            and bool(core_ids)
            and all(m in verified_keys for m in core_ids)
        )
        self.bag_notes_verified = Universal650State.bag_notes_verified
        if parsed_counts:
            self.data.melodies.update_from_count_dict(parsed_counts)

    def _update_current_melodies(self) -> None:
        """无条件单次开背包：首次自动识别 3 主秘纹与 6 协奏，并一次性读全 9 音符与杂音符总数."""
        from custom.climb_tower import climb_tower_melody_scan as mscan

        self.bag_notes_verified = False
        Universal650State.bag_notes_verified = False
        Universal650State.verified_note_ids = set()

        ctx = self.interactor.context
        if not mscan._open_melody_detail(ctx):
            if not getattr(getattr(ctx, "tasker", None), "stopping", False):
                mscan._close_bag(ctx)
            return
        parsed: dict[str, int] = {}
        try:
            bag_img = getattr(ctx.tasker.controller, "cached_image", None)
            if bag_img is None:
                bag_img = capture(ctx)
            if bag_img is not None:
                from custom.climb_tower_neural.note_ocr import normalize_image, read_inventory

                norm_img = bag_img if bag_img.shape[:2] == (720, 1280) else normalize_image(bag_img)
                if not Universal650State.concertos_discovered:
                    _discover_concertos_from_bag_image(ctx, norm_img)

                inv = read_inventory(ctx, norm_img, "bag")
                parsed = {
                    k: int(v) for k, v in (inv.get("counts") or {}).items()
                    if v is not None and 0 <= int(v) <= NOTE_COUNT_LIMIT
                }

            # 若统一背包读数缺核心音符，原地补扫核心音符
            core_ids = Universal650State.core_note_ids or ([Universal650State.master_note] if Universal650State.master_note else [])
            missing_core = [m for m in core_ids if m not in parsed]
            if missing_core:
                fallback_counts = mscan.scan_melody_counts(ctx, missing_core)
                for k, v in fallback_counts.items():
                    if v is not None and 0 <= v <= NOTE_COUNT_LIMIT:
                        parsed[k] = int(v)

            if parsed:
                Universal650State.note_counts.update(parsed)
                core_set = set(core_ids)
                non_core_vals = [cnt for k, cnt in parsed.items() if k not in core_set]
                if len(non_core_vals) >= 4 or len(parsed) >= 9:
                    Universal650State.junk_note_count = sum(non_core_vals)
                self.bag_notes_verified = (
                    len(Universal650State.harmonies_spec) >= 3
                    and bool(core_ids) and all(m in parsed for m in core_ids)
                )
        except Exception as exc:
            logger.warning(f"[通用650] 背包音符/协奏统一读取异常: {exc}")
        finally:
            mscan._close_bag(ctx)

        self._activate_discovered_melodies_in_context(parsed)

    def _should_enhance_first(self) -> bool:
        if Universal650State.enable_ceiling_core:
            if not State.owned_potentials or self.data.enhance_error > 0:
                return False
            enh_cost = int(self.data.current_enhancement_cost)
            coins_now = max(0, int(self.data.current_coin))
            if enh_cost < 0 or coins_now < enh_cost:
                return False
            min_lv_pad = 4 if Universal650State.enhance_plus2_count < 5 else 5
            reg_owned = 0
            reg_unmaxed = 0
            reg_ready = 0
            for p in State.owned_potentials:
                if not p.core and p.level > 0:
                    reg_owned += 1
                    if p.level < 6:
                        reg_unmaxed += 1
                        if p.level >= min_lv_pad:
                            reg_ready += 1
            if reg_unmaxed <= 0 or reg_ready <= 0:
                return False
            if reg_owned < 5 and (Universal650State.shop_visits not in (2, 3) or reg_unmaxed < 4):
                return False
            self._sync_notes_to_state()
            ledger = build_ledger_from_runtime_state(
                coins=coins_now,
                in_shop=True,
                shop_type=str(self.data.shop_type or ""),
                shop_refresh_remaining=max(0, int(self.data.refresh_remaining)),
            )
            return EconomyEngine(ledger).should_enhance_before_buying(
                enh_cost,
                coins_now,
            )
        if not State.owned_potentials or self.data.total_enhancement_count <= 0 or self.data.enhance_error > 0:
            return False
        if self.data.shop_type != "regular" or Universal650State.shop_visits <= 1:
            return False
        # 12/19 层完整偏主控：主控未开齐且尚差一次升满形成补位 (regular>=6, upgradable==3)，先常规强化一次再重评货架与牌池
        if (
            Universal650State.hypercarry_full_mode
            and Universal650State.shop_visits in (2, 3)
            and not self._hc_enhanced_first_on_page
        ):
            hp = _hypercarry_progress()
            if (
                hp.reliable
                and bool(hp.missing_names)
                and hp.regular >= 6
                and hp.upgradable == 3
                and self._has_single_enhance_main_finish_target()
            ):
                self._hc_enhanced_first_on_page = True
                floor_tag = "12层" if Universal650State.shop_visits == 2 else "19层"
                logger.info(
                    f"[通用650] {floor_tag}偏主控优先强化腾位：regular={hp.regular}, upgradable=3，先常规强化1次冲击补位再重评货架"
                )
                return True
        non_maxed = [p for p in State.owned_potentials if not p.core and 1 <= p.level < 6]
        if len(non_maxed) < 4:
            return False
        target_lv = 4 if Universal650State.enhance_plus2_count < 5 else 5
        ready_cnt = sum(1 for p in non_maxed if p.level == target_lv)
        if ready_cnt / len(non_maxed) >= 0.33:
            floor_tag = "12层" if Universal650State.shop_visits == 2 else "19层"
            logger.info(
                f"[通用650] {floor_tag}商店优先强化控池：未满级中 Lv.{target_lv} 占 {ready_cnt}/{len(non_maxed)}，先强化腾池再买特饮"
            )
            return True
        return False

    def can_afford_refresh(self) -> bool:
        if Universal650State.shop_visits in (2, 3) and Universal650State.f19_refresh_pending:
            return False
        if Universal650State.enable_ceiling_core:
            self._sync_notes_to_state()
            ledger = build_ledger_from_runtime_state(
                coins=max(0, int(self.data.current_coin)),
                in_shop=True,
                shop_type=str(self.data.shop_type or ""),
                shop_refresh_remaining=max(0, int(self.data.refresh_remaining)),
            )
            return EconomyEngine(ledger).should_refresh_shop(
                coins_now=max(0, int(self.data.current_coin)),
                refresh_cost=int(self.data.refresh_cost),
                refresh_remaining=max(0, int(self.data.refresh_remaining)),
                current_enh_cost=int(self.data.current_enhancement_cost),
                f19_refreshes_done=int(self.f19_refreshes_done),
            )
        if _f19_hypercarry_refresh_blocked(self.data):
            logger.info(
                f"[通用650] 19层偏主控留刷新给20层：主控未开齐且实读余次={self.data.refresh_remaining}，跳过19层刷新"
            )
            return False
        if (
            self.data.shop_type == "regular"
            and Universal650State.shop_visits == 3
            and self.f19_refreshes_done < Universal650State.f19_max_refreshes
            and self.data.refresh_remaining > 0
            and int(self.data.current_coin) >= max(0, int(self.data.refresh_cost))
        ):
            net_after_enhance = int(self.data.current_coin) - int(self.data.total_enhancement_cost)
            if net_after_enhance >= Universal650State.f19_refresh_min_net_coins:
                logger.info(
                    f"[通用650] 19层商店富余刷新({self.f19_refreshes_done + 1}/{Universal650State.f19_max_refreshes})："
                    f"金币 {self.data.current_coin} - 强化预留 {self.data.total_enhancement_cost} = {net_after_enhance} "
                    f">= {Universal650State.f19_refresh_min_net_coins}，多开1页货架补特饮/核心"
                )
                return True
        return super().can_afford_refresh()

    def refresh(self):
        st = Universal650State
        if self.data.shop_type == "regular" and st.shop_visits in (2, 3):
            # 父类刷新成功和中途停止都返回 None。点击前落盘，下一页读到真实余次后再结算。
            st.f19_refresh_pending = self.data.refresh_remaining
            st.save_checkpoint()
        super().refresh()
        self._page_tier = None
        Universal650State.shop_tier_locked_on_page = False

    def reconcile_f19_refresh(self) -> None:
        """在下一页或重入后的第一页核对 12F/19F 常规商店刷新扣次，绝不根据 stopping 猜测点击结果。"""
        st = Universal650State
        before = st.f19_refresh_pending
        if not before or st.shop_visits not in (2, 3) or self.data.shop_type != "regular":
            return
        floor_tag = "12层" if st.shop_visits == 2 else "19层"
        remaining = self.data.refresh_remaining
        # 本体 OCR 未命中时也返回 0。余次未变或 1->0 末次扣次均需复核，避免旧帧/漏读误判。
        if before == 1:
            for _ in range(2):
                if self.interactor.context.tasker.stopping:
                    return
                time.sleep(0.2)
                self.interactor.screenshot()
                current = self._read_refresh_remaining()
                if self.interactor.context.tasker.stopping:
                    return
                if (current == 0 and remaining == 0) or (current == 1 and remaining == 1):
                    remaining = current
                    break
                remaining = current
            else:
                # 未能连续确认 0 或 1 时禁止再次刷新。保留待核对记录供中断重入时复查。
                self.data.refresh_remaining = 0
                st.shop_refresh_remaining_last = max(0, int(self.data.refresh_remaining))
                logger.info(f"[通用650] {floor_tag}刷新余次未能核实，本店暂停追加刷新")
                return
        elif not 0 < remaining < before:
            for _ in range(2):
                if self.interactor.context.tasker.stopping:
                    return
                time.sleep(0.2)
                self.interactor.screenshot()
                current = self._read_refresh_remaining()
                if self.interactor.context.tasker.stopping:
                    return
                if 0 < current < before or current == remaining == before:
                    remaining = current
                    break
                remaining = current
            else:
                # 持续读到 0 或矛盾值时禁止再次刷新。保留待核对记录供中断重入时复查。
                self.data.refresh_remaining = 0
                st.shop_refresh_remaining_last = max(0, int(self.data.refresh_remaining))
                logger.info(f"[通用650] {floor_tag}刷新余次未能核实，本店暂停追加刷新")
                return
        self.data.refresh_remaining = remaining
        st.shop_refresh_remaining_last = max(0, int(self.data.refresh_remaining))
        if remaining == before and self.page_index > 1:
            # 同一次购物中，父类可能将动画漏读的 0 当成成功。只在重入首页允许重试。
            logger.info(f"[通用650] {floor_tag}刷新后余次未变，保留待核对记录，停止本次追加刷新")
            return
        if remaining < before and st.shop_visits == 3:
            self.f19_refreshes_done += 1
            st.f19_refreshes_used = self.f19_refreshes_done
            st.shop_f19_refreshes_done = self.f19_refreshes_done
        st.f19_refresh_pending = 0
        st.save_checkpoint()

    def _enhance(self) -> bool:
        ok = super()._enhance()
        if ok:
            self.enhanced_this_shop = True
            self._page_tier = None
            Universal650State.shop_tier_locked_on_page = False
        return ok

    def _should_buy_f19_260_enhance(self) -> bool:
        if (
            self.data.shop_type != "regular"
            or Universal650State.shop_visits != 3
            or self.data.enhance_error > 0
            or int(self.data.current_enhancement_cost) != 260
            or int(self.data.current_coin) < 1600
        ):
            return False
        if State.owned_potentials and not any(not p.core and 1 <= p.level < 6 for p in State.owned_potentials):
            return False
        if _effective_donor_enabled() and Universal650State.shop_visits >= 3:
            return facade_attr("_potential_edit_inventory", _potential_edit_inventory)().direct_room > 0
        return True

    def enhance_all(self):
        if Universal650State.enable_ceiling_core:
            while not self.interactor.context.tasker.stopping and self.data.enhance_error == 0:
                enh_cost = int(self.data.current_enhancement_cost)
                coins_now = max(0, int(self.data.current_coin))
                if enh_cost < 0 or coins_now < enh_cost:
                    logger.info(
                        f"[通用650] 结束商店强化：当前费用={enh_cost}币，余额={coins_now}币"
                    )
                    break
                self._sync_notes_to_state()
                ledger = build_ledger_from_runtime_state(
                    coins=coins_now,
                    in_shop=True,
                    shop_type=str(self.data.shop_type or ""),
                    shop_refresh_remaining=0,
                )
                unmaxed_cnt = ledger.unmaxed_core_count + ledger.unmaxed_other_count
                if not EconomyEngine(ledger).should_buy_enhance_step(enh_cost, coins_now):
                    logger.info(
                        f"[通用650] 结束商店强化：当前费用={enh_cost}币，余额={coins_now}币，未满潜能={unmaxed_cnt}张"
                    )
                    break
                logger.info(
                    f"[通用650] 执行商店强化：费用={enh_cost}币，余额={coins_now}币，未满潜能={unmaxed_cnt}张"
                )
                if not self._enhance():
                    break
            return
        # 父类收尾会重新计算次数。首店前置强化未确认时，本店不再补点。
        if self._f1_prephase_done and (self.data.enhance_error or self.interactor.context.tasker.stopping):
            return
        super().enhance_all()
        if self._should_buy_f19_260_enhance():
            logger.info(
                f"[通用650] 19层暴富溢出局触发 260 币强化：常规强化后仍余 {self.data.current_coin} 币(>=1600)，顺手补 1 抓核心"
            )
            self._enhance()

    def _update_shop_type(self) -> None:
        # 计层与父类购物共享同一份已确认读数。独立使用处理器时仍允许本体识别。
        if self.data.shop_type not in ("regular", "final"):
            super()._update_shop_type()

    def read_shop_page_info(self) -> None:
        super().read_shop_page_info()
        self._sync_notes_to_state()

    def _mask_unneeded_specified_drinks(self) -> None:
        if not Universal650State.potentials_reliable:
            return
        if _missing_core_levels_u650() == 0:
            for item in self.data.items:
                if item.internal_name == "potential_drink" and not item.bought:
                    item.bought = True
                    logger.info(
                        f"[通用650] 全队核心潜能已全满，跳过潜能特饮 (格子 {item.grid_num}, {item.price}币)"
                    )
            return
        if not self._is_main_trekker_fully_maxed():
            return
        if _effective_donor_enabled() and Universal650State.shop_visits >= 3:
            return  # 毕业主控的定向饮料由购物循环逐笔复核，避免提前标记已购。
        for item in self.data.items:
            if item.internal_name == "potential_drink" and item.trekker_specified and not item.bought:
                item.bought = True
                logger.info(
                    f"[通用650] 主控「{Universal650State.main_trekker}」Lv.6核心已全满，跳过主控定向特饮 (格子 {item.grid_num}, {item.price}币)"
                )

    def _sync_page_note_tier(self) -> None:
        """统一采样点判档并保持同页稳定：
        - 进店/刷新换页首次判档；
        - 同页单纯买音符期间锁档不抖动；
        - 潜能变化（买特饮/强化）或达到毕业条件时立即重判。
        """
        pot_sig = tuple((p.name, int(p.level)) for p in State.owned_potentials)
        prog = _core_progress()
        just_graduated = (
            not Universal650State.resumed_without_checkpoint
            and Universal650State.potentials_reliable
            and prog.missing >= 0
            and not prog.unopened
            and prog.after_edit == 0
            and self._page_tier != 0
        )
        if self._page_tier is None or pot_sig != self._page_pot_sig or just_graduated:
            tier, reason, info = _resolve_effective_note_tier(
                data=self.data,
                in_shop=True,
                enhanced_this_shop=self.enhanced_this_shop,
            )
            self._page_tier = tier
            self._page_pot_sig = pot_sig
            Universal650State.effective_note_tier = tier
            Universal650State.effective_note_tier_reason = reason
            Universal650State.shop_f19_refreshes_done = self.f19_refreshes_done
            Universal650State.shop_tier_locked_on_page = True
            prof = NOTE_WEIGHT_PROFILES.get(tier, NOTE_WEIGHT_PROFILES[2])
            logger.info(
                f"[通用650] 音符权重判档 | 第{Universal650State.shop_visits}店P{max(1, self.page_index)} | "
                f"N={info['n_lv6']}核 基础={info['base_tier']} -> 有效={tier}({prof.name}, {reason}) | "
                f"D={info['after_edit']} 基准={info['baseline_d']} 领先={info['lead']} 未开={info['unopened']}(T0:{info['unopened_t0']})"
            )
        else:
            Universal650State.effective_note_tier = self._page_tier
            Universal650State.shop_f19_refreshes_done = self.f19_refreshes_done
            Universal650State.shop_tier_locked_on_page = True

    def _update_enhancement_cost(self) -> None:
        if hasattr(self.interactor, "_recognize"):
            node = "星塔_节点_商店_识别强化所需金币_agent"
            ocr_hits = self.interactor._recognize(node)
            if hasattr(self.interactor, "_valid_ocr") and not self.interactor._valid_ocr(node, ocr_hits):
                ocr_hits = []
            self.data.current_enhancement_cost = _parse_enhancement_cost_ocr(ocr_hits)
            return
        super()._update_enhancement_cost()

    def _read_refresh_remaining(self, *, return_box_width: bool = False) -> int | tuple[int, int]:
        if hasattr(self.interactor, "_recognize"):
            node = "星塔_节点_商店_购物_识别可刷新次数_agent"
            ocr_hits = self.interactor._recognize(node)
            if hasattr(self.interactor, "_valid_ocr") and not self.interactor._valid_ocr(node, ocr_hits):
                ocr_hits = []
            return _parse_refresh_remaining_ocr(ocr_hits, return_box_width=return_box_width)
        val = int(self.interactor.get_refresh_remaining() or 0)
        val = val if 0 <= val <= 2 else 0
        return (val, 0) if return_box_width else val

    def _update_refresh_info(self) -> None:
        rem, rem_bw = self._read_refresh_remaining(return_box_width=True)
        if hasattr(self.interactor, "_recognize"):
            node = "星塔_通用_识别刷新花费_agent"
            ocr_hits = self.interactor._recognize(node)
            if hasattr(self.interactor, "_valid_ocr") and not self.interactor._valid_ocr(node, ocr_hits):
                ocr_hits = []
            parsed_cost = _parse_refresh_cost_ocr(ocr_hits)
            cost = parsed_cost if parsed_cost > 0 else 0
        else:
            cost = int(self.interactor.get_refresh_cost() or 0)
        if cost <= 0 and rem > 0 and 0 < rem_bw < 40:
            rem = 0
        self.data.refresh_remaining = rem
        self.data.refresh_cost = cost

    def read_goods_page_info(self) -> None:
        entered = self.interactor.enter_shopping()
        stopping = bool(getattr(getattr(self.interactor.context, "tasker", None), "stopping", False))
        if entered is False or stopping:
            self._entered_shopping_ok = False
            self.data.items = []
            return
        self._entered_shopping_ok = True
        self._update_refresh_info()
        self.update_coin()
        self._update_goods_info()
        self.page_index += 1
        self._page_tier = None
        self._hc_enhanced_first_on_page = False
        Universal650State.shop_tier_locked_on_page = False
        Universal650State.shop_refresh_remaining_last = max(0, int(self.data.refresh_remaining))
        for item in self.data.items:
            _sanitize_shop_item_price(item)
        if not Universal650State.enable_ceiling_core:
            self._mask_unneeded_specified_drinks()

    def _f1_enhance_once(self) -> bool:
        """首店每次只发一次请求。费用与余额未确认时只复读，不重发。"""
        data = self.data
        stream = data._enhancement_calculator._enhancement_cost_stream(
            data.current_enhancement_cost, data.params.initial_enhancement_cost
        )
        expected_coin = data.current_coin - next(stream)
        expected_cost = next(stream)
        if not self._enhance():
            return False  # 本体已累加 enhance_error
        for attempt in range(3):
            if self.interactor.context.tasker.stopping:
                return False
            if attempt:
                time.sleep(0.2)
                self.interactor.update_image()
                self._update_enhancement_cost()
                self.update_coin()
            if data.current_enhancement_cost == expected_cost and data.current_coin == expected_coin:
                return True
        data.enhance_error += 1
        logger.warning(
            f"[通用650] 首店强化后费用/余额未确认，预期 {expected_cost}/{expected_coin}，"
            f"实读 {data.current_enhancement_cost}/{data.current_coin}，停止本店强化"
        )
        return False

    def _run_f1_hypercarry_prephase(self) -> None:
        """第 1 店（5 层）完整偏主控前置阶段：
        可负担的主控定向特饮 (C-price>=E, 仅一次) -> 常规强化 -> 符合预算的 260 档 (实余>=540, 仅一次) -> 重进货架回原循环。
        """
        st = Universal650State
        if self._f1_prephase_done:
            return
        if (
            self.data.shop_type != "regular"
            or st.shop_visits != 1
            or not st.hypercarry_full_mode
            or self.interactor.context.tasker.stopping
        ):
            return
        self._f1_prephase_done = True

        hp = _hypercarry_progress()
        if not (hp.reliable and bool(hp.missing_names)):
            return

        if self.data.current_enhancement_cost < 0:
            self.data.enhance_error += 1
            return

        # 1) 首瓶可负担主控定向特饮（含原价 200 币），优先于更便宜的普通特饮，最多试一次
        if st.hc_enable_f1_spec_drink and not st.f1_spec_drink_attempted:
            cur_coin = int(getattr(self.data, "current_coin", -1) or -1)
            enh_reserve = int(getattr(self.data, "total_enhancement_cost", 0) or 0)
            if cur_coin > 0 and enh_reserve >= 0:
                spec_cands = [
                    it for it in self.data.items
                    if it.internal_name == "potential_drink"
                    and it.trekker_specified
                    and not it.bought
                    and it.price > 0
                    and (cur_coin - int(it.price)) >= enh_reserve
                ]
                if spec_cands:
                    spec_cands.sort(key=lambda it: (it.price, it.grid_num))
                    target = spec_cands[0]
                    st.f1_spec_drink_attempted = True
                    if not st.save_checkpoint():
                        st.f1_spec_drink_attempted = False
                        logger.warning("[通用650] 5层偏主控前置：首瓶定向特饮写盘失败，跳过本次前置购买")
                    else:
                        logger.info(
                            f"[通用650] 5层偏主控前置：优先买主控定向特饮 格子{target.grid_num} "
                            f"({target.price}币, 金币={cur_coin}, 强化预留={enh_reserve})"
                        )
                        bought_ok = shop_pipeline.buy_general(target, self)
                        self._page_tier = None
                        st.shop_tier_locked_on_page = False
                        st.save_checkpoint()
                        logger.info(
                            f"[通用650] 5层首瓶定向特饮尝试完成(结果={'成功' if bought_ok else '失败'}, 余币={self.data.current_coin})"
                        )

        if self.interactor.context.tasker.stopping:
            return
        hp = _hypercarry_progress()
        if not (hp.reliable and bool(hp.missing_names)):
            return

        # 2) 若有可升主控目标且常规强化费用可读，先完成常规强化，再评估唯一一次额外 260 档
        if not self._has_upgradeable_main_target():
            return

        did_enhance = False
        # 0 是免费档。以购买后的首次可负担次数为上限，每档再核实实时条件。
        for _ in range(self.data.total_enhancement_count):
            if (
                self.interactor.context.tasker.stopping
                or self.data.enhance_error
                or self.data.total_enhancement_count <= 0
                or not self._has_upgradeable_main_target()
            ):
                break
            did_enhance = True
            if not self._f1_enhance_once():
                break

        if self.interactor.context.tasker.stopping:
            return
        hp = _hypercarry_progress()
        min_coins_260 = int(st.hc_f1_extra_260_min_coins)
        if (
            st.hc_enable_f1_extra_260
            and not st.f1_extra_260_attempted
            and self.data.enhance_error == 0
            and int(getattr(self.data, "current_enhancement_cost", -1) or -1) == 260
            and int(getattr(self.data, "current_coin", -1) or -1) >= min_coins_260
            and hp.reliable
            and bool(hp.missing_names)
            and self._has_upgradeable_main_target()
        ):
            st.f1_extra_260_attempted = True
            if not st.save_checkpoint():
                st.f1_extra_260_attempted = False
                logger.warning("[通用650] 5层偏主控前置：额外260强化写盘失败，跳过本次额外强化")
            else:
                logger.info(
                    f"[通用650] 5层偏主控前置：触发单次额外260币强化 "
                    f"(实余={self.data.current_coin}>={min_coins_260}, 主控缺卡={len(hp.missing_names)})"
                )
                ok_260 = self._f1_enhance_once()
                did_enhance = True
                st.save_checkpoint()
                logger.info(
                    f"[通用650] 5层额外260强化尝试完成(结果={'成功' if ok_260 else '失败'}, "
                    f"余币={self.data.current_coin}, 下档费用={self.data.current_enhancement_cost})"
                )

        # 3) 若执行过强化（已退回商店主界面），重新进入购物并刷新货架、余额与档位，禁止复用旧坐标或旧购买标记
        if did_enhance and not self.interactor.context.tasker.stopping:
            saved_page_idx = self.page_index
            self.read_goods_page_info()
            self.page_index = max(1, saved_page_idx)

    def _donor_shop_items(self, inventory: _PotentialInventory, progress: CoreProgress | None):
        st = Universal650State
        data = self.data
        if not (_effective_donor_enabled() and st.shop_visits >= 3
                and any(it.internal_name == "potential_drink" and it.trekker_specified and not it.bought
                        for it in data.items) and self._is_main_trekker_fully_maxed()):
            return data.items
        can_supply = _role_can_supply_levels(st.main_trekker, inventory)
        reserve = data.total_enhancement_cost
        if data.should_refresh and inventory.unopened:
            reserve += data.refresh_threshold
        elif data.shop_type == "final" and not data.should_refresh:
            reserve = _final_harmony_floor_reserve(data, progress or _core_progress(inventory=inventory))
        regular = [it for it in data.items if it.internal_name == "potential_drink"
                   and not it.trekker_specified and not it.bought]
        eligible = []
        for item in data.items:
            if item.internal_name == "potential_drink" and item.trekker_specified:
                if (not can_supply or item.price <= 0 or item.price > 100
                        or data.current_coin - item.price < reserve
                        or any(it.price <= item.price for it in regular)):
                    continue
            eligible.append(item)
        return eligible

    def _purchase_order(self, tail: bool):
        if not tail:
            return self.strategies
        # 尾页先买剩余特饮。只复制顺序，保留本体策略实例与购买回调。
        order = list(self.strategies)
        remaining = shop_pipeline.REMAINING_DRINKS_STRATEGY
        order.remove(remaining)
        order.insert(order.index(UNIVERSAL650_MELODY_STRATEGY), remaining)
        return order

    def _shop_plan(self, strategy, items):
        st = Universal650State
        if strategy is UNIVERSAL650_MELODY_STRATEGY and st.enable_harmony_floor and st.shop_visits == 2:
            displaced = []
            strategy.target_item = _universal650_select_melody_item(
                list(self.data.items), self.data, displaced=displaced,
            )
            self._f12_displaced_note = displaced[0] if displaced else None
        elif items is self.data.items:
            return strategy.get_plan(self)
        else:
            strategy.target_item = strategy.filterer(strategy.sorter(list(items)), self.data)
        return strategy

    def _next_purchase(self):
        inventory = facade_attr("_potential_edit_inventory", _potential_edit_inventory)()
        progress = _core_progress(inventory=inventory) if Universal650State.enable_harmony_floor else None
        items = self._donor_shop_items(inventory, progress)
        tail = (self.data.shop_type == "final" and not self.data.should_refresh
                and progress is not None and _shop_harmony_stock(self.data, progress) is not None)
        for strategy in self._purchase_order(tail):
            plan = self._shop_plan(strategy, items)
            if not plan.target_item:
                continue
            if tail and strategy is shop_pipeline.FINAL_REMAINDER_STRATEGY:
                # 零头策略也须保留后续有效强化的全部费用。
                limit = self.data.current_coin - _final_harmony_floor_reserve(self.data, progress)
                if plan.target_item.price > limit:
                    affordable = [it for it in strategy.sorter(items) if it.price <= limit]
                    plan.target_item = strategy.filterer(affordable, self.data)
                    if plan.target_item is None:
                        continue
            return plan
        return None

    @staticmethod
    def _ceiling_buy_item(item, handler: "Universal650ShopHandler") -> bool:
        ok = shop_pipeline.buy_general(item, handler)
        if ok and "melody" in str(getattr(item, "internal_name", "") or ""):
            mid = str(item.internal_name)
            m_obj = handler.data.melodies.get(mid)
            if m_obj is not None and m_obj.count >= 0:
                Universal650State.note_counts[mid] = min(NOTE_COUNT_LIMIT, int(m_obj.count))
            else:
                Universal650State.note_counts[mid] = min(
                    NOTE_COUNT_LIMIT,
                    Universal650State.note_counts.get(mid, 0) + int(getattr(item, "quantity", 0) or 0),
                )
            core_set = set(Universal650State.core_note_ids)
            Universal650State.junk_note_count = sum(
                int(v) for k, v in Universal650State.note_counts.items() if k not in core_set
            )
        handler._sync_notes_to_state()
        return ok

    def _buy_plan_generator(self):
        if Universal650State.enable_ceiling_core:
            while not self.interactor.context.tasker.stopping:
                self._sync_notes_to_state()
                coins_now = max(0, int(self.data.current_coin))
                ref_rem = max(0, int(self.data.refresh_remaining))
                refresh_blocked = (
                    Universal650State.shop_visits in (2, 3)
                    and bool(Universal650State.f19_refresh_pending)
                )
                ledger = build_ledger_from_runtime_state(
                    coins=coins_now,
                    in_shop=True,
                    shop_type=str(self.data.shop_type or ""),
                    shop_refresh_remaining=ref_rem,
                )
                best_it = EconomyEngine(ledger).select_best_shop_item(
                    list(self.data.items),
                    coins_now=coins_now,
                    current_enh_cost=int(self.data.current_enhancement_cost),
                    can_refresh_later=(ref_rem > 0 and not refresh_blocked),
                    refresh_cost=int(self.data.refresh_cost),
                    f19_refreshes_done=int(self.f19_refreshes_done),
                )
                if best_it is None:
                    return
                plan = shop_pipeline.BuyPipeline(
                    name=f"连续冲顶购买_G{best_it.grid_num}",
                    sorter=lambda items: list(items),
                    filterer=lambda _items, _data, target=best_it: target,
                    buyer=self._ceiling_buy_item,
                )
                plan.target_item = best_it
                yield plan
            return
        # 一次只给出一笔购买。购买改变库存、毕业状态及刷新资格后重算。
        while not self.interactor.context.tasker.stopping:
            self._mask_unneeded_specified_drinks()
            self._sync_page_note_tier()
            plan = self._next_purchase()
            if plan is None:
                return
            yield plan

    def execute_buy_plan(self):
        st = Universal650State
        if not st.enable_ceiling_core and st.enable_donor_stop_loss and self.data.shop_type == "final":
            st.donor_shop_context = self.data
        try:
            if not st.enable_ceiling_core:
                self._run_f1_hypercarry_prephase()
            super().execute_buy_plan()
        finally:
            st.donor_shop_context = None
            Universal650State.shop_tier_locked_on_page = False
            self._sync_notes_to_state()

    def _sync_notes_to_state(self) -> None:
        try:
            core_ids = Universal650State.core_note_ids or ([Universal650State.master_note] if Universal650State.master_note else [])
            # 本体初始化库存为 0，只有背包实读才能作为早退依据。
            for mid in core_ids:
                m = self.data.melodies.get(mid)
                if m is not None and m.count >= 0:
                    Universal650State.note_counts[mid] = int(m.count)
        except Exception:
            pass


@AgentServer.custom_action("u650_shop_action")
class Universal650ShopAction(CustomAction):
    """通用 650 商店主动作：5F 无 650 熔断 + 5F 首次自动识别秘纹/协奏 + 12F 进店体检熔断 + 无 19F 终审."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        interactor = facade_attr("ShopInteractor", ShopInteractor)(context)
        shop_type = interactor.check_shop_type()
        # 类型识别失败返回空串。未确认前不得计层、跑体检或覆盖同店快照。
        for _ in range(2):
            if shop_type in ("regular", "final") or context.tasker.stopping:
                break
            time.sleep(0.2)
            interactor.screenshot()
            shop_type = interactor.check_shop_type()
        if context.tasker.stopping:
            return False
        if shop_type not in ("regular", "final"):
            logger.warning("[通用650] 商店类型识别失败，保留当前进度并停止本次购物")
            return False
        prev_stage = Universal650State.shop_stage
        reentering_same_shop = (
            prev_stage in ("in_shop", "pending_exit")
            and Universal650State.shop_visit_type == shop_type
            and Universal650State.shop_visits > 0
        )

        # 上次已完成本店购物与强化、尚未点「上楼/离开星塔」前中断：重入同一商店直接放行离开，绝不重复计层
        if reentering_same_shop and prev_stage == "pending_exit":
            context.override_pipeline({U650_SHOP_ABORT_NODE: {"enabled": False}})
            logger.info(
                f"[通用650] 检测到第 {Universal650State.shop_visits} 店({shop_type})已完成购物待离开，跳过重复计次并直接离开商店"
            )
            return not context.tasker.stopping

        if reentering_same_shop:
            logger.info(
                f"[通用650] 断点续行重入同一商店(第 {Universal650State.shop_visits} 店, {shop_type})，"
                f"保持访问序号与 19F 已用刷新={Universal650State.f19_refreshes_used}"
            )
        coins_before = interactor.get_current_coin()
        if context.tasker.stopping:
            return False

        cold_resume_shop = Universal650State.resumed_without_checkpoint
        if cold_resume_shop and shop_type == "final":
            Universal650State.gamble_650_won = True
            Universal650State.gamble_650_resolved = True
            Universal650State.resumed_without_checkpoint = False
            logger.info("[自动毕业爬塔] 冷启动续行直接命中 20 层最终商店，已自动校准阶段=4并跳过前期早退")

        # 若 650 赌局结果仍未定，用进店金币做最终复核
        if Universal650State.gamble_650_triggered and not Universal650State.gamble_650_resolved:
            won, _ = _evaluate_650_from_coins_u650(coins_before, after_popup=True)
            if won is None and coins_before >= 1100:
                Universal650State.gamble_650_won = True
                Universal650State.gamble_650_resolved = True

        # 650 复核可能自行写盘，待其完成再推进访问序号，避免写出已计次却仍为 idle 的快照。
        if not reentering_same_shop:
            Universal650State.confirm_shop_exited()
            Universal650State.f1_spec_drink_attempted = False
            Universal650State.f1_extra_260_attempted = False
            if shop_type == "final":
                Universal650State.shop_visits = 4
            else:
                Universal650State.shop_visits += 1

        # 5F 未命中/未遇 650 跳过购物直接早退分解（无快照塔内冷启动续行或同店重入时不误杀）
        if (
            Universal650State.enable_650_abort
            and not cold_resume_shop
            and not reentering_same_shop
            and shop_type == "regular"
            and Universal650State.shop_visits == 1
            and not Universal650State.gamble_650_won
        ):
            Universal650State.need_early_abort = True
            Universal650State.abort_reason = "到达5层商店仍未遇到/未命中650赌局"
            logger.info(f"[通用650] {Universal650State.abort_reason}，跳过购物直接退出并分解纪录！")
            context.override_pipeline({U650_SHOP_ABORT_NODE: {"enabled": True}})
            return True

        context.override_pipeline({U650_SHOP_ABORT_NODE: {"enabled": False}})
        data = ShopAction._init_data(context, argv.node_name)
        data.shop_type = shop_type
        handler = facade_attr("Universal650ShopHandler", Universal650ShopHandler)(interactor, data)
        handler.read_shop_page_info()
        if context.tasker.stopping:
            return False

        # 无快照塔内冷启动：首次常规店结合背包音符总量与金币安全推断楼层阶段，并放行本层不误早退
        if cold_resume_shop and shop_type == "regular":
            inferred_visit = _infer_cold_resume_shop_visit(coins_before)
            Universal650State.shop_visits = max(Universal650State.shop_visits, inferred_visit)
            Universal650State.gamble_650_won = True
            Universal650State.gamble_650_resolved = True
            Universal650State.resumed_without_checkpoint = False
            logger.info(
                f"[自动毕业爬塔] 冷启动续行常规商店阶段校准 -> 第 {Universal650State.shop_visits} 次进店 "
                f"(金币={coins_before}, 核心音符={sum(Universal650State.note_counts.get(m, 0) for m in Universal650State.core_note_ids)}枚)"
            )
        # 12F 商店进店天谴体检熔断（无 19F 终审，过 12F 全部打完 20F；冷启动续行或同店重入时不误杀）
        if (
            Universal650State.enable_12f_abort
            and not cold_resume_shop
            and not reentering_same_shop
            and shop_type == "regular"
            and Universal650State.shop_visits == 2
        ):
            should_abort, reason, metrics = _evaluate_12f_checkpoint_universal(
                coins_before, bag_notes_verified=handler.bag_notes_verified
            )
            Universal650State.checkpoint_12f_record = {
                "passed": not should_abort,
                "reason": reason,
                "coins": coins_before,
                "core_grabs": metrics.get("core_grabs"),
                "core_note_sum": metrics.get("core_note_sum"),
                "min_grabs": metrics["eff_min_grabs"],
                "min_notes": metrics["eff_min_notes"],
                "notes_verified": handler.bag_notes_verified,
                "junk_count": len(metrics.get("junk_cards") or []),
                "hypercarry_mode": metrics.get("hypercarry_mode"),
                "main_opened": metrics.get("main_opened"),
                "main_maxed": metrics.get("main_maxed"),
                "main_regular": metrics.get("main_regular"),
                "main_upgradable": metrics.get("main_upgradable"),
                "main_gap": metrics.get("main_gap"),
                "main_padding": metrics.get("main_padding"),
                "note_only_reject": metrics["note_only_reject"],
                "harmony_floor_shadow_pass": metrics["harmony_floor_shadow_pass"],
            }
            Universal650State.trace_add("checkpoint_12f", dict(Universal650State.checkpoint_12f_record))
            if should_abort:
                Universal650State.need_early_abort = True
                Universal650State.abort_reason = f"12层商店体检早退({reason})"
                logger.info(f"[通用650] {Universal650State.abort_reason}，跳过12层购物直接退出并分解重开！")
                context.override_pipeline({U650_SHOP_ABORT_NODE: {"enabled": True}})
                return True
            bp = metrics.get("budget_progress")
            mbp = metrics.get("min_budget_progress")
            bp_str = f"综合进度={bp:.1f}/{mbp:.1f} | " if isinstance(bp, (int, float)) and isinstance(mbp, (int, float)) else ""
            logger.info(
                f"[通用650] 12层商店体检通过 | {bp_str}金币={coins_before} | 核心={metrics['core_grabs']}抓 | "
                f"核心音符={metrics['core_note_sum']}枚 -> 继续冲刺20层"
            )

        # 标记正式进入本店购物阶段并落盘，确保店内任意时点中断重启重入同一商店均不会重复计层
        Universal650State.shop_stage = "in_shop"
        Universal650State.shop_visit_type = shop_type
        Universal650State.save_checkpoint()

        shop_refreshes = 0
        shop_bought: list[dict[str, Any]] = []
        while not interactor.context.tasker.stopping:
            handler.read_goods_page_info()
            if interactor.context.tasker.stopping or not getattr(handler, "_entered_shopping_ok", True):
                break
            handler.reconcile_f19_refresh()
            if interactor.context.tasker.stopping:
                break
            pre_bought = {id(it) for it in handler.data.items if it.bought}
            handler.execute_buy_plan()
            for it in handler.data.items:
                if it.bought and id(it) not in pre_bought:
                    shop_bought.append({"item": it.display_name or it.internal_name, "qty": it.quantity, "price": it.price})
            if interactor.context.tasker.stopping or not handler.can_afford_refresh():
                break
            handler.refresh()
            shop_refreshes += 1

        # 若购物期间收到任务停止请求或进入购物界面失败：保留 shop_stage="in_shop" 不提交离店档位，重入同店可继续完成购物与强化
        if interactor.context.tasker.stopping or not getattr(handler, "_entered_shopping_ok", True):
            Universal650State.shop_tier_locked_on_page = False
            Universal650State.save_checkpoint()
            return False

        handler.enhance_all()
        if interactor.context.tasker.stopping:
            Universal650State.shop_tier_locked_on_page = False
            Universal650State.save_checkpoint()
            return False

        if interactor.back_to_main_page() is False or context.tasker.stopping:
            Universal650State.save_checkpoint()
            return False
        Universal650State.trace_add(
            "shop",
            {
                "visit": Universal650State.shop_visits,
                "type": shop_type,
                "coins_in": coins_before,
                "coins_out": int(getattr(handler.data, "current_coin", -1)),
                "refreshes": shop_refreshes,
                "bought": shop_bought,
                "enh_cost_end": int(getattr(handler.data, "current_enhancement_cost", -1)),
            },
        )
        # 购物与强化完整结束，回到商店主界面待离开：固化离店事件档位，标记 pending_exit 等待离开动作确认
        Universal650State.shop_tier_locked_on_page = False
        eff_t, eff_reason, _ = _resolve_effective_note_tier(data=None, in_shop=False)
        Universal650State.effective_note_tier = eff_t
        Universal650State.effective_note_tier_reason = f"post_shop:{eff_reason}"
        Universal650State.event_note_tier = eff_t
        Universal650State.shop_stage = "pending_exit"
        Universal650State.shop_visit_type = shop_type
        Universal650State.save_checkpoint()
        return True


@AgentServer.custom_action("u650_leave_shop")
class Universal650LeaveShopAction(CustomAction):
    """只提交上楼请求。下一层选牌、事件或最终商店才是离店证据。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        st = Universal650State
        if context.tasker.stopping or not argv.box or st.shop_stage != "pending_exit":
            return False
        x, y, w, h = map(int, argv.box)
        if w <= 0 or h <= 0 or st.shop_leave_attempts >= 2:
            logger.warning("[通用650] 上楼位置无效或重试已达上限，保留待离店状态")
            return False
        st.shop_leave_attempts += 1
        job = context.tasker.controller.post_click(x + w // 2, y + h // 2).wait()
        return job.succeeded and not context.tasker.stopping


def _infer_cold_resume_shop_visit(coins_before: int) -> int:
    """无断点快照从星塔内冷启动首次进入常规商店时，按背包音符总量与金币安全推断楼层阶段 (1=5F, 2=12F, 3=19F)."""
    core_ids = Universal650State.core_note_ids or ([Universal650State.master_note] if Universal650State.master_note else [])
    core_sum = sum(int(Universal650State.note_counts.get(m, 0)) for m in core_ids)
    all_sum = sum(int(v) for v in Universal650State.note_counts.values())
    if core_sum >= 135 or all_sum >= 180:
        return 3
    if core_sum >= 75 or coins_before >= 1650:
        return 2
    return 1
