"""根据音符库存计算协奏与改档方案。"""

from __future__ import annotations

from typing import NamedTuple


NOTE_EDIT_LIMIT = 15


NOTE_COUNT_LIMIT = 99


def _compute_harmonies_from_notes(
    note_counts: dict[str, int],
    harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]],
) -> list[tuple[str, int]]:
    spec = harmonies_spec
    out: list[tuple[str, int]] = []
    for name, lv_rows in spec:
        lv_hit = 0
        for lv, need in sorted(lv_rows, key=lambda x: x[0]):
            if need and all(note_counts.get(mid, 0) >= thr for mid, thr in need.items()):
                lv_hit = lv
            else:
                break
        out.append((name, lv_hit))
    return out


def _compute_harmony_sum(
    note_counts: dict[str, int],
    harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]],
) -> int:
    return sum(lv for _, lv in _compute_harmonies_from_notes(note_counts, harmonies_spec))


class HarmonyPlan(NamedTuple):
    levels: int
    moved: int
    changes: dict[str, int]


class HarmonyCoverage(NamedTuple):
    raw: tuple[int, ...]
    edited: tuple[int, ...]
    moved: int
    changes: dict[str, int]
    raw_open_deficit: int

    def goal(self, lv2_groups: int) -> tuple[int, int, int]:
        return (
            sum(lv > 0 for lv in self.raw),
            sum(lv > 0 for lv in self.edited),
            min(lv2_groups, sum(lv >= 2 for lv in self.edited)),
        )


def _harmony_weight_at(harmony_weights: tuple[int, ...] | list[int] | None, idx: int) -> int:
    if not harmony_weights or idx >= len(harmony_weights):
        return 1
    return int(harmony_weights[idx])


def _weighted_harmony_sum(
    levels: tuple[int, ...] | list[int],
    harmony_weights: tuple[int, ...] | list[int] | None,
) -> int:
    if not harmony_weights:
        return sum(levels)
    return sum(int(lv) * max(0, _harmony_weight_at(harmony_weights, i)) for i, lv in enumerate(levels))


def _effective_harmony_sum(
    levels: tuple[int, ...] | list[int],
    harmony_weights: tuple[int, ...] | list[int] | None,
    min_upgrade_weight: int = 2,
) -> int:
    """9000彩评稳过时：卡池秘纹 (>=min_upgrade_weight) 计全等级，免费/4★秘纹仅计 Lv.1 开启。"""
    if not harmony_weights or min_upgrade_weight <= 0 or not any(
        _harmony_weight_at(harmony_weights, i) >= min_upgrade_weight for i in range(len(levels))
    ):
        return sum(levels)
    total = 0
    for i, lv in enumerate(levels):
        w = _harmony_weight_at(harmony_weights, i)
        total += int(lv) if w >= min_upgrade_weight else min(1, int(lv))
    return total


def _eval_target_harmony_levels(
    target: tuple[int, ...],
    ids: list[str],
    spec: list[tuple[str, list[tuple[int, dict[str, int]]]]],
) -> tuple[int, ...]:
    idx_map = {k: target[i] for i, k in enumerate(ids)}
    out: list[int] = []
    for _, lv_rows in spec:
        lv_hit = 0
        for lv, need in sorted(lv_rows, key=lambda x: x[0]):
            if need and all(idx_map.get(mid, 0) >= thr for mid, thr in need.items()):
                lv_hit = lv
            else:
                break
        out.append(lv_hit)
    return tuple(out)


def _plan_harmony_coverage(
    note_counts: dict[str, int],
    spec: list[tuple[str, list[tuple[int, dict[str, int]]]]],
    move_limit: int = NOTE_EDIT_LIMIT,
    lv2_groups: int = 3,
    harmony_weights: tuple[int, ...] | list[int] | None = None,
) -> HarmonyCoverage:
    """返回一个共同可行的开组与二级方案，优先保留已原生开启的协奏，同条件优先高配秘纹。"""
    stock = {k: min(NOTE_COUNT_LIMIT, max(0, v)) for k, v in note_counts.items()}
    raw = tuple(lv for _, lv in _compute_harmonies_from_notes(stock, spec))
    level_one: dict[str, int] = {}
    protected: dict[str, int] = {}
    choices = []
    for (_, levels), current in zip(spec, raw):
        thresholds = {lv: need for lv, need in levels if need}
        one = thresholds.get(1, {})
        two = thresholds.get(2, {})
        for mid, need in one.items():
            level_one[mid] = max(level_one.get(mid, 0), need)
            if current:
                protected[mid] = max(protected.get(mid, 0), need)
        choices.append([{}] + ([one] if one else []) + ([two] if one and two else []))
    deficit = sum(max(0, n - stock.get(mid, 0)) for mid, n in level_one.items())
    if len(spec) == sum(lv > 0 for lv in raw) and sum(lv >= 2 for lv in raw) >= lv2_groups:
        return HarmonyCoverage(raw, raw, 0, {}, deficit)

    ids = sorted(level_one.keys() | {mid for grp in choices for row in grp for mid in row})
    available = tuple(stock.get(mid, 0) for mid in ids)
    total = sum(stock.values())
    targets = {tuple(protected.get(mid, 0) for mid in ids)}
    for group in choices:
        # 等级门槛可能使用不同颜色，同组较低等级也需要满足。
        rows = [tuple(max(row.get(mid, 0), group[1].get(mid, 0) if row else 0)
                      for mid in ids) for row in group]
        next_targets = set()
        for previous in targets:
            for row in rows:
                target = tuple(map(max, previous, row))
                if (sum(target) <= total and all(n <= NOTE_COUNT_LIMIT for n in target)
                        and sum(max(0, n - v) for n, v in zip(target, available)) <= move_limit):
                    next_targets.add(target)
        targets = next_targets
    best = HarmonyCoverage(raw, raw, 0, {}, deficit)
    best_key = (*best.goal(lv2_groups)[1:], 0, sum(raw), _weighted_harmony_sum(raw, harmony_weights), ())
    donor_order = sorted(stock, key=lambda k: (k in ids, k != "melody_of_stamina", -stock[k], k))
    for target in sorted(targets):
        floors = dict(zip(ids, target))
        changes = {k: n - stock.get(k, 0) for k, n in floors.items() if n > stock.get(k, 0)}
        moved = remaining = sum(changes.values())
        for mid in donor_order:
            if not remaining:
                break
            take = min(remaining, stock[mid] - floors.get(mid, 0))
            if take > 0:
                changes[mid] = -take
                remaining -= take
        updated = stock | {k: stock.get(k, 0) + v for k, v in changes.items()}
        edited = tuple(lv for _, lv in _compute_harmonies_from_notes(updated, spec))
        candidate = HarmonyCoverage(raw, edited, moved, changes, deficit)
        key = (*candidate.goal(lv2_groups)[1:], -moved, sum(edited), _weighted_harmony_sum(edited, harmony_weights), edited)
        if key > best_key and moved:
            best, best_key = candidate, key
    return best


