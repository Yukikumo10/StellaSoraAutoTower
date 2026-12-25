"""潜能身份归一化、核心/偏主控进度、五档动态音符权重与 12 层体检。"""

from __future__ import annotations

import re
from typing import Any, NamedTuple

from custom.climb_tower.climb_tower_potential.handler_json import AssistantPriorityHandler
from custom.climb_tower.climb_tower_potential.state import State

from . import facade_attr, get_u650_logger
from .harmony import NOTE_COUNT_LIMIT, _plan_harmony_coverage
from .potential import (
    CoreProgress,
    HypercarryProgress,
    _PotentialInventory,
    _donor_levels,
)
from .preset import MELODY_ID_TO_CN
from .state import Universal650State

logger = get_u650_logger()

def _scaled_f12_note_thresholds(num_core_notes: int) -> tuple[int, int]:
    """按核心音符种数缩放 12 层音符门槛（以 4 核为基准 1.00）：
    - n<=3: 0.96x (冲顶 82 / 常规 58，偏科上限 96 / 86)
    - n==4: 1.00x (冲顶 85 / 常规 60，偏科上限 100 / 90)
    - n>=5 (多核协奏互搏队，掉落分散且边缘音符前期控支出): 按每多 1 核下调 6% (下限 0.88x)
      - n=5 -> 0.94x (冲顶 80 / 常规 56，偏科上限 94 / 85)
      - n=6 -> 0.88x (冲顶 75 / 常规 53，偏科上限 88 / 79)
    """
    n = max(1, int(num_core_notes))
    if n < 4:
        scale = max(0.88, 1.0 - 0.04 * (4 - n))
    elif n > 4:
        scale = max(0.88, 1.0 - 0.06 * (n - 4))
    else:
        scale = 1.0
    min_notes = int(round(Universal650State.f12_min_core_notes * scale))
    skew_cap = int(round(Universal650State.f12_skew_max_note_sum * scale))
    return min_notes, skew_cap


