"""商店特饮/音符购买策略、19 层预算门槛与 20 层协奏尾页组合求解。"""

from __future__ import annotations

import itertools
from typing import Any

from custom.climb_tower.climb_tower_potential.state import State
from custom.climb_tower.climb_tower_shop import pipeline as shop_pipeline

from . import facade_attr, get_u650_logger
from .harmony import (
    NOTE_COUNT_LIMIT,
    HarmonyCoverage,
    _effective_harmony_sum,
    _plan_harmony_coverage,
    _weighted_harmony_sum,
)
from .potential import CoreProgress
from .preset import ALL_MELODY_CN_NAMES
from .progress import (
    NoteWeightProfile,
    _are_final_notes_verified,
    _core_progress,
    _current_core_note_counts_u650,
    _effective_donor_enabled,
    _get_active_note_profile,
    _hypercarry_progress,
    _is_edit_graduated,
    _verified_harmony_counts,
)
from .state import (
    Universal650State,
    _compute_harmonies_from_notes,
    _compute_harmony_sum,
    _plan_note_edit,
)

logger = get_u650_logger()

def _high_price_drink_u650(items: list, data) -> Any:
    """改档可毕业时让原价特饮暂时让位于高收益音符；其余情况沿用原生高价特饮策略."""
    if _is_edit_graduated():
        return None
    return shop_pipeline.all_drink(items, data)


def _post_note_high_price_drink_u650(items: list, data) -> Any:
    """仅改档可毕业状态下，在音符策略选购完毕后用余钱补买原价特饮以节省改档道具/释放改档点."""
    if not _is_edit_graduated():
        return None
    return shop_pipeline.all_drink(items, data)


def _u650_sort_drink(items: list) -> list:
    """12/19 层完整偏主控且主控未开齐并已有补位时，在同一可买折扣类别内优先定向，再按价格升序."""
    st = Universal650State
    if st.hypercarry_full_mode and st.shop_visits in (2, 3):
        hp = _hypercarry_progress()
        if hp.reliable and bool(hp.missing_names) and hp.padding > 0:
            items.sort(key=lambda g: (not g.trekker_specified, g.price, g.grid_num))
            return items
    return shop_pipeline.sort_drink(items)


def _hc_f20_spec_drink_u650(items: list, data) -> Any:
    """20 层完整偏主控且主控仍缺常规开卡时，可负担且保留 E 的定向特饮（含原价与尾页）优先于普通特饮和音符."""
    st = Universal650State
    if not (st.hypercarry_full_mode and st.hc_enable_f20_spec_drink):
        return None
    if getattr(data, "shop_type", "") != "final":
        return None
    hp = _hypercarry_progress()
    if not (hp.reliable and bool(hp.missing_names)):
        return None
    reserved_coin = int(getattr(data, "total_enhancement_cost", 0) or 0)
    cands = [
        it for it in items
        if it.internal_name == "potential_drink"
        and it.trekker_specified
        and not it.bought
        and it.price > 0
        and (int(data.current_coin) - reserved_coin) >= int(it.price)
    ]
    if not cands:
        return None
    cands.sort(key=lambda it: (it.price, it.grid_num))
    return cands[0]


U650_HC_F20_SPEC_DRINK_STRATEGY = shop_pipeline.BuyPipeline(
    name="偏主控20层定向特饮优先策略",
    sorter=lambda items: list(items),
    filterer=_hc_f20_spec_drink_u650,
    buyer=shop_pipeline.buy_general,
)

U650_DRINK_BUY_STRATEGY = shop_pipeline.BuyPipeline(
    name="潜能特饮策略",
    sorter=_u650_sort_drink,
    filterer=shop_pipeline.drink,
    buyer=shop_pipeline.buy_general,
)

U650_HIGH_PRICE_DRINKS_STRATEGY = shop_pipeline.BuyPipeline(
    name="高价特饮策略",
    sorter=_u650_sort_drink,
    filterer=_high_price_drink_u650,
    buyer=shop_pipeline.buy_general,
)

U650_POST_NOTE_HIGH_PRICE_DRINKS_STRATEGY = shop_pipeline.BuyPipeline(
    name="改档毕业后补特饮策略",
    sorter=shop_pipeline.sort_drink,
    filterer=_post_note_high_price_drink_u650,
    buyer=shop_pipeline.buy_general,
)