def _plan_note_edit(
    note_counts: dict[str, int],
    harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]],
    *,
    harmony_weights: tuple[int, ...] | list[int] | None = None,
    base_score_no_h: int | None = None,
    min_upgrade_weight: int = 2,
) -> HarmonyPlan:
    """万籁之音：确保 9000 彩评前提下优先把等级给高档卡池秘纹，免费/四星秘纹稳过彩评后只保 1 级。"""
    spec = harmonies_spec
    counts = {k: min(NOTE_COUNT_LIMIT, max(0, int(v))) for k, v in note_counts.items()}
    ids = sorted({k for _, rows in spec for _, need in rows for k in need})
    stock = tuple(counts.get(k, 0) for k in ids)
    total = sum(counts.values())
    # 每个状态是同时满足已处理协奏的最低库存。共享音符取最大需求，不能重复扣。
    zero = (0,) * len(ids)
    # 非协奏库存已够转出时，最优解总能保留全部原有核心音符，合并低档状态。
    lower = stock if total - sum(stock) >= NOTE_EDIT_LIMIT else zero
    targets: set[tuple[int, ...]] = {lower}
    for _, rows in spec:
        nxt = set(targets)  # 允许牺牲某条协奏，给另外几条同时跳档
        required = zero
        for level, need in sorted(rows, key=lambda row: row[0]):
            if not need:
                break
            required = tuple(max(prev, need.get(k, 0)) for k, prev in zip(ids, required))
            if any(n > NOTE_COUNT_LIMIT or n > cur + NOTE_EDIT_LIMIT for n, cur in zip(required, stock)):
                break
            for prev in targets:
                target = tuple(map(max, prev, required))
                if target in nxt or sum(target) > total:
                    continue
                if sum(n - cur for n, cur in zip(target, stock) if n > cur) <= NOTE_EDIT_LIMIT:
                    nxt.add(target)
        targets = nxt

    has_mixed_tiers = (
        bool(harmony_weights)
        and min_upgrade_weight > 0
        and any(_harmony_weight_at(harmony_weights, i) >= min_upgrade_weight for i in range(len(spec)))
        and any(_harmony_weight_at(harmony_weights, i) < min_upgrade_weight for i in range(len(spec)))
    )

    best_target = lower
    best_lvs = _eval_target_harmony_levels(lower, ids, spec)
    best_obj: tuple[int, ...] | None = None
    for target in targets:
        lvs = _eval_target_harmony_levels(target, ids, spec)
        tot_lv = sum(lvs)
        w_lv = _weighted_harmony_sum(lvs, harmony_weights)
        moved_n = sum(n - cur for n, cur in zip(target, stock) if n > cur)
        if has_mixed_tiers and base_score_no_h is not None:
            rb_ok = int(base_score_no_h + tot_lv * 120 >= 9000)
            eff_lv = _effective_harmony_sum(lvs, harmony_weights, min_upgrade_weight)
            obj = (rb_ok, eff_lv if rb_ok else tot_lv, w_lv, tot_lv, -moved_n)
        else:
            obj = (tot_lv, w_lv, -moved_n)
        if best_obj is None or obj > best_obj:
            best_obj = obj
            best_target = target
            best_lvs = lvs

    floors = dict(zip(ids, best_target))
    changes = {k: n - counts.get(k, 0) for k, n in floors.items() if n > counts.get(k, 0)}
    moved = remaining = sum(changes.values())
    # 优先转出无关的体力、其他非协奏音符，最后才动有协奏需求的余量。
    for k in sorted(counts, key=lambda k: (k in floors, k != "melody_of_stamina", -counts[k], k)):
        if not remaining:
            break
        take = min(remaining, counts[k] - floors.get(k, 0))
        if take > 0:
            changes[k] = -take
            remaining -= take
    return HarmonyPlan(sum(best_lvs), moved, changes)