def _evaluate_12f_checkpoint_universal(
    coins: int,
    bag_notes_verified: bool,
) -> tuple[bool, str, dict[str, Any]]:
    if Universal650State.enable_ceiling_core:
        from .ceiling_core import Pruner, build_ledger_from_runtime_state

        st = Universal650State
        orig_verified = st.bag_notes_verified
        st.bag_notes_verified = bool(bag_notes_verified)
        try:
            ledger = build_ledger_from_runtime_state(
                coins=max(0, int(coins)),
                in_shop=True,
                shop_type="regular",
            )
        finally:
            st.bag_notes_verified = orig_verified
        strict = (float(st.f12_min_progress_ratio) / 0.34) if st.f12_min_progress_ratio > 0 else 1.0
        return Pruner(ledger).evaluate_12f(strictness=strict, god_roll_mode=st.god_roll_mode)

    core_grabs = 0
    junk_cards: list[str] = []
    forbidden_hit: list[str] = []
    allowed_names = (
        Universal650State.all_core_target_names
        | Universal650State.all_lv1_must_names
        | Universal650State.optional_names
    )
    for p in State.owned_potentials:
        nm = (p.name or "").strip()
        role = p.trekker.name
        if p.core:
            # 只统计当前已拿到的粉卡，每张 1 抓。
            core_grabs += 1
            continue
        if p.level <= 0:
            continue
        if any(bad in nm for bad in Universal650State.forbidden_names):
            forbidden_hit.append(nm)
        if any(AssistantPriorityHandler._match_potential_name(nm, c)
               for c in Universal650State.trekker_core_targets.get(role, ())):
            core_grabs += max(0, int(p.level))
        elif any(AssistantPriorityHandler._match_potential_name(nm, c)
                 for c in Universal650State.trekker_lv1_must_targets.get(role, ())):
            # 必抓 1 级保机制卡只计 1 抓有效核心进度（多余级仅作改档血包，不虚高核心抓数）
            core_grabs += 1
        elif role and not any(AssistantPriorityHandler._match_potential_name(nm, c) for c in allowed_names):
            junk_cards.append(f"{nm} Lv.{p.level}")

    core_ids = Universal650State.core_note_ids or ([Universal650State.master_note] if Universal650State.master_note else [])
    n_core = len(core_ids)
    core_note_vals = [int(Universal650State.note_counts.get(k, 0)) for k in core_ids]
    core_note_sum = sum(core_note_vals)
    eff_min_notes, eff_skew_cap = _scaled_f12_note_thresholds(n_core) if core_ids else (0, 0)

    # 偏科检查对象：n<=4 时查全部核心音符（单色<=5触发）；n>=5 多核互搏队查主干音符且至少 2 种主干 <=5 才触发，避免单色未掉误杀
    if n_core >= 5 and Universal650State.core_note_freq:
        skew_ids = [m for m in core_ids if Universal650State.core_note_freq.get(m, 0) >= 2] or core_ids
    else:
        skew_ids = core_ids
    skew_pairs = [(m, int(Universal650State.note_counts.get(m, 0))) for m in skew_ids]
    low_skew_pairs = [
        (m, cnt) for m, cnt in skew_pairs
        if cnt <= Universal650State.f12_skew_min_single_note
    ]
    min_skew_needed = 2 if n_core >= 5 else 1

    total_lv6_cores = sum(len(v) for v in Universal650State.trekker_core_targets.values())
    total_lv1_must = sum(len(v) for v in Universal650State.trekker_lv1_must_targets.values())
    max_core_pts = 6 * total_lv6_cores + total_lv1_must
    eff_min_grabs = Universal650State.f12_min_core_grabs
    if 0 < total_lv6_cores < 12:
        eff_min_grabs = max(14, eff_min_grabs - (12 - total_lv6_cores) * 2)

    st = Universal650State
    progress = _core_progress()
    potentials_ready = bool(
        st.potentials_reliable
        and State.owned_potentials
        and all(p.trekker.name for p in State.owned_potentials)
        and max_core_pts > 0
        and progress.after_edit >= 0
    )

    budget_progress: float | None = None
    min_budget_progress: float = round(float(max_core_pts) * float(st.f12_min_progress_ratio), 2) if max_core_pts > 0 else 0.0
    reasons: list[str] = []
    if forbidden_hit:
        reasons.append(f"误抓禁抓陷阱卡({', '.join(forbidden_hit)})")

    if potentials_ready and st.f12_min_progress_ratio > 0:
        # 统一以「12层已落袋的有效核心潜能级数」度量速度与毕业率平衡点：
        # 1) eff_prog = max_core_pts - after_edit（已含 5 点改档供体折算）；
        # 2) 金币按 150 币 ≈ 1 有效级连续折算，避免 5 层提前买特饮花掉星币却被金币线误杀；
        # 3) 核心音符仅在实读且低于 75 枚时按 20 枚 ≈ 1 级轻扣，不靠单科音符一票否决。
        eff_prog = float(max_core_pts - progress.after_edit)
        coin_adj = (
            (float(coins) - float(st.f12_coin_ref)) / max(1.0, float(st.f12_coins_per_level))
            if coins >= 0
            else 0.0
        )
        note_pen = 0.0
        if bag_notes_verified and core_ids and core_note_sum < st.f12_note_floor:
            note_pen = (float(st.f12_note_floor) - float(core_note_sum)) / max(1.0, float(st.f12_notes_per_level))
        budget_progress = eff_prog + coin_adj - note_pen
        if budget_progress < min_budget_progress:
            note_part = f", 核心音符{core_note_sum}枚" if (bag_notes_verified and core_ids) else ""
            reasons.append(
                f"综合进度偏低({budget_progress:.1f}<{min_budget_progress:.1f}/{max_core_pts}, "
                f"改档缺口{progress.after_edit}级, 未开{len(progress.unopened)}张, 星币{coins}{note_part})"
            )

    note_only_reject = False
    shadow_pass = False

    hp = _hypercarry_progress()
    metrics = {
        "core_grabs": core_grabs,
        "coins": coins,
        "core_note_sum": core_note_sum,
        "core_note_count": n_core,
        "eff_min_notes": eff_min_notes,
        "eff_skew_cap": eff_skew_cap,
        "eff_min_grabs": eff_min_grabs,
        "max_core_pts": max_core_pts,
        "after_edit": progress.after_edit,
        "unopened": len(progress.unopened),
        "budget_progress": round(budget_progress, 2) if budget_progress is not None else None,
        "min_budget_progress": min_budget_progress,
        "junk_cards": junk_cards,
        "note_only_reject": note_only_reject,
        "harmony_floor_shadow_pass": shadow_pass,
        "hypercarry_mode": (
            "full" if Universal650State.hypercarry_full_mode
            else ("light" if Universal650State.hypercarry_light_mode else "normal")
        ),
        "main_opened": hp.opened,
        "main_maxed": hp.maxed,
        "main_regular": hp.regular,
        "main_upgradable": hp.upgradable,
        "main_gap": hp.main_gap,
        "main_padding": hp.padding,
    }
    return bool(reasons), "；".join(reasons), metrics


def _current_core_note_counts_u650(data) -> dict[str, int]:
    counts: dict[str, int] = {}
    melodies = getattr(data, "melodies", None)
    core_ids = Universal650State.core_note_ids or ([Universal650State.master_note] if Universal650State.master_note else [])
    for mid in core_ids:
        m = melodies.get(mid) if melodies is not None else None
        if m is not None and m.count >= 0:
            counts[mid] = int(m.count)
        else:
            counts[mid] = int(Universal650State.note_counts.get(mid, 0))
    return counts