def _urgent_remaining_drink_u650(items: list, data) -> Any:
    """最后一页：未开卡优先；已开卡按当前有效档位缺口阈值 (6/4/3/2, 0档不插队) 决定是否抢买."""
    if data.shop_type != "final" or data.should_refresh:
        return None
    progress = _core_progress()
    if progress.unopened:
        return shop_pipeline.remaining_drink(items, data)
    profile = _get_active_note_profile(data)
    if progress.after_edit < profile.urgent_drink_gap:
        return None
    return shop_pipeline.remaining_drink(items, data)


URGENT_REMAINING_DRINKS_STRATEGY = shop_pipeline.BuyPipeline(
    name="核心缺口紧急特饮策略",
    sorter=shop_pipeline.sort_drink,
    filterer=_urgent_remaining_drink_u650,
    buyer=shop_pipeline.buy_general,
)


def _grad_base_score_no_h(counts: dict[str, int]) -> int:
    """估算不含协奏加分的毕业态评分基准（音符×15 + 毕业潜能级×60 + 6粉核×180）."""
    st = Universal650State
    n_lv6 = sum(len(v) for v in st.trekker_core_targets.values())
    n_lv1 = sum(len(v) for v in st.trekker_lv1_must_targets.values())
    cur_reg = sum(min(6, int(p.level)) for p in State.owned_potentials if not p.core and p.level > 0)
    grad_reg = max(cur_reg, 6 * n_lv6 + n_lv1)
    return sum(min(NOTE_COUNT_LIMIT, max(0, int(v))) for v in counts.values()) * 15 + grad_reg * 60 + 6 * 180


def _call_plan_note_edit(counts: dict[str, int], *, base_score_no_h: int | None = None):
    fn = facade_attr("_plan_note_edit", _plan_note_edit)
    if base_score_no_h is None:
        return fn(counts)
    try:
        return fn(counts, base_score_no_h=base_score_no_h)
    except TypeError:
        return fn(counts)


