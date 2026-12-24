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


def _plan_harmony_coverage(
    note_counts: dict[str, int],
    spec: list[tuple[str, list[tuple[int, dict[str, int]]]]],
    move_limit: int = NOTE_EDIT_LIMIT,
    lv2_groups: int = 3,
) -> HarmonyCoverage:
    """返回一个共同可行的开组与二级方案，优先保留已原生开启的协奏。"""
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
    best_key = (*best.goal(lv2_groups)[1:], 0, sum(raw), ())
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
        key = (*candidate.goal(lv2_groups)[1:], -moved, sum(edited), edited)
        if key > best_key and moved:
            best, best_key = candidate, key
    return best


def _plan_note_edit(
    note_counts: dict[str, int],
    harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]],
) -> HarmonyPlan:
    """万籁之音：最大化协奏总级数，同级取搬运最少的可行方案。"""
    spec = harmonies_spec
    counts = {k: min(NOTE_COUNT_LIMIT, max(0, int(v))) for k, v in note_counts.items()}
    ids = sorted({k for _, rows in spec for _, need in rows for k in need})
    stock = tuple(counts.get(k, 0) for k in ids)
    total = sum(counts.values())
    # 每个状态是同时满足已处理协奏的最低库存。共享音符取最大需求，不能重复扣。
    zero = (0,) * len(ids)
    # 非协奏库存已够转出时，最优解总能保留全部原有核心音符，合并低档状态。
    lower = stock if total - sum(stock) >= NOTE_EDIT_LIMIT else zero
    states = {lower: 0}
    for _, rows in spec:
        merged = dict(states)  # 允许牺牲某条协奏，给另外几条同时跳档
        required = zero
        for level, need in sorted(rows, key=lambda row: row[0]):
            if not need:
                break
            required = tuple(max(prev, need.get(k, 0)) for k, prev in zip(ids, required))
            if any(n > NOTE_COUNT_LIMIT or n > cur + NOTE_EDIT_LIMIT for n, cur in zip(required, stock)):
                break
            for prev, value in states.items():
                target = tuple(map(max, prev, required))
                score = value + level
                if score <= merged.get(target, -1) or sum(target) > total:
                    continue
                if sum(n - cur for n, cur in zip(target, stock) if n > cur) <= NOTE_EDIT_LIMIT:
                    merged[target] = score
        states = merged

    # sum(target) <= total 保证现有库存里有足够的供体，包含非核心音符。
    def objective(pair):
        target, score = pair
        return score, -sum(n - cur for n, cur in zip(target, stock) if n > cur)

    target, score = max(states.items(), key=objective)
    floors = dict(zip(ids, target))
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
    return HarmonyPlan(score, moved, changes)