def _potential_identity(name: str, trekker: str, core: bool) -> tuple[str, str, bool]:
    """只有在名册能唯一定位时，才给未识别归属的潜能补上角色。"""
    name = (name or "").strip()
    roster = Universal650State.decoded_preset.get("trekkers", [])
    pools = [
        (t["name"], t.get("pink_cores" if core else "all_normals", ())) for t in roster
        if not trekker or t["name"] == trekker
    ]
    exact = [(role, name) for role, pool in pools if name in pool]
    if exact:
        matches = exact
    else:
        matches = [(role, n) for role, pool in pools for n in pool
                   if name and AssistantPriorityHandler._match_potential_name(name, n)]
    if len(matches) == 1:
        trekker, name = matches[0]
    return trekker, name, core


def _normalize_owned_potentials() -> None:
    pots = State.owned_potentials
    identified = {}
    unique = []
    for entry in pots:
        key = _potential_identity(entry.name, entry.trekker.name or "", entry.core)
        role, name, _ = key
        if role and name:
            previous = identified.get(key)
            if previous is not None:
                previous.level = max(previous.level, entry.level)
                previous.recommended_level = max(previous.recommended_level, entry.recommended_level)
                logger.info(f"[通用650] 合并重复持有潜能 {role}/{name} Lv.{previous.level}")
                continue
            entry.trekker.name, entry.name = role, name
            identified[key] = entry
        unique.append(entry)
    pots.potentials = unique


def _potential_edit_inventory() -> _PotentialInventory:
    """以归一化后的角色与卡名为键，供结算和选牌共用。"""
    st = Universal650State
    levels = {}
    for p in State.owned_potentials:
        if not p.core and p.trekker.name and p.level > 0:
            key = p.trekker.name, p.name
            levels[key] = max(p.level, levels.get(key, 0))
    gaps = {}
    unopened = {}
    for targets, goal in ((st.trekker_core_targets, 6), (st.trekker_lv1_must_targets, 1)):
        for tk, names in targets.items():
            for name in names:
                lv = levels.get((tk, name), 0)
                gap = max(0, goal - max(0, lv))
                if lv <= 0:
                    unopened[tk, name] = gap
                elif gap:
                    gaps[tk, name] = gap
    # 改档供体包含已确认的预设外常规潜能。按本角色名册校验，排除 OCR 未匹配卡。
    regular_cards = {(t["name"], name) for t in st.decoded_preset.get("trekkers", ())
                     for name in t.get("all_normals", ())}
    surplus = {
        (tk, name): _donor_levels(level) for (tk, name), level in levels.items()
        if 1 < level <= 6 and (tk, name) in regular_cards
        and not any(bad in name for bad in st.forbidden_names)
        and name not in st.trekker_core_targets.get(tk, ())
    }
    return _PotentialInventory(levels, gaps, unopened, surplus)