def _select_final_notes(
    items: list,
    counts: dict[str, int],
    budget: int,
    *,
    raw_cap: int | None = None,
    edit_cap: int | None = None,
    coverage_stock: dict[str, int] | None = None,
) -> Any:
    """按改档后协奏净增、秘纹档位权重、花费与未改档收益选组合；稳过 9000 彩评后仅给卡池秘纹与 1 级开启拨预算。"""
    profile = _get_active_note_profile()
    eff_raw_cap = int(raw_cap if raw_cap is not None else profile.final_raw_cap)
    eff_edit_cap = int(edit_cap if edit_cap is not None else profile.final_edit_cap)
    st = Universal650State
    weights = st.harmony_weights if len(st.harmony_weights) == len(st.harmonies_spec) else None
    has_mixed_tiers = bool(
        weights and any(w >= 2 for w in weights) and any(w < 2 for w in weights)
    )
    base_raw_lvs = tuple(lv for _, lv in _compute_harmonies_from_notes(counts))
    base = sum(base_raw_lvs)
    base_score_0 = _grad_base_score_no_h(counts) if has_mixed_tiers else None
    before = _call_plan_note_edit(counts, base_score_no_h=base_score_0)
    before_ed_counts = counts | {k: counts.get(k, 0) + d for k, d in before.changes.items()}
    before_ed_lvs = tuple(lv for _, lv in _compute_harmonies_from_notes(before_ed_counts))
    before_w = _weighted_harmony_sum(before_ed_lvs, weights)
    before_eff = _effective_harmony_sum(before_ed_lvs, weights)
    before_raw_eff = _effective_harmony_sum(base_raw_lvs, weights)
    before_rb = base_score_0 is not None and (base_score_0 + int(before.levels) * 120) >= 9000

    best_key = None
    best_meta = (0, 0, 0)
    choice = None
    best_coverage_key = None
    coverage_choice = None
    floor = _shop_harmony_coverage(coverage_stock)
    for size in range(1, len(items) + 1):
        for group in itertools.combinations(items, size):
            cost = sum(it.price for it in group)
            if cost > budget:
                continue
            sim = counts.copy()
            for it in group:
                mid = it.internal_name
                sim[mid] = min(NOTE_COUNT_LIMIT, sim.get(mid, 0) + int(it.quantity))
            sim_raw_lvs = tuple(lv for _, lv in _compute_harmonies_from_notes(sim))
            raw_gain = sum(sim_raw_lvs) - base
            sim_base_0 = _grad_base_score_no_h(sim) if has_mixed_tiers else None
            after = _call_plan_note_edit(sim, base_score_no_h=sim_base_0)
            after_ed_counts = sim | {k: sim.get(k, 0) + d for k, d in after.changes.items()}
            after_ed_lvs = tuple(lv for _, lv in _compute_harmonies_from_notes(after_ed_counts))
            gain = after.levels - before.levels
            w_gain = _weighted_harmony_sum(after_ed_lvs, weights) - before_w
            if has_mixed_tiers and before_rb:
                eff_gain = _effective_harmony_sum(after_ed_lvs, weights) - before_eff
                eff_raw_gain = _effective_harmony_sum(sim_raw_lvs, weights) - before_raw_eff
                cap = max(eff_raw_gain * eff_raw_cap, eff_gain * eff_edit_cap)
                key = (eff_gain, w_gain, gain, -cost, raw_gain, -after.moved)
            else:
                cap = max(raw_gain * eff_raw_cap, gain * eff_edit_cap)
                key = (gain, w_gain, -cost, raw_gain, -after.moved)
            first = min(group, key=lambda it: (-it.price, it.grid_num))
            if floor is not None:
                improvement = _harmony_purchase_gain(floor, coverage_stock, group, prefer_raw_open=True)
                if improvement:
                    raw_open, edit_open, lv2 = floor.goal(st.harmony_floor_lv2_groups)
                    coverage_cap = max(
                        (improvement[0] - raw_open) * eff_raw_cap,
                        max(improvement[1] - edit_open, improvement[2] - lv2) * eff_edit_cap,
                    )
                    coverage_key = (*improvement[:2], improvement[3], improvement[2], improvement[4], key)
                    if cost <= max(cap, coverage_cap) and (
                        best_coverage_key is None or coverage_key > best_coverage_key
                    ):
                        best_coverage_key = coverage_key
                        coverage_choice = first
            if cost > cap:
                continue
            if best_key is None or key > best_key:
                best_key = key
                best_meta = (cost, raw_gain, gain)
                # 先买大包，避免单独重算时剩下的昂贵一包被单级预算拦下。
                choice = first
    if coverage_choice is not None:
        return coverage_choice
    if choice is not None:
        logger.info(
            f"[通用650] 最终页选中 {choice.display_name}×{choice.quantity}（档位={profile.name}, "
            f"上限={eff_raw_cap}/{eff_edit_cap}），组合花费{best_meta[0]}币，协奏直接+{best_meta[1]}，共享15枚改档后净增+{best_meta[2]}"
        )
    return choice


def _f19_next_post_regular_enhance_cost(data) -> int:
    """推算 19 层常规强化 (<=max_enhancement_cost) 执行完后的下一档强化费用（用于判断是否将触发 260 币额外强化）."""
    if int(getattr(data, "enhance_error", 0) or 0) > 0:
        return -1
    cur_cost = getattr(data, "current_enhancement_cost", -1)
    if cur_cost < 0:
        return -1
    reg_cnt = max(0, int(getattr(data, "total_enhancement_count", 0) or 0))
    if reg_cnt == 0:
        return cur_cost
    calc = getattr(data, "_enhancement_calculator", None)
    params = getattr(data, "params", None)
    init_cost = int(getattr(params, "initial_enhancement_cost", 60) or 60) if params is not None else 60
    if calc is not None and hasattr(calc, "_enhancement_cost_stream"):
        stream = calc._enhancement_cost_stream(cur_cost, init_cost)
        for _ in range(reg_cnt):
            next(stream, -1)
        return int(next(stream, -1))
    return -1


def _f19_hypercarry_refresh_blocked(data) -> bool:
    """19 层完整偏主控且主控未开齐时：默认只剩 1 次刷新留给 20 层（可配置全部留给 20 层对照）；开齐或进度不可信不拦."""
    st = Universal650State
    if not (st.hypercarry_full_mode and st.hc_enable_f19_save_refresh):
        return False
    if getattr(data, "shop_type", "") != "regular" or st.shop_visits != 3:
        return False
    hp = _hypercarry_progress()
    if not (hp.reliable and bool(hp.missing_names)):
        return False
    if st.hc_f19_save_all_refreshes:
        return True
    refresh_rem = int(getattr(data, "refresh_remaining", 0) or 0)
    return refresh_rem <= 1