def _core_progress(*, suggest: bool = False, inventory: _PotentialInventory | None = None) -> CoreProgress:
    """只计算不牺牲其他必需潜能的改档点。结算时额外生成一组转移明细。"""
    st = Universal650State
    if not State.owned_potentials or not (st.trekker_core_targets or st.trekker_lv1_must_targets):
        return CoreProgress(-1, (), 0, -1, {})
    if inventory is None:
        inventory = facade_attr("_potential_edit_inventory", _potential_edit_inventory)()
    levels, gaps, unopened, surplus = inventory
    missing = sum(gaps.values()) + sum(unopened.values())
    movable = inventory.movable
    used = inventory.transferable
    changes = {}
    retained = None
    if suggest and not unopened and missing == used:
        optionals = {(t["name"], name) for t in st.decoded_preset.get("trekkers", ())
                     for name, _ in t["optionals"] if not any(bad in name for bad in st.forbidden_names)}
        optional_levels = sum(levels.get(key, 0) for key in optionals)
        retained = optional_levels - max(0, used - sum(value for key, value in surplus.items() if key not in optionals))
    if suggest and used:
        def label(key):
            tk, name = key
            return f"{tk}/{name}" if sum(n == name for _, n in (*surplus, *gaps)) > 1 else name

        # 优先转出机制卡多余等级和低优先级替补，补心标，再按预设顺序补其他目标。
        left = used
        for key in sorted(surplus, key=lambda k: st.optional_level_map.get(k[1], 0)):
            moved = min(left, surplus[key])
            changes[label(key)] = -moved
            left -= moved
            if not left:
                break
        left = used
        for key in sorted(gaps, key=lambda k: k[1] not in st.t0_core_targets.get(k[0], ())):
            moved = min(left, gaps[key])
            changes[label(key)] = moved
            left -= moved
            if not left:
                break

    # Stage B (enable_ceiling_core): 核心已全开且补满后，将剩余 5 点改档预算从无损供体/低标备选转入高标未满备选
    if suggest and st.enable_ceiling_core and not unopened and missing == used and (5 - used) > 0:
        opt_marks = {
            (t["name"], name): int(mark)
            for t in st.decoded_preset.get("trekkers", ())
            for name, mark in t["optionals"]
            if not any(bad in name for bad in st.forbidden_names)
        }
        lv1_must_keys = {
            (tk, name)
            for tk, names in st.trekker_lv1_must_targets.items()
            for name in names
            if not any(bad in name for bad in st.forbidden_names)
        }
        sim_lvs = dict(levels)
        # Apply Stage A donor deductions to sim_lvs first
        left_a = used
        for key in sorted(surplus, key=lambda k: st.optional_level_map.get(k[1], 0)):
            if left_a <= 0:
                break
            mv = min(left_a, surplus[key])
            sim_lvs[key] = sim_lvs.get(key, 1) - mv
            left_a -= mv

        def _donor_rank(k: tuple[str, str]) -> float:
            if k in lv1_must_keys:
                return 0.0
            if k in opt_marks:
                return 0.22 + 0.135 * max(1, min(5, opt_marks[k]))
            return 0.05

        all_opt_keys = set(opt_marks) | set(surplus) | set(gaps)

        def _label_b(key: tuple[str, str]) -> str:
            tk, name = key
            return f"{tk}/{name}" if sum(n == name for _, n in all_opt_keys) > 1 else name

        rem_b = 5 - used
        while rem_b > 0:
            c_donors = [
                (_donor_rank(k), k)
                for k, lv in sim_lvs.items()
                if lv > 1
                and k[1] not in st.trekker_core_targets.get(k[0], ())
                and not any(bad in k[1] for bad in st.forbidden_names)
            ]
            c_recips = [
                (0.22 + 0.135 * max(1, min(5, m)), k)
                for k, m in opt_marks.items()
                if 1 <= sim_lvs.get(k, 0) < 6
            ]
            if not c_donors or not c_recips:
                break
            c_donors.sort(key=lambda row: (row[0], row[1]))
            c_recips.sort(key=lambda row: (-row[0], row[1]))
            d_val, d_k = c_donors[0]
            r_val, r_k = c_recips[0]
            if d_k == r_k or r_val <= d_val + 1e-6:
                break
            mv = min(rem_b, sim_lvs[d_k] - 1, 6 - sim_lvs[r_k])
            if mv <= 0:
                break
            sim_lvs[d_k] -= mv
            sim_lvs[r_k] += mv
            rem_b -= mv
            changes[_label_b(d_k)] = changes.get(_label_b(d_k), 0) - mv
            changes[_label_b(r_k)] = changes.get(_label_b(r_k), 0) + mv
        changes = {k: v for k, v in changes.items() if v != 0}
        retained = sum(sim_lvs.get(k, 0) for k in opt_marks)

    return CoreProgress(missing, tuple(name for _, name in unopened), movable, missing - used, changes, retained)


def _donor_inventory_reliable(*, allow_empty: bool = False) -> bool:
    st = Universal650State
    return (st.potentials_reliable and (allow_empty or bool(State.owned_potentials))
            and not st.resumed_without_checkpoint
            and all(p.trekker.name in st.trekker_order for p in State.owned_potentials))


def _effective_donor_enabled() -> bool:
    st = Universal650State
    return st.enable_donor_stop_loss and st.donor_effective_cap and _donor_inventory_reliable()


def _role_can_supply_levels(role: str, inventory: _PotentialInventory) -> bool:
    """判断是否有安全的供体升级或开卡机会，实际收益在选牌时复核。"""
    st = Universal650State
    if inventory.missing_for(role):
        return False
    if not inventory.donor_gain(1, 2):
        return False
    free_slot = inventory.free_slots(role, st.main_trekker) > 0
    for t in st.decoded_preset.get("trekkers", []):
        if t["name"] != role:
            continue
        for name, _ in t["optionals"]:
            if any(bad in name for bad in st.forbidden_names):
                continue
            level = inventory.levels.get((role, name), 0)
            if 0 < level < 6 or (not level and free_slot):
                return True
    return False


def _missing_core_levels_u650() -> int:
    return _core_progress().missing


class NoteWeightProfile(NamedTuple):
    tier: int                  # 0=已毕业, 1=精简(<=10核), 2=均衡(11~12核), 3=高负载(13核), 4=重核(>=14核)
    name: str
    cushion: int               # 常规店潜能安全垫（币）
    final_raw_cap: int         # 尾页直接升档预算（币/级）
    final_edit_cap: int        # 尾页改档净增预算（币/级）
    urgent_drink_gap: int      # 全开卡后尾页剩余特饮优先缺口（改档后）
    backbone_80_lead: int      # 八折主干相对 eff_master 的允许超前量
    backbone_full_max: int     # 原价主干上限（0=跳过，-1=沿用 eff_master 均衡基线）
    fringe_80_max: int         # 八折边缘上限（0=跳过）
    fringe_50_max: int         # 五折边缘上限
    fringe_50_cushion: bool    # 45币五折边缘是否受安全垫约束
    backbone_80_cushion: bool  # 72币八折主干是否受安全垫约束
    event108_paid_mode: str    # aggressive / normal / backbone_only / strict
    event108_junk_cap: int     # Event108 90币随机音符杂音符上限
    event103_keep_coins: int   # Event103 过5层店保留音符金币线