def _would_break_critical_refresh(item, data, budget: int, progress: CoreProgress, profile: NoteWeightProfile) -> bool:
    """保护关键经济门槛（安全垫豁免不等于门槛豁免；三条门槛各自独立判断，绝不相加预留）：
    1) 19 层允许刷新且仍有富余刷新次数且未毕业时，禁止单笔音符把净余额买破 1550 刷新线（若本次不准刷，不为它挡音符）；
    2) 19 层常规强化后将触达 260 币额外强化且仍有可强化潜能时，禁止普通小包把净余额买破 1600 额外强化线（独立于刷新线）；
    3) 20 层仍可刷新且仍有必需卡未开时，禁止单笔音符把余额买破本体 refresh_threshold + total_enhancement_cost。
    """
    st = Universal650State
    refresh_rem = int(getattr(data, "refresh_remaining", 0) or 0)
    if (
        data.shop_type == "regular"
        and st.shop_visits == 3
        and refresh_rem > 0
        and not st.f19_refresh_pending
        and not _f19_hypercarry_refresh_blocked(data)
        and st.shop_f19_refreshes_done < st.f19_max_refreshes
        and profile.tier > 0
        and int(getattr(data, "current_coin", 0) or 0) >= max(0, int(getattr(data, "refresh_cost", 0) or 0))
    ):
        if budget >= st.f19_refresh_min_net_coins and (budget - int(item.price)) < st.f19_refresh_min_net_coins:
            return True

    if (
        data.shop_type == "regular"
        and st.shop_visits == 3
        and profile.tier > 0
        and _f19_next_post_regular_enhance_cost(data) == 260
        and (not State.owned_potentials or any(not p.core and 1 <= p.level < 6 for p in State.owned_potentials))
    ):
        if budget >= 1600 and (budget - int(item.price)) < 1600:
            return True

    if (
        data.shop_type == "final"
        and bool(getattr(data, "should_refresh", False))
        and refresh_rem > 0
        and bool(progress.unopened)
    ):
        ref_thr = getattr(data, "refresh_threshold", None)
        if ref_thr is not None:
            need = int(ref_thr) + int(getattr(data, "total_enhancement_cost", 0) or 0)
            if int(data.current_coin) >= need and (int(data.current_coin) - int(item.price)) < need:
                return True
    return False


def _shop_harmony_stock(data, progress: CoreProgress, *, include_f12: bool = False) -> dict[str, int] | None:
    st = Universal650State
    eligible_visit = st.shop_visits in (3, 4) or (
        include_f12 and st.shop_visits == 2 and data.shop_type == "regular"
    )
    if (st.enable_harmony_floor and eligible_visit and st.potentials_reliable
            and progress.after_edit > 0 and not st.resumed_without_checkpoint
            and getattr(data, "current_enhancement_cost", -1) >= 0):
        return _verified_harmony_counts(data)
    return None


def _shop_harmony_coverage(stock: dict[str, int] | None) -> HarmonyCoverage | None:
    if stock is None:
        return None
    st = Universal650State
    weights = st.harmony_weights if len(st.harmony_weights) == len(st.harmonies_spec) else None
    return _plan_harmony_coverage(
        stock,
        st.harmonies_spec,
        lv2_groups=st.harmony_floor_lv2_groups,
        harmony_weights=weights,
    )


def _should_bypass_harmony_floor_for_low_core_9k(data, core_ids: set[str]) -> bool:
    """精简核队 (base_note_tier<=1，如 10 核光/地队天然少 720 潜能分) 在 19F/20F 刷新前：
    若按当前音符+保守自然掉落估算毕业改档分仍 < 9180，暂不让协奏保底早停卡死音符，避免卡在 8600~8900 痛失彩评。"""
    st = Universal650State
    if (
        not st.enable_harmony_floor
        or st.base_note_tier > 1
        or st.shop_visits not in (3, 4)
        or (data.shop_type == "final" and not data.should_refresh)
        or not st.potentials_reliable
        or not _are_final_notes_verified(core_ids)
    ):
        return False
    stock: dict[str, int] = {}
    for mid, _ in ALL_MELODY_CN_NAMES:
        m = data.melodies.get(mid) if getattr(data, "melodies", None) is not None else None
        val = int(m.count) if (m is not None and m.count >= 0) else int(st.note_counts.get(mid, 0))
        stock[mid] = min(NOTE_COUNT_LIMIT, max(0, val))
    rem_notes = 12 if st.shop_visits == 3 else 0
    plan = facade_attr("_plan_note_edit", _plan_note_edit)(stock)
    proj_grad_score = _grad_base_score_no_h(stock) + rem_notes * 15 + int(plan.levels) * 120
    return proj_grad_score < 9180