NOTE_WEIGHT_PROFILES: dict[int, NoteWeightProfile] = {
    0: NoteWeightProfile(
        tier=0, name="已毕业", cushion=0, final_raw_cap=400, final_edit_cap=320, urgent_drink_gap=99,
        backbone_80_lead=6, backbone_full_max=55, fringe_80_max=45, fringe_50_max=55,
        fringe_50_cushion=False, backbone_80_cushion=False,
        event108_paid_mode="aggressive", event108_junk_cap=25, event103_keep_coins=1200,
    ),
    1: NoteWeightProfile(
        tier=1, name="精简", cushion=120, final_raw_cap=360, final_edit_cap=280, urgent_drink_gap=6,
        backbone_80_lead=4, backbone_full_max=45, fringe_80_max=35, fringe_50_max=55,
        fringe_50_cushion=False, backbone_80_cushion=False,
        event108_paid_mode="aggressive", event108_junk_cap=20, event103_keep_coins=1500,
    ),
    2: NoteWeightProfile(
        tier=2, name="均衡", cushion=200, final_raw_cap=320, final_edit_cap=240, urgent_drink_gap=4,
        backbone_80_lead=2, backbone_full_max=-1, fringe_80_max=0, fringe_50_max=55,
        fringe_50_cushion=False, backbone_80_cushion=False,
        event108_paid_mode="normal", event108_junk_cap=20, event103_keep_coins=1800,
    ),
    3: NoteWeightProfile(
        tier=3, name="高负载", cushion=280, final_raw_cap=280, final_edit_cap=200, urgent_drink_gap=3,
        backbone_80_lead=0, backbone_full_max=28, fringe_80_max=0, fringe_50_max=35,
        fringe_50_cushion=True, backbone_80_cushion=False,
        event108_paid_mode="backbone_only", event108_junk_cap=15, event103_keep_coins=2100,
    ),
    4: NoteWeightProfile(
        tier=4, name="重核", cushion=360, final_raw_cap=240, final_edit_cap=160, urgent_drink_gap=2,
        backbone_80_lead=-4, backbone_full_max=0, fringe_80_max=0, fringe_50_max=25,
        fringe_50_cushion=True, backbone_80_cushion=True,
        event108_paid_mode="strict", event108_junk_cap=10, event103_keep_coins=2400,
    ),
}

# 同构筑同阶段离店后改档缺口中位数基准（按 (构筑键=(属性, 三人Lv.6核数分布), 商店阶段) 精确索引；
# 目前仅水队 5/5/3 经 18 局通关样本标定 12/19 层，20 层与其他构筑无可靠基准时自动回退基础档）
NOTE_TIER_POST_SHOP_BASELINE_D: dict[tuple[tuple[str, tuple[int, ...]], int], float] = {
    (("水", (5, 5, 3)), 2): 41.5,
    (("水", (5, 5, 3)), 3): 24.0,
}


def _parse_valid_note_tier(raw: Any) -> int | None:
    """严格校验持久化档位：仅接受有效档位表内的非布尔整数 (0..4)，拒绝 bool / float / str / dict / 越界值."""
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return raw if raw in NOTE_WEIGHT_PROFILES else None


def _current_build_key() -> tuple[str, tuple[int, ...]]:
    """构造当前预设的构筑签名 (主控属性, (主控Lv6核数, 援护1Lv6核数, 援护2Lv6核数))."""
    st = Universal650State
    shape = tuple(len(st.trekker_core_targets.get(tn, [])) for tn in st.trekker_order)
    return (st.element, shape)


def _count_total_lv6_cores() -> int:
    """按旅人逐张汇总禁抓过滤后的 Lv.6 目标数 N（避免跨旅人同名通用潜能在 set 中被去重少算）."""
    return sum(len(v) for v in Universal650State.trekker_core_targets.values())


def _compute_base_note_tier() -> int:
    """按禁抓过滤后的全队 Lv.6 核心数 N 决定基础档 (1=<=10, 2=11~12, 3=13, 4=>=14)."""
    n_lv6 = _count_total_lv6_cores()
    if n_lv6 <= 0:
        return 2
    if n_lv6 <= 10:
        tier = 1
    elif n_lv6 <= 12:
        tier = 2
    elif n_lv6 == 13:
        tier = 3
    else:
        tier = 4
    return tier