def _harmony_purchase_gain(before: HarmonyCoverage, stock: dict[str, int], items, *,
                           prefer_raw_open: bool = False, allow_raw_upgrade: bool = False) -> tuple[int, ...]:
    st = Universal650State
    k = st.harmony_floor_lv2_groups
    sim = stock.copy()
    for item in items:
        mid = item.internal_name
        sim[mid] = min(NOTE_COUNT_LIMIT, sim.get(mid, 0) + item.quantity)
    after = _shop_harmony_coverage(sim)
    old_goal, new_goal = before.goal(k), after.goal(k)
    deficit_gain = before.raw_open_deficit - after.raw_open_deficit
    move_gain = (new_goal == old_goal and after.moved < before.moved
                 and (not prefer_raw_open or before.raw_open_deficit == 0))
    raw_upgrade = allow_raw_upgrade and before.raw_open_deficit > 0 and sum(after.raw) > sum(before.raw)
    if new_goal > old_goal or deficit_gain > 0 or move_gain or raw_upgrade:
        # 缩短原生全开距离，即使该单笔暂未跨级也有收益。
        return (*new_goal, deficit_gain, -after.moved)
    return ()


def _final_harmony_floor_reserve(data, progress: CoreProgress) -> int:
    """尾页按已开且可升级的目标缺级估算有效强化，包含常规上限外的档位。"""
    regular = data.total_enhancement_cost
    if data.enhance_error or data.should_refresh:
        return regular
    unopened_gap = sum(
        1 if name in Universal650State.all_lv1_must_names else 6 for name in progress.unopened
    )
    missing = progress.after_edit if _effective_donor_enabled() else progress.missing
    steps = min(max(0, missing - unopened_gap), data.uncapped_enhancement_count)
    stream = data._enhancement_calculator._enhancement_cost_stream(
        data.current_enhancement_cost, data.params.initial_enhancement_cost,
    )
    return max(regular, sum(itertools.islice(stream, steps)))


def _f12_note_signature(data, item) -> tuple[int, int, str, int, int]:
    return data.refresh_remaining, item.grid_num, item.internal_name, item.quantity, item.price