def _compute_hypercarry_mode() -> tuple[bool, bool, bool, tuple[int, int, int]]:
    """按禁抓过滤后的常规 Lv.6 目标数 (M, A, B) 派生偏主控模式（粉卡、Lv.1♥、替补不计）."""
    st = Universal650State
    if len(st.trekker_order) < 3 or not st.main_trekker or st.trekker_order[0] != st.main_trekker:
        return False, False, False, (0, 0, 0)
    m = len(st.trekker_core_targets.get(st.trekker_order[0], []))
    a = len(st.trekker_core_targets.get(st.trekker_order[1], []))
    b = len(st.trekker_core_targets.get(st.trekker_order[2], []))
    shape = (m, a, b)
    if m >= 7:
        return True, True, False, shape
    if m == 6 and m >= 2 * (a + b):
        return True, False, True, shape
    return False, False, False, shape


def _hypercarry_progress() -> HypercarryProgress:
    """无副作用的单一主控进度计算入口：按角色与规范卡名去重，绝不借用其他角色同名牌推断主控开齐或腾位."""
    st = Universal650State
    main_tk = st.main_trekker
    main_targets = list(st.trekker_core_targets.get(main_tk, []))
    main_lv1_must = list(st.trekker_lv1_must_targets.get(main_tk, []))

    trekkers = (st.decoded_preset or {}).get("trekkers") or []
    main_info = next((t for t in trekkers if t.get("name") == main_tk), None)
    main_normals_pool: list[str] = list((main_info or {}).get("all_normals") or [])
    main_pinks_pool: list[str] = list((main_info or {}).get("pink_cores") or [])
    other_normals_pool: list[str] = []
    for t in trekkers:
        if t.get("name") != main_tk:
            other_normals_pool.extend(t.get("all_normals") or [])

    reliable = bool(st.potentials_reliable) and not bool(st.resumed_without_checkpoint) and bool(main_tk) and bool(main_info)

    def _canonical_in_pool(raw_name: str, pool: list[str]) -> str | None:
        if not raw_name or not pool:
            return None
        for cname in pool:
            if raw_name == cname:
                return cname
        hits = [cname for cname in pool if AssistantPriorityHandler._match_potential_name(raw_name, cname)]
        if len(hits) == 1:
            return hits[0]
        return None

    main_regular_levels: dict[str, int] = {}
    for p in State.owned_potentials:
        lv = int(getattr(p, "level", 0) or 0)
        if getattr(p, "core", False) or lv <= 0:
            continue
        raw_nm = str(getattr(p, "name", "") or "").strip()
        if not raw_nm:
            reliable = False
            continue
        tk_obj = getattr(p, "trekker", None)
        tk_name = str(getattr(tk_obj, "name", "") or "").strip() if tk_obj is not None else ""
        tk_is_main = bool(getattr(tk_obj, "is_main", False)) if tk_obj is not None else False

        belongs_to_main = False
        if tk_name:
            if tk_name == main_tk:
                belongs_to_main = True
            else:
                continue
        else:
            in_main = _canonical_in_pool(raw_nm, main_normals_pool)
            in_other = _canonical_in_pool(raw_nm, other_normals_pool)
            if in_main is not None and in_other is None:
                belongs_to_main = True
            elif in_other is not None and in_main is None:
                continue
            elif tk_is_main:
                belongs_to_main = True
            else:
                # 归属不明（跨角色同名缺角色归属或未知卡缺角色归属）：标记不可信，绝不误判开齐或腾位
                reliable = False
                continue

        if not belongs_to_main:
            continue
        # 防粉卡误标 rarity="" 混入常规位
        if _canonical_in_pool(raw_nm, main_pinks_pool) is not None and _canonical_in_pool(raw_nm, main_normals_pool) is None:
            continue

        canon = _canonical_in_pool(raw_nm, main_normals_pool) or re.sub(r"\W", "", raw_nm) or raw_nm
        main_regular_levels[canon] = max(main_regular_levels.get(canon, 0), min(6, lv))

    opened = 0
    maxed = 0
    missing_names: list[str] = []
    lv6_gap = 0
    for cname in main_targets:
        lv = main_regular_levels.get(cname, 0)
        if lv <= 0:
            # 容错：规范名键未直接命中时仅在主控已去重常规池内二次匹配
            for k, v in main_regular_levels.items():
                if AssistantPriorityHandler._match_potential_name(k, cname) or AssistantPriorityHandler._match_potential_name(cname, k):
                    lv = max(lv, v)
        if lv >= 1:
            opened += 1
        else:
            missing_names.append(cname)
        if lv >= 6:
            maxed += 1
        lv6_gap += max(0, 6 - lv)

    missing_lv1_must: list[str] = []
    for mname in main_lv1_must:
        lv = main_regular_levels.get(mname, 0)
        if lv <= 0:
            for k, v in main_regular_levels.items():
                if AssistantPriorityHandler._match_potential_name(k, mname) or AssistantPriorityHandler._match_potential_name(mname, k):
                    lv = max(lv, v)
        if lv <= 0:
            missing_lv1_must.append(mname)

    regular = len(main_regular_levels)
    upgradable = sum(1 for lv in main_regular_levels.values() if 1 <= lv < 6)
    padding = max(0, 3 - upgradable) if regular >= 6 else 0
    main_gap = lv6_gap + len(missing_lv1_must)
    has_any_target = bool(main_targets or main_lv1_must)
    main_full = has_any_target and main_gap == 0 and not missing_lv1_must
    return HypercarryProgress(
        opened=opened,
        maxed=maxed,
        missing_names=tuple(missing_names),
        missing_lv1_must=tuple(missing_lv1_must),
        regular=regular,
        upgradable=upgradable,
        padding=padding,
        main_gap=main_gap,
        main_full=main_full,
        reliable=reliable,
    )