def _should_cap_surplus_notes_for_9k(data, progress: CoreProgress, core_ids: set[str]) -> bool:
    """9000 彩评悬崖停买保护：核心尚未毕业且背包全音符已核验时，按保守自然掉落估算终局改档分；
    若稳过各阶段安全缓冲线（F5 9700 / F12 9500 / F19 9350 / F20 9180），停止购买溢出音符将金币留给潜能。
    """
    st = Universal650State
    if (
        not st.enable_9k_note_cap
        or not st.potentials_reliable
        or st.resumed_without_checkpoint
        or progress.missing <= 0
        or (not progress.unopened and progress.after_edit <= 0)
        or st.shop_visits not in (1, 2, 3, 4)
        or not _are_final_notes_verified(core_ids)
    ):
        return False

    rem_notes_est = {1: 72, 2: 42, 3: 15, 4: 0}[st.shop_visits]
    rem_levels_est = {1: 42, 2: 24, 3: 10, 4: 4}[st.shop_visits]
    score_buffer = {1: 9700, 2: 9500, 3: 9350, 4: 9180}[st.shop_visits]

    proj_counts: dict[str, int] = {}
    for mid, _ in ALL_MELODY_CN_NAMES:
        m = data.melodies.get(mid) if getattr(data, "melodies", None) is not None else None
        if m is not None and m.count >= 0:
            val = int(m.count)
        else:
            val = int(st.note_counts.get(mid, 0))
        proj_counts[mid] = min(NOTE_COUNT_LIMIT, max(0, val))

    core_list = st.core_note_ids or list(core_ids)
    if rem_notes_est > 0 and core_list:
        per_core = int(round((rem_notes_est * 0.72) / len(core_list)))
        for mid in core_list:
            proj_counts[mid] = min(NOTE_COUNT_LIMIT, proj_counts.get(mid, 0) + per_core)
        extra_other = max(0, rem_notes_est - per_core * len(core_list))
        if extra_other > 0:
            proj_counts["melody_of_stamina"] = min(
                NOTE_COUNT_LIMIT, proj_counts.get("melody_of_stamina", 0) + extra_other
            )

    note_plan = facade_attr("_plan_note_edit", _plan_note_edit)(proj_counts)
    cur_reg = sum(min(6, int(p.level)) for p in State.owned_potentials if not p.core and p.level > 0)
    proj_reg = cur_reg + rem_levels_est
    notes_pts = sum(min(NOTE_COUNT_LIMIT, v) for v in proj_counts.values()) * 15
    proj_score = notes_pts + int(note_plan.levels) * 120 + proj_reg * 60 + 6 * 180
    if proj_score >= score_buffer:
        logger.info(
            f"[通用650] 9000彩评悬崖停买音符(第{st.shop_visits}店)：预计改档终局分={proj_score}>={score_buffer}，"
            f"核心未毕业(缺={progress.after_edit},未开={len(progress.unopened)})，保留金币给潜能"
        )
        return True
    return False