def _is_hypercarry_main_unopened() -> bool:
    """极端偏主控构筑（完整模式 M >= 7，如光队尘沙 7/2/1）在主控常规 Lv.6 目标尚未全部开卡前保护开卡机会，
    避免按全队总数 <=10 核误走精简档的积极音符策略；轻度模式 (6/2/1) 不扩大原音符保护范围。"""
    st = Universal650State
    if not st.hypercarry_full_mode:
        return False
    hp = _hypercarry_progress()
    if not hp.reliable:
        return True
    return bool(hp.missing_names)


def _initial_effective_note_tier(base_tier: int) -> int:
    if base_tier < 2 and _is_hypercarry_main_unopened():
        return 2
    return base_tier


def _count_unopened_t0_cores(progress: CoreProgress | None = None) -> int:
    st = Universal650State
    if not st.has_lv6_tier_split:
        return 0
    prog = progress if progress is not None else _core_progress()
    if prog.missing < 0 or not prog.unopened:
        return 0
    unopened_set = set(prog.unopened)
    return sum(
        1
        for t0s in st.t0_core_targets.values()
        for cname in t0s
        if cname in unopened_set
    )


def _get_stage_baseline_d(
    n_lv6: int,
    shop_visits: int,
    data=None,
    *,
    in_shop: bool = False,
    enhanced_this_shop: bool = False,
) -> float | None:
    """按 (构筑键, 商店阶段) 精确读取同阶段改档缺口基准 D；绝不跨楼层（如 20 层借用 19 层）或跨构筑套用。
    若在店内尚未强化，加上本店剩余常规强化期望有效增量以对齐时点。"""
    build_key = _current_build_key()
    overrides = Universal650State.stage_baseline_d_overrides
    if (build_key, shop_visits) in overrides:
        base_d = float(overrides[(build_key, shop_visits)])
    elif (n_lv6, shop_visits) in overrides:
        base_d = float(overrides[(n_lv6, shop_visits)])
    elif (build_key, shop_visits) in NOTE_TIER_POST_SHOP_BASELINE_D:
        base_d = float(NOTE_TIER_POST_SHOP_BASELINE_D[(build_key, shop_visits)])
    else:
        return None
    if in_shop and data is not None and int(getattr(data, "enhance_error", 0) or 0) == 0:
        enh_cnt = min(4, max(0, int(getattr(data, "total_enhancement_count", 0) or 0)))
        if enh_cnt > 0:
            per_enh = 1.35 if Universal650State.enhance_plus2_count < 5 else 1.0
            base_d += enh_cnt * per_enh
    return base_d


def _resolve_effective_note_tier(
    data=None,
    *,
    in_shop: bool = False,
    enhanced_this_shop: bool = False,
) -> tuple[int, str, dict[str, Any]]:
    """方案 B（4 基础档 + 独立 0 档毕业）：
    - 仅确认潜能状态完整可信 (potentials_reliable)、全必需卡已开且 D==0 时进入 0 档；
    - 极端偏主控 (>=7 核) 在主控未开齐前不降到 1 档；
    - 5 层保持基础档；12/19 层（及未来标定的同阶段）仅存在同构筑同阶段基准时，按 L = baseline_D - D 相对基础档平移至多 ±1 档（限制在 1~4，绝不累积、绝不进 0 档）；
    - 20 层不跨阶段借用 19 层基准；无匹配基准时安全回退基础档。
    """
    st = Universal650State
    base_tier = _compute_base_note_tier()
    st.base_note_tier = base_tier
    n_lv6 = _count_total_lv6_cores()
    progress = _core_progress()
    unopened_t0 = _count_unopened_t0_cores(progress)
    info: dict[str, Any] = {
        "n_lv6": n_lv6,
        "build_key": _current_build_key(),
        "base_tier": base_tier,
        "missing": progress.missing,
        "after_edit": progress.after_edit,
        "unopened": len(progress.unopened),
        "unopened_t0": unopened_t0,
        "baseline_d": None,
        "lead": None,
    }

    # 冷启动/潜能清单不完整：退回基础档（兼顾偏主控保护），绝不判落后或毕业
    if progress.missing < 0 or st.resumed_without_checkpoint or not st.potentials_reliable:
        eff = _initial_effective_note_tier(base_tier)
        reason = "hypercarry_guard" if eff != base_tier else "base_unreliable"
        return eff, reason, info

    # 毕业判定：全必需卡已开且改档后缺口为 0（区分为原生毕业 / 改档可毕业）
    if not progress.unopened and progress.after_edit == 0:
        reason = "native_graduated" if progress.missing == 0 else "edit_graduated"
        return 0, reason, info

    # 极端偏主控构筑主控尚未开齐：保底均衡档 (>=2)
    hypercarry_guard = _is_hypercarry_main_unopened()
    if st.shop_visits <= 1:
        eff = max(2, base_tier) if hypercarry_guard else base_tier
        return eff, ("hypercarry_guard" if eff != base_tier else "f5_base"), info

    # 严格按当前实际商店阶段匹配同构筑基准（20 层 shop_visits==4 不借用 19 层基准）
    baseline_d = _get_stage_baseline_d(
        n_lv6,
        st.shop_visits,
        data=data if st.shop_visits in (2, 3) else None,
        in_shop=in_shop and st.shop_visits in (2, 3),
        enhanced_this_shop=enhanced_this_shop,
    )
    info["baseline_d"] = baseline_d
    if baseline_d is None:
        eff = max(2, base_tier) if hypercarry_guard else base_tier
        return eff, ("hypercarry_guard" if eff != base_tier else "no_baseline"), info

    lead = baseline_d - float(progress.after_edit)
    info["lead"] = round(lead, 2)
    if lead >= 3.0:
        eff = max(1, base_tier - 1)
        reason = "ahead"
    elif lead <= -3.0:
        eff = min(4, base_tier + 1)
        reason = "behind"
    else:
        eff = base_tier
        reason = "on_pace"

    if hypercarry_guard and eff < 2:
        eff = 2
        reason = "hypercarry_guard"
    return eff, reason, info


def _get_event_note_profile() -> NoteWeightProfile:
    """事件节点 (Event 103 / 108) 严格沿用最近一次可信离店档位（未离店或旧快照无值时用初始基础档），绝不拿过期楼层基准现场重判或改写档位."""
    st = Universal650State
    tier = st.event_note_tier if st.event_note_tier is not None else _initial_effective_note_tier(st.base_note_tier)
    return NOTE_WEIGHT_PROFILES.get(tier, NOTE_WEIGHT_PROFILES[2])


def _get_active_note_profile(data=None) -> NoteWeightProfile:
    """获取商店内生效的离散音符权重档位：
    - 同页商店锁档时直接沿用已判档，避免连续买音符反复切档；
    - 独立调用且传入 shop data 时实时判档；
    - 商店外调用 (data is None) 仅读取已保存档位，不重跑楼层基准。
    """
    st = Universal650State
    if st.shop_tier_locked_on_page or data is None:
        tier = st.effective_note_tier
    else:
        tier, reason, _ = _resolve_effective_note_tier(data=data, in_shop=True)
        st.effective_note_tier = tier
        st.effective_note_tier_reason = reason
    return NOTE_WEIGHT_PROFILES.get(tier, NOTE_WEIGHT_PROFILES[2])


def _is_edit_graduated(progress: CoreProgress | None = None) -> bool:
    """改档可毕业：目标全开、改档后缺口为 0，但原生仍缺级（允许高收益音符先于原价特饮，仍保留特饮省道具机会）."""
    if Universal650State.resumed_without_checkpoint or not Universal650State.potentials_reliable:
        return False
    prog = progress if progress is not None else _core_progress()
    return prog.missing > 0 and not prog.unopened and prog.after_edit == 0


def _are_final_notes_verified(core_ids: set[str]) -> bool:
    """调用 20 层 15 枚改档求解器前，核验 6 组协奏完整且本次进店背包已实读全部核心音符（区分显式 0 与漏读缺失）."""
    st = Universal650State
    return (
        len(st.harmonies_spec) == 6
        and bool(core_ids)
        and st.bag_notes_verified
        and all(m in st.verified_note_ids for m in core_ids)
    )


def _verified_harmony_counts(data=None) -> dict[str, int] | None:
    st = Universal650State
    required = {mid for _, levels in st.harmonies_spec for _, need in levels for mid in need}
    if not _are_final_notes_verified(required):
        return None
    if any(not any(lv == 1 and need for lv, need in levels) for _, levels in st.harmonies_spec):
        return None
    observed = {}
    for mid in st.verified_note_ids:
        melody = data.melodies.get(mid) if getattr(data, "melodies", None) is not None else None
        count = melody.count if melody is not None else st.note_counts.get(mid)
        if count is not None and 0 <= count <= NOTE_COUNT_LIMIT:
            observed[mid] = int(count)
    return observed if required <= observed.keys() else None