def _universal650_select_melody_item(items: list, data, *, displaced: list | None = None) -> Any:
    """两阶段选音符：
    - 常规页 (5/12/19F 及 20F 仍可刷新页)：按 5 级有效档位、安全垫（45 币五折主干豁免、200 币大包受约束）、关键刷新/额外强化保护与库存短板筛选；
    - 实际尾页 (20F 且 not data.should_refresh 且关键库存已实读验证)：用 15 枚改档求解器按有效档位预算比较整页组合，信息不齐时安全回退常规筛选。
    """
    if data.params.buy_melody_at_final_only and data.shop_type != "final":
        return None

    budget = max(0, int(data.current_coin) - int(data.total_enhancement_cost))
    if budget <= 0:
        return None

    core_list = Universal650State.core_note_ids or ([Universal650State.master_note] if Universal650State.master_note else [])
    if not core_list:
        return None
    core_ids = set(core_list)
    master_id = Universal650State.master_note or core_list[0]
    partner_ids = [m for m in core_list if m != master_id]

    counts = _current_core_note_counts_u650(data)
    core_items = [
        it for it in items
        if it.internal_name in core_ids and not it.bought and it.price > 0
    ]
    if not core_items:
        return None

    profile = _get_active_note_profile(data)
    progress = _core_progress()
    if _should_cap_surplus_notes_for_9k(data, progress, core_ids):
        return None
    st = Universal650State
    f12 = st.enable_harmony_floor and st.shop_visits == 2 and data.shop_type == "regular"
    bypass_hf_9k = _should_bypass_harmony_floor_for_low_core_9k(data, core_ids)
    coverage_stock = None if bypass_hf_9k else _shop_harmony_stock(data, progress, include_f12=f12)
    if f12 and st.f12_deferred_notes:
        core_items = [it for it in core_items if _f12_note_signature(data, it) not in st.f12_deferred_notes]

    if data.shop_type == "final" and not data.should_refresh and _are_final_notes_verified(core_ids):
        if coverage_stock is not None:
            budget = max(0, data.current_coin - _final_harmony_floor_reserve(data, progress))
        # 背包实读的非协奏音符也可转出。未实读的字段不作为免费供体。
        for mid, _ in ALL_MELODY_CN_NAMES:
            if mid not in core_ids:
                if mid in Universal650State.verified_note_ids:
                    m = data.melodies.get(mid) if getattr(data, "melodies", None) is not None else None
                    counts[mid] = m.count if m is not None and m.count >= 0 else Universal650State.note_counts.get(mid, 0)
                else:
                    counts[mid] = 0
        return facade_attr("_select_final_notes", _select_final_notes)(
            core_items,
            counts,
            budget,
            raw_cap=profile.final_raw_cap,
            edit_cap=profile.final_edit_cap,
            coverage_stock=coverage_stock,
        )

    # 阶段一：常规商店 (5/12/19F) 或最终商店仍有刷新 -> 母本音符天花板 × 折扣分档 × 协奏复用频次 × 有效档位
    master_cnt = counts.get(master_id, 0)
    # 防止开局辅助秘纹不送母本音符（例如暗之音前期仅 3~8 枚）把强攻/绝招/幸运等高复用主干音符锁死不买
    eff_master = max(master_cnt, 30 if Universal650State.shop_visits <= 2 else 35)
    freq_map = Universal650State.core_note_freq or {}
    has_backbone = any(v >= 2 for v in freq_map.values())
    backbone_partners = [p for p in partner_ids if not has_backbone or freq_map.get(p, 1) >= 2] or partner_ids
    max_partner = max((counts.get(p, 0) for p in backbone_partners), default=master_cnt)
    backbone_vals = sorted(counts.get(m, 0) for m in ([master_id] + backbone_partners))
    second_lowest = backbone_vals[1] if len(backbone_vals) >= 2 else backbone_vals[0]
    cushion = profile.cushion if data.shop_type == "regular" else (profile.cushion if profile.tier >= 3 else 0)
    lead_cap_80 = profile.backbone_80_lead + (2 if profile.tier == 2 and Universal650State.shop_visits >= 3 else 0)
    eligible: list[Any] = []
    f12_full_price_fringe: list[Any] = []

    for it in core_items:
        if it.price > budget:
            continue
        mid = it.internal_name
        cur = counts.get(mid, 0)
        disc = it.discount
        qty = int(it.quantity)
        if cur >= 75:
            continue
        if _would_break_critical_refresh(it, data, budget, progress, profile):
            continue

        freq = int(freq_map.get(mid, 2 if not has_backbone else 1))
        is_fringe = has_backbone and freq <= 1 and mid != master_id

        # 商品级安全垫检查：45 币五折主干 ×5 豁免安全垫；200 币大包 / 原价 / 八折边缘必检安全垫
        needs_cushion = False
        if qty == 15:
            needs_cushion = True
        elif disc > 0.85:
            needs_cushion = True
        elif is_fringe:
            needs_cushion = (disc > 0.55) or profile.fringe_50_cushion
        elif disc > 0.55:
            needs_cushion = profile.backbone_80_cushion
        if needs_cushion and (budget - it.price) < cushion:
            continue

        if mid == master_id:
            if Universal650State.shop_visits <= 2:
                cap_5 = max(45, min(60, max_partner + 20))
                cap_15 = max(40, min(55, max_partner + 15))
            else:
                cap_5 = max(45, min(68, max_partner + 12))
                cap_15 = max(40, min(55, max_partner + 8))
            if qty == 5:
                if disc <= 0.55:
                    if cur < cap_5:
                        eligible.append(it)
                elif disc <= 0.85:
                    master_80_cap = min(cap_5, max(30, max_partner + 4)) if profile.tier >= 4 else cap_5
                    if cur < master_80_cap:
                        eligible.append(it)
                else:
                    if profile.backbone_full_max == 0:
                        pass
                    elif profile.backbone_full_max > 0:
                        if cur < profile.backbone_full_max and cur <= max(profile.backbone_full_max, max_partner + 5):
                            eligible.append(it)
                    elif cur < 55 and cur <= max(40, max_partner + 5):
                        eligible.append(it)
            elif qty == 15:
                if disc <= 0.55 and cur <= cap_15:
                    eligible.append(it)
                elif data.shop_type == "final" and disc <= 0.85 and cur <= min(55, max(40, max_partner + 5)):
                    eligible.append(it)
        elif is_fringe:
            if qty == 5:
                if disc <= 0.55 and cur <= min(eff_master + 5, profile.fringe_50_max):
                    eligible.append(it)
                elif disc <= 0.85 and profile.fringe_80_max > 0 and cur <= min(eff_master, profile.fringe_80_max):
                    eligible.append(it)
                elif f12 and coverage_stock is not None and 0.85 < disc <= 1 and cur < eff_master:
                    f12_full_price_fringe.append(it)
            elif qty == 15:
                if disc <= 0.55 and profile.tier <= 2 and cur <= min(eff_master, 45):
                    eligible.append(it)
        else:
            if qty == 5:
                if disc <= 0.55:
                    if cur <= eff_master + 10:
                        eligible.append(it)
                elif disc <= 0.85:
                    cap_80 = max(20, eff_master + lead_cap_80) if lead_cap_80 < 0 else (eff_master + lead_cap_80)
                    if cur <= cap_80:
                        eligible.append(it)
                else:
                    if profile.backbone_full_max == 0:
                        pass
                    elif profile.backbone_full_max > 0:
                        cap_full = max(eff_master, profile.backbone_full_max) if profile.tier <= 1 else min(eff_master, profile.backbone_full_max)
                        if cur < cap_full:
                            eligible.append(it)
                    elif cur < eff_master:
                        if Universal650State.shop_visits >= 3 or cur < 30 or cur <= second_lowest:
                            eligible.append(it)
            elif qty == 15:
                if disc <= 0.55:
                    if cur <= eff_master + 8 and cur < 68:
                        eligible.append(it)
                elif data.shop_type == "final" and disc <= 0.85:
                    if cur < eff_master + max(0, lead_cap_80) and cur < 65:
                        eligible.append(it)

    if not eligible:
        return None
    eligible.sort(
        key=lambda it: (
            1 if (has_backbone and int(freq_map.get(it.internal_name, 1)) <= 1 and it.internal_name != master_id) else 0,
            0 if counts.get(it.internal_name, 0) < eff_master else 1,
            it.price / max(1, int(it.quantity)),
            -int(freq_map.get(it.internal_name, 1)),
            counts.get(it.internal_name, 0),
            it.grid_num,
        )
    )
    if coverage_stock is not None:
        coverage = _shop_harmony_coverage(coverage_stock)
        if f12:
            baseline = eligible[0]
            if coverage.raw_open_deficit == 0 or displaced is None:
                return baseline
            # 等价替换沿用原包预算。边缘原价仅在能多补原生全开缺口时参加。
            def rank(it):
                gain = _harmony_purchase_gain(coverage, coverage_stock, [it], prefer_raw_open=True)
                if gain:
                    return gain[3], *gain[:3], gain[4]
                return 0, *coverage.goal(st.harmony_floor_lv2_groups), -coverage.moved

            base_rank = rank(baseline)
            choice, best_rank = baseline, base_rank
            for it in eligible + f12_full_price_fringe:
                if it is baseline or (it.price, it.quantity) != (baseline.price, baseline.quantity):
                    continue
                candidate_rank = rank(it)
                if candidate_rank[0] <= 0 or candidate_rank <= best_rank:
                    continue
                if it in f12_full_price_fringe and candidate_rank[0] <= base_rank[0]:
                    continue
                choice, best_rank = it, candidate_rank
            if choice is not baseline:
                displaced.append(baseline)
            return choice
        k = Universal650State.harmony_floor_lv2_groups
        n_h = len(Universal650State.harmonies_spec)
        if n_h > 0 and coverage.goal(k) == (n_h, n_h, min(k, n_h)):
            # 原生已全开，剩余搬运可以达标，金币留给后续潜能动作。
            return None
        ranked = [(_harmony_purchase_gain(coverage, coverage_stock, [it],
                                         prefer_raw_open=True, allow_raw_upgrade=True), it)
                  for it in eligible]
        gain, choice = max(ranked, key=lambda pair: pair[0])
        if gain:
            return choice
        # 普通页的金币还能带去下一店。最终店有刷新时优先留给潜能。
        return None
    return eligible[0]


def _buy_universal650_melody(item, handler) -> bool:
    bought = shop_pipeline.buy_general(item, handler)
    displaced = getattr(handler, "_f12_displaced_note", None)
    handler._f12_displaced_note = None
    if bought and displaced is not None:
        st = Universal650State
        st.f12_deferred_notes.add(_f12_note_signature(handler.data, displaced))
        logger.info(f"[通用650] 12层同价补缺 {item.internal_name}，延后 {displaced.internal_name}（{item.price}币）")
        handler._sync_notes_to_state()
        st.save_checkpoint()
    return bought


UNIVERSAL650_MELODY_STRATEGY = shop_pipeline.BuyPipeline(
    name="通用动态音符策略",
    sorter=lambda items: list(items),
    filterer=_universal650_select_melody_item,
    buyer=_buy_universal650_melody,
)
