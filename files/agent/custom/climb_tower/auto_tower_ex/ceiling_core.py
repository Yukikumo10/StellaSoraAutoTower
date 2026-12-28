"""Clean-room continuous ceiling-maximization decision core for AutoTowerEX.

Solves potential selection, dynamic 40c rerolling, shop drink/note/enhance/refresh
allocation, 5-region random event valuation, 5-pt potential edit, 15-note DP edit,
and moderate 12F progress pruning directly from Tower 8 R4 + NoteStateSpace v5/r3
physics on a single continuous post-edit %DPS utility scale, with zero hard cutoffs
and zero team-specific special cases.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import OrderedDict
import math
from operator import itemgetter
import re
from dataclasses import dataclass, field
from typing import Any

_ITEM1 = itemgetter(1)

from .harmony import (
    NOTE_COUNT_LIMIT,
    NOTE_EDIT_LIMIT,
    HarmonyPlan,
    _compute_harmonies_from_notes,
)
from .preset import ALL_MELODY_CN_NAMES, match_melody_in_text

ELEMENT_MELODIES: frozenset[str] = frozenset((
    "melody_of_aqua",
    "melody_of_ignis",
    "melody_of_terra",
    "melody_of_ventus",
    "melody_of_lux",
    "melody_of_umbra",
))

NON_ELEMENT_MELODIES: tuple[str, ...] = (
    "melody_of_pummel",
    "melody_of_luck",
    "melody_of_ultimate",
    "melody_of_skill",
    "melody_of_burst",
    "melody_of_focus",
    "melody_of_stamina",
)

_ACTIVE_MELODY_POOL_CACHE: dict[str, tuple[tuple[str, ...], frozenset[str]]] = {
    "": (NON_ELEMENT_MELODIES, frozenset(NON_ELEMENT_MELODIES)),
    **{
        m: ((m, *NON_ELEMENT_MELODIES), frozenset((m, *NON_ELEMENT_MELODIES)))
        for m in ELEMENT_MELODIES
    },
}

# Official CN StarTowerBuildRank.json: (level, min_score, atk_bonus)
BUILD_RANK_TABLE: tuple[tuple[int, int, int], ...] = (
    (1, 0, 50),
    (2, 200, 65),
    (3, 500, 80),
    (4, 1000, 95),
    (5, 1500, 110),
    (6, 2300, 125),
    (7, 2640, 140),
    (8, 2980, 155),
    (9, 3320, 170),
    (10, 3660, 185),
    (11, 4000, 237),
    (12, 4180, 297),
    (13, 4360, 357),
    (14, 4540, 462),
    (15, 4720, 731),
    (16, 4900, 791),
    (17, 5080, 836),
    (18, 5260, 851),
    (19, 5440, 866),
    (20, 5620, 1054),
    (21, 5800, 1457),
    (22, 6120, 1472),
    (23, 6440, 1487),
    (24, 6760, 1502),
    (25, 7080, 2466),
    (26, 7400, 2481),
    (27, 7720, 2496),
    (28, 8040, 2511),
    (29, 8360, 2526),
    (30, 8680, 2541),
    (31, 9000, 3136),
    (32, 9330, 3151),
    (33, 9660, 3166),
    (34, 9990, 3181),
    (35, 10320, 3196),
    (36, 10650, 3211),
    (37, 10980, 3226),
    (38, 11310, 3241),
    (39, 11640, 3256),
    (40, 12000, 3275),
)

ENHANCE_PAID_LADDER: tuple[int, ...] = (60, 120, 180, 260, 340, 540, 740)

# Combat %DPS per harmony level by universal Disc Lv.90 ATK tier
# (4=manual boost, 3=981, 2=932, 1=883, 0=654, -2=manual suppress / Lv.1-only)
HARMONY_TIER_UNLOCK_GAIN: dict[int, float] = {
    4: 1.88,
    3: 1.48,
    2: 0.68,
    1: 0.34,
    0: 0.14,
    -2: 0.10,
}
HARMONY_TIER_STEP_GAIN: dict[int, float] = {
    4: 1.62,
    3: 1.24,
    2: 0.48,
    1: 0.15,
    0: 0.06,
    -2: 0.0,
}
HARMONY_F20_UNLOCK_GAIN: dict[int, float] = {
    4: 2.25,
    3: 1.48,
    2: 0.68,
    1: 0.34,
    0: 0.14,
    -2: 0.10,
}
HARMONY_F20_STEP_GAIN: dict[int, float] = {
    4: 1.92,
    3: 1.24,
    2: 0.48,
    1: 0.15,
    0: 0.06,
    -2: 0.0,
}

# Remaining natural free note drops, TeamExp regular draws, enhance budget & incoming coins by shop stage
# Keyed by shop_visits: 0 (F1-F4), 1 (F5 shop/F6-F11), 2 (F12 shop/F13-F18), 3 (F19 shop), 4 (F20 shop)
STAGE_REM_FREE_NOTES: dict[int, float] = {0: 112.0, 1: 96.0, 2: 52.0, 3: 11.0, 4: 0.0}
STAGE_REM_FIXED_DRAWS: dict[int, float] = {0: 13.5, 1: 9.5, 2: 4.5, 3: 0.4, 4: 0.0}
STAGE_REM_ENHANCES: dict[int, float] = {0: 13.0, 1: 10.0, 2: 6.5, 3: 3.0, 4: 0.0}
STAGE_FUTURE_COINS_INShop: dict[int, float] = {1: 3875.0, 2: 2300.0, 3: 700.0, 4: 0.0}
STAGE_FUTURE_COINS_OUTShop: dict[int, float] = {0: 4175.0, 1: 3150.0, 2: 1550.0, 3: 0.0, 4: 0.0}
STAGE_NOTE_HORIZON: dict[int, float] = {0: 46.0, 1: 42.0, 2: 32.0, 3: 20.0, 4: 10.0}


_R4_MAIN_WEIGHTS: tuple[int, ...] = (400, 400, 400, 320, 200, 80, 4)
_R4_ASSIST_WEIGHTS: tuple[int, ...] = (300, 300, 240, 150, 60, 3)


def r4_role_weight(owned_regular_count: int, slot: int) -> int:
    """Exact R4 role selection weight: main (slot 0, tau=6, mult=4), assist (slot 1/2, tau=5, mult=3)."""
    if slot == 0:
        return _R4_MAIN_WEIGHTS[0 if owned_regular_count <= 0 else (6 if owned_regular_count >= 6 else owned_regular_count)]
    return _R4_ASSIST_WEIGHTS[0 if owned_regular_count <= 0 else (5 if owned_regular_count >= 5 else owned_regular_count)]


def r4_old_prob(owned_regular_count: int, slot: int) -> float:
    """Exact R4 within-role old-card upgrade probability before 3-slot padding."""
    c = max(0, owned_regular_count)
    if slot == 0:
        if c <= 1:
            return 0.0
        if c <= 3:
            return 0.5
        if c <= 5:
            return 0.75
        return 1.0
    if c <= 1:
        return 0.0
    if c <= 3:
        return 0.5
    if c == 4:
        return 0.75
    return 1.0


def r4_enhance_plus2_prob(plus2_used: int, streak_f: int) -> float:
    """Exact R4 non-truncated +2 enhance probability."""
    if plus2_used >= 5:
        return 0.0
    return min(3 * (max(0, streak_f) + 1), 10) / 10.0


_RANK_MIN_SCORES: tuple[int, ...] = tuple(row[1] for row in BUILD_RANK_TABLE)
_RANK_ATK_BONUSES: tuple[float, ...] = tuple(float(row[2]) for row in BUILD_RANK_TABLE)


def lookup_rank_atk(score: float) -> float:
    idx = bisect_right(_RANK_MIN_SCORES, score) - 1
    return _RANK_ATK_BONUSES[idx if idx >= 0 else 0]


def build_rank_white_dps_gain(score_before: float, score_after: float) -> float:
    """Exact %DPS gain from StarTowerBuildRank white-stat jumps (smoothly interpolated near cliffs)."""
    i0 = bisect_right(_RANK_MIN_SCORES, score_before) - 1
    atk0 = _RANK_ATK_BONUSES[i0 if i0 >= 0 else 0]
    i1 = bisect_right(_RANK_MIN_SCORES, score_after) - 1
    atk1 = _RANK_ATK_BONUSES[i1 if i1 >= 0 else 0]
    exact_jump = ((atk1 - atk0) / (16500.0 + atk0)) * 100.0

    # Add smooth approach potential toward Lv.25 (7080) and Lv.31 Rainbow (9000) when not yet crossed
    smooth_val = 0.0
    if score_after < 7080.0:
        p0 = 1.0 - (7080.0 - score_before) / 900.0
        if p0 < 0.0:
            p0 = 0.0
        p1 = 1.0 - (7080.0 - score_after) / 900.0
        if p1 < 0.0:
            p1 = 0.0
        smooth_val += 5.20 * 0.82 * (p1 * p1 - p0 * p0)
    elif score_before < 7080.0 <= score_after:
        p0 = 1.0 - (7080.0 - score_before) / 900.0
        if p0 < 0.0:
            p0 = 0.0
        smooth_val -= 5.20 * 0.82 * (p0 * p0)

    if score_after < 9000.0:
        p0 = 1.0 - (9000.0 - score_before) / 720.0
        if p0 < 0.0:
            p0 = 0.0
        p1 = 1.0 - (9000.0 - score_after) / 720.0
        if p1 < 0.0:
            p1 = 0.0
        smooth_val += 3.55 * 0.82 * (p1 * p1 - p0 * p0)
    elif score_before < 9000.0 <= score_after:
        p0 = 1.0 - (9000.0 - score_before) / 720.0
        if p0 < 0.0:
            p0 = 0.0
        smooth_val -= 3.55 * 0.82 * (p0 * p0)

    # Above 9000, small continuous slope (+15 ATK per 330 score ~ 0.091% per 330 = 0.000275%/pt)
    if score_after > 9000.0 and atk1 == atk0:
        hi_lo = 9000.0 if 9000.0 >= score_before else score_before
        hi_delta = score_after - hi_lo
        if hi_delta > 0.0:
            smooth_val += hi_delta * 0.00028
    return exact_jump + smooth_val


@dataclass
class RoleSpec:
    slot: int
    name: str
    tau: int
    role_factor: float
    all_normals: tuple[str, ...]
    rare_set: frozenset[str]
    common_set: frozenset[str]
    lv6_cores: tuple[str, ...]
    lv6_t0: frozenset[str]
    lv1_must: tuple[str, ...]
    optionals: dict[str, int]
    heart_set: frozenset[str]
    core_weights: dict[str, float]
    opt_weights: dict[str, float]
    pink_cores: tuple[str, ...] = ()
    card_kinds: dict[str, str] = field(default_factory=dict)
    card_meta: dict[str, tuple[str, float]] = field(default_factory=dict)
    forbidden_cards: frozenset[str] = frozenset()
    rare_normals: tuple[str, ...] = ()
    common_normals: tuple[str, ...] = ()


@dataclass
class ScreenOffer:
    index: int
    slot: int
    role: str
    name: str
    old_lv: int
    new_lv: int
    span: int
    rarity: str
    is_core_pink: bool
    is_forbidden: bool
    kind: str  # "pink" | "lv6" | "must1" | "opt" | "junk"


_ROLES_SPEC_CACHE: dict[tuple[str, frozenset[str], bool], tuple[tuple[RoleSpec, ...], dict[str, RoleSpec]]] = {}
_INVENTORY_SUMMARY_LRU: OrderedDict[tuple[Any, ...], tuple[Any, ...]] = OrderedDict()
_NOTE_STAGE_SUMMARY_LRU: OrderedDict[tuple[Any, ...], tuple[Any, ...]] = OrderedDict()
_EMPTY_FROZENSET: frozenset[str] = frozenset()
_HARMONY_MELODY_ROWS_CACHE: dict[
    tuple[Any, ...],
    dict[str, tuple[tuple[float, float, float, float, tuple[tuple[str, float], ...]], ...]],
] = {}
_COMPILED_DP_SPEC_CACHE: dict[
    tuple[Any, ...],
    tuple[
        tuple[Any, ...],
        tuple[str, ...],
        tuple[int, ...],
        tuple[tuple[tuple[int, ...], ...], ...],
        tuple[tuple[tuple[int, tuple[tuple[int, int], ...]], ...], ...],
    ],
] = {}
_NOTE_EDIT_LRU_CACHE: OrderedDict[
    tuple[Any, ...],
    tuple[tuple[int, float, int, tuple[int, ...], tuple[int, ...]], ...],
] = OrderedDict()

_BINOM_RARE_PROBS: dict[int, tuple[tuple[int, float], ...]] = {
    1: ((0, 0.80), (1, 0.20)),
    2: ((0, 0.64), (1, 0.32), (2, 0.04)),
    3: ((0, 0.512), (1, 0.384), (2, 0.096), (3, 0.008)),
}


def _get_compiled_dp_spec(
    harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]],
) -> tuple[
    tuple[Any, ...],
    tuple[str, ...],
    tuple[int, ...],
    tuple[tuple[tuple[int, ...], ...], ...],
    tuple[tuple[tuple[int, tuple[tuple[int, int], ...]], ...], ...],
]:
    spec_key = tuple(
        (
            h_nm,
            tuple(
                (
                    int(lv),
                    tuple((str(mk), int(thr)) for mk, thr in need.items())
                    if len(need) <= 1
                    else tuple(sorted((str(mk), int(thr)) for mk, thr in need.items())),
                )
                for lv, need in rows
            ),
        )
        for h_nm, rows in harmonies_spec
    )
    compiled = _COMPILED_DP_SPEC_CACHE.get(spec_key)
    if compiled is None:
        sorted_spec = [
            (h_nm, sorted(rows, key=lambda row: row[0]))
            for h_nm, rows in harmonies_spec
        ]
        ids = tuple(sorted({str(k) for _, rows in sorted_spec for _, need in rows for k in need}))
        zero = (0,) * len(ids)
        id_pos = {k: i for i, k in enumerate(ids)}
        req_steps_list: list[tuple[tuple[int, ...], ...]] = []
        eval_list: list[tuple[tuple[int, tuple[tuple[int, int], ...]], ...]] = []
        for _, rows in sorted_spec:
            h_steps: list[tuple[int, ...]] = []
            h_eval: list[tuple[int, tuple[tuple[int, int], ...]]] = []
            required = zero
            stopped_req = False
            for lv, need in rows:
                if not need:
                    break
                h_eval.append((int(lv), tuple((id_pos[str(mid)], int(thr)) for mid, thr in need.items())))
                if not stopped_req:
                    required = tuple(max(prev, int(need.get(k, 0))) for k, prev in zip(ids, required))
                    if any(n > NOTE_COUNT_LIMIT for n in required):
                        stopped_req = True
                    else:
                        h_steps.append(required)
            req_steps_list.append(tuple(h_steps))
            eval_list.append(tuple(h_eval))
        compiled = (spec_key, ids, zero, tuple(req_steps_list), tuple(eval_list))
        if len(_COMPILED_DP_SPEC_CACHE) < 64:
            _COMPILED_DP_SPEC_CACHE[spec_key] = compiled
    return compiled
_GLOBAL_ROLE_MAX3_LRU: OrderedDict[tuple[Any, ...], list[tuple[float, float]]] = OrderedDict()
_LAMBDA_COIN_LRU: OrderedDict[tuple[Any, ...], float] = OrderedDict()
_NOTE5_VAL_LRU: OrderedDict[tuple[Any, ...], float] = OrderedDict()
_LAMBDA_BUCKETS_LRU: OrderedDict[tuple[Any, ...], tuple[tuple[float, float], ...]] = OrderedDict()


_FREEZE_SPEC_LAST: list[Any] = [None, None]


def _freeze_harmonies_spec(
    harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]]
) -> tuple[Any, ...]:
    """Fast, mutation-safe immutable snapshot of ``harmonies_spec`` via C-level deep equality."""
    if not harmonies_spec:
        return ()
    if _FREEZE_SPEC_LAST[0] == harmonies_spec:
        return _FREEZE_SPEC_LAST[1]
    out: list[Any] = []
    snap: list[Any] = []
    for h_nm, rows in harmonies_spec:
        if rows:
            r_list: list[Any] = []
            s_rows: list[Any] = []
            for lv, need in rows:
                if not need:
                    r_list.append((lv, ()))
                    s_rows.append((lv, {} if isinstance(need, dict) else need))
                else:
                    n_len = len(need)
                    if n_len == 1:
                        r_list.append((lv, tuple(need.items())))
                    elif n_len == 2:
                        it = iter(need.items())
                        a = next(it)
                        b = next(it)
                        r_list.append((lv, (a, b) if a[0] <= b[0] else (b, a)))
                    else:
                        r_list.append((lv, tuple(sorted(need.items()))))
                    s_rows.append((lv, dict(need)))
            out.append((h_nm, tuple(r_list)))
            snap.append((h_nm, s_rows))
        else:
            out.append((h_nm, ()))
            snap.append((h_nm, list(rows) if isinstance(rows, list) else rows))
    frozen = tuple(out)
    _FREEZE_SPEC_LAST[0] = snap if isinstance(harmonies_spec, list) else tuple(snap)
    _FREEZE_SPEC_LAST[1] = frozen
    return frozen


def _get_compiled_harmony_melody_rows(
    harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]],
    harmony_weights: list[int] | tuple[int, ...],
    base_harmony_weights: list[int] | tuple[int, ...] | None = None,
) -> dict[str, tuple[tuple[float, float, float, float, tuple[tuple[str, float], ...]], ...]]:
    if not harmonies_spec:
        return {}
    n_h = len(harmonies_spec)
    hw_tuple = tuple(int(harmony_weights[i]) if i < len(harmony_weights) else 1 for i in range(n_h))
    if base_harmony_weights is not None and len(base_harmony_weights) == n_h:
        bw_tuple = tuple(max(0, min(3, int(base_harmony_weights[i]))) for i in range(n_h))
    else:
        bw_tuple = tuple(hw_tuple[i] if 0 <= hw_tuple[i] <= 3 else 1 for i in range(n_h))

    key = (
        _freeze_harmonies_spec(harmonies_spec),
        hw_tuple,
        bw_tuple,
    )
    cached = _HARMONY_MELODY_ROWS_CACHE.get(key)
    if cached is not None:
        return cached

    # Exclusive-only suppression: melodies still required by ANY non-suppressed (Default or ★Boost)
    # concerto retain their original base buying pull in F1-F19; only exclusive melodies of ↓ concertos
    # drop Lv.2..5 pull (while 20F 15-note DP still sets ↓ step utility to 0.0).
    has_suppressed = any(w == -2 for w in hw_tuple)
    protected_melodies: set[str] = set()
    active_needs_by_mel: dict[str, dict[int, tuple[int, int, tuple[tuple[str, float], ...]]]] = {}
    if has_suppressed:
        for idx, (_hname, lv_rows) in enumerate(harmonies_spec):
            hw = hw_tuple[idx]
            if hw < 0:
                continue
            for lv, need in lv_rows:
                if not need:
                    continue
                lv_i = int(lv)
                nf = tuple((str(mk), float(req)) for mk, req in need.items())
                cand_rank = (len(nf), -hw)
                for mk in need:
                    ms = str(mk)
                    protected_melodies.add(ms)
                    cur_map = active_needs_by_mel.setdefault(ms, {})
                    prev_entry = cur_map.get(lv_i)
                    if prev_entry is None or cand_rank < (prev_entry[0], prev_entry[1]):
                        cur_map[lv_i] = (cand_rank[0], cand_rank[1], nf)

    by_mel: dict[str, list[tuple[float, float, float, float, tuple[tuple[str, float], ...]]]] = {}
    for idx, (_hname, lv_rows) in enumerate(harmonies_spec):
        hw = hw_tuple[idx]
        if hw < 0 and hw != -2:
            continue
        orig_bw = bw_tuple[idx]
        sorted_rows = sorted(lv_rows, key=lambda x: x[0])
        prev_by_m: dict[str, float] = {}
        for lv, need in sorted_rows:
            if not need:
                continue
            lv_i = int(lv)
            full_need_f = tuple((str(mk), float(req)) for mk, req in need.items())
            for mk, thr_i in need.items():
                ms = str(mk)
                thr_m = float(thr_i)
                prev_thr = prev_by_m.get(ms, 0.0)
                step_w = max(10.0, thr_m - prev_thr)
                prev_by_m[ms] = thr_m

                if hw == -2:
                    if lv_i == 1:
                        lv_gain = HARMONY_TIER_UNLOCK_GAIN.get(-2, 0.10)
                        use_nf = full_need_f
                    elif ms in protected_melodies:
                        lv_gain = HARMONY_TIER_STEP_GAIN.get(orig_bw, 0.24)
                        act_entry = active_needs_by_mel.get(ms, {}).get(lv_i)
                        use_nf = act_entry[2] if act_entry is not None else ((ms, thr_m),)
                    else:
                        continue
                else:
                    lv_gain = HARMONY_TIER_UNLOCK_GAIN.get(hw, 0.44) if lv_i == 1 else HARMONY_TIER_STEP_GAIN.get(hw, 0.24)
                    use_nf = full_need_f

                by_mel.setdefault(ms, []).append((lv_gain, prev_thr, thr_m, step_w, use_nf))

    compiled = {mk: tuple(rows) for mk, rows in by_mel.items()}
    if len(_HARMONY_MELODY_ROWS_CACHE) < 256:
        _HARMONY_MELODY_ROWS_CACHE[key] = compiled
    return compiled


class CeilingLedger:
    """Unified physical state & marginal shadow-price ledger for a single Tower 8 run."""

    def __init__(
        self,
        *,
        decoded_preset: dict[str, Any],
        forbidden_names: set[str],
        harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]],
        harmony_weights: list[int] | tuple[int, ...],
        master_note: str,
        core_note_ids: list[str] | tuple[str, ...],
        core_note_freq: dict[str, int],
        owned_levels: dict[tuple[str, str], int],
        pink_core_count: int,
        note_counts: dict[str, int],
        coins: int,
        shop_visits: int,
        in_shop: bool,
        shop_type: str,
        shop_refresh_remaining: int,
        plus3_used: int,
        plus3_reliable: bool,
        enhance_plus2_used: int,
        enhance_streak_f: int,
        obs_p: bool,
        obs_q: bool,
        potentials_reliable: bool = True,
        bag_notes_verified: bool = False,
        ignored_harmony_names: set[str] | None = None,
        base_harmony_weights: list[int] | tuple[int, ...] | None = None,
        _owned_items_sig: tuple[tuple[tuple[str, str], int], ...] | None = None,
        _notes_items_sig: tuple[tuple[str, int], ...] | None = None,
        _h_spec_imm_key: tuple[Any, ...] | None = None,
    ) -> None:
        self.decoded_preset = decoded_preset
        self.forbidden = (
            forbidden_names
            if type(forbidden_names) is frozenset
            else (frozenset(forbidden_names) if forbidden_names else _EMPTY_FROZENSET)
        )
        self.harmonies_spec = list(harmonies_spec)
        self.ignored_harmonies = (
            ignored_harmony_names
            if type(ignored_harmony_names) is frozenset
            else (frozenset(ignored_harmony_names) if ignored_harmony_names else _EMPTY_FROZENSET)
        )
        raw_hw = list(harmony_weights) if len(harmony_weights) == len(self.harmonies_spec) else [1] * len(self.harmonies_spec)
        if base_harmony_weights is not None and len(base_harmony_weights) == len(self.harmonies_spec):
            self.base_harmony_weights = [max(0, min(3, int(w))) for w in base_harmony_weights]
        else:
            self.base_harmony_weights = [
                int(raw_hw[i]) if 0 <= int(raw_hw[i]) <= 3 else 1
                for i in range(len(self.harmonies_spec))
            ]
        self.harmony_weights = [
            -1 if (self.harmonies_spec[i][0] in self.ignored_harmonies) else int(raw_hw[i])
            for i in range(len(self.harmonies_spec))
        ]
        self.master_note = str(master_note or "")
        self.core_note_ids = tuple(core_note_ids)
        self.core_note_freq = dict(core_note_freq)
        self.owned_levels = dict(owned_levels)
        self.pink_core_count = int(pink_core_count)
        if _notes_items_sig is not None:
            self.note_counts = dict(_notes_items_sig)
            self._notes_items_sig: tuple[tuple[str, int], ...] | None = _notes_items_sig
        else:
            self.note_counts = {str(k): min(NOTE_COUNT_LIMIT, max(0, int(v))) for k, v in note_counts.items()}
            self._notes_items_sig = None
        self.coins = max(0, int(coins))
        self.shop_visits = max(0, min(4, int(shop_visits)))
        self.in_shop = bool(in_shop)
        self.shop_type = str(shop_type or "")
        self.shop_refresh_remaining = max(0, int(shop_refresh_remaining))
        self.plus3_used = max(0, min(10, int(plus3_used))) if plus3_reliable else 5
        self.plus3_rem = max(0, 10 - self.plus3_used)
        self.enhance_plus2_used = max(0, min(5, int(enhance_plus2_used)))
        self.enhance_streak_f = max(0, min(4, int(enhance_streak_f)))
        self.obs_p = bool(obs_p)
        self.obs_q = bool(obs_q) and (self.plus3_rem > 0)
        self.potentials_reliable = bool(potentials_reliable)
        self.bag_notes_verified = bool(bag_notes_verified)
        self.has_tier_split = bool(decoded_preset.get("has_lv6_tier_split", False))
        self._preset_sig = str(self.decoded_preset.get("code") or id(self.decoded_preset))
        self._owned_items_sig = _owned_items_sig
        self._h_spec_imm_key_init = _h_spec_imm_key

        self.roles, self.role_by_name = self._build_roles()
        self._compute_summary_metrics()

    def _build_roles(self) -> tuple[tuple[RoleSpec, ...], dict[str, RoleSpec]]:
        cache_key = (
            self._preset_sig,
            self.forbidden,
            self.has_tier_split,
        )
        cached = _ROLES_SPEC_CACHE.get(cache_key)
        if cached is not None:
            return cached

        raw_tks = self.decoded_preset.get("trekkers") or []
        demands: list[float] = []
        for t in raw_tks:
            n_lv6 = sum(1 for c in t.get("lv6_cores", ()) if c not in self.forbidden)
            opt_d = sum(0.35 * (int(lv) / 5.0) for nm, lv in t.get("optionals", ()) if nm not in self.forbidden)
            demands.append(n_lv6 + opt_d)
        tot_demand = max(1.0, sum(demands))

        out: list[RoleSpec] = []
        for idx, t in enumerate(raw_tks):
            is_main = (idx == 0)
            tau = 6 if is_main else 5
            share = demands[idx] / tot_demand
            # Continuous symmetric role factor: main gets base on-field share + demand concentration
            role_factor = (1.16 + 0.28 * share) if is_main else (0.94 + 0.20 * share)

            all_norms = tuple(t.get("all_normals") or ())
            raw_rares = [nm for nm in (t.get("rare_normals") or ()) if nm in all_norms[:9]]
            if len(raw_rares) == 3:
                rare_set = frozenset(raw_rares)
            elif len(all_norms) >= 7:
                rare_set = frozenset((all_norms[0], all_norms[3], all_norms[6]))
            else:
                rare_set = frozenset(all_norms[:3])
            common_set = frozenset(nm for nm in all_norms if nm not in rare_set)

            pinks = tuple(c for c in t.get("pink_cores", ()) if c not in self.forbidden)
            lv6 = tuple(c for c in t.get("lv6_cores", ()) if c not in self.forbidden)
            t0 = frozenset(c for c in t.get("lv6_t0", ()) if c not in self.forbidden)
            must1 = tuple(c for c in t.get("lv1_must_have", ()) if c not in self.forbidden)
            opts = {nm: int(lv) for nm, lv in t.get("optionals", ()) if nm not in self.forbidden}
            hearts = frozenset(t.get("heart_marked") or ())

            c_weights: dict[str, float] = {}
            for nm in lv6:
                t0_mult = 1.035 if (self.has_tier_split and nm in t0) else 1.00
                rar_mult = 1.03 if nm in rare_set else 1.00
                c_weights[nm] = role_factor * t0_mult * rar_mult
            for nm in must1:
                c_weights[nm] = role_factor * 1.05

            o_weights: dict[str, float] = {}
            for nm, mark in opts.items():
                # Smooth monotonic curve over mark 1..5 (zero hard step; sharper separation between filler Lv.1 and sub-core Lv.5)
                m_clamped = max(1, min(5, int(mark)))
                mark_val = 0.22 + 0.135 * m_clamped
                h_mult = 1.04 if nm in hearts else 1.00
                r_mult = 1.03 if nm in rare_set else 1.00
                o_weights[nm] = role_factor * mark_val * h_mult * r_mult

            lv6_set_r = frozenset(lv6)
            must1_set_r = frozenset(must1)
            c_kinds: dict[str, str] = {}
            c_meta: dict[str, tuple[str, float]] = {}
            forb_set_r: set[str] = set()
            for nm in all_norms:
                if self.forbidden and any(bad in nm for bad in self.forbidden):
                    forb_set_r.add(nm)
                if nm in lv6_set_r:
                    c_kinds[nm] = "lv6"
                    c_meta[nm] = ("lv6", c_weights[nm])
                elif nm in must1_set_r:
                    c_kinds[nm] = "must1"
                    c_meta[nm] = ("must1", c_weights[nm])
                elif nm in opts:
                    c_kinds[nm] = "opt"
                    c_meta[nm] = ("opt", o_weights[nm])
                else:
                    c_kinds[nm] = "junk"
                    c_meta[nm] = ("junk", 0.0)

            rare_normals = tuple(nm for nm in all_norms if nm in rare_set)
            common_normals = tuple(nm for nm in all_norms if nm in common_set)

            out.append(
                RoleSpec(
                    slot=idx,
                    name=str(t["name"]),
                    tau=tau,
                    role_factor=role_factor,
                    all_normals=all_norms,
                    rare_set=rare_set,
                    common_set=common_set,
                    lv6_cores=lv6,
                    lv6_t0=t0,
                    lv1_must=must1,
                    optionals=opts,
                    heart_set=hearts,
                    core_weights=c_weights,
                    opt_weights=o_weights,
                    pink_cores=pinks,
                    card_kinds=c_kinds,
                    card_meta=c_meta,
                    forbidden_cards=frozenset(forb_set_r),
                    rare_normals=rare_normals,
                    common_normals=common_normals,
                )
            )
        res_tuple = tuple(out)
        res_pair = (res_tuple, {r.name: r for r in res_tuple})
        if len(_ROLES_SPEC_CACHE) < 256:
            _ROLES_SPEC_CACHE[cache_key] = res_pair
        return res_pair

    def _compute_summary_metrics(self) -> None:
        owned_items_sig = self._owned_items_sig
        if owned_items_sig is None:
            owned_items_sig = tuple(
                sorted((k, min(6, int(v))) for k, v in self.owned_levels.items() if v > 0)
            )
            self._owned_items_sig = owned_items_sig

        inv_key = (
            self._preset_sig,
            self.forbidden,
            self.has_tier_split,
            owned_items_sig,
            self.shop_visits,
            self.in_shop,
        )
        inv_cached = _INVENTORY_SUMMARY_LRU.get(inv_key)
        if inv_cached is not None:
            _INVENTORY_SUMMARY_LRU.move_to_end(inv_key)
            (
                cached_role_dicts,
                self.role_reg_counts,
                self.role_upgradable_counts,
                self.role_unopened_lv6,
                self.role_unopened_must1,
                self.role_opened_core_gap,
                self.role_opt_gap,
                self.unmaxed_core_count,
                self.unmaxed_other_count,
                self.zero_loss_donor_pts,
                self.opt_donor_pts,
                self.total_core_weight_sum,
                self.opened_core_upg_weights,
                self.total_unopened_lv6,
                self.total_unopened_must1,
                self.total_opened_core_gap,
                self.total_raw_core_gap,
                self.avg_core_upg_val,
                self.rem_fixed_draws,
                self.rem_enhances,
                self.rem_free_notes,
                self.future_coins,
                self.p_core_needs_donor,
                self.rem_5pt_zero_loss_room,
                self.rem_5pt_total_room,
                self._enh_dilute_add_factor,
                self._enh_dilute_rem_factor,
                self._all_preset_done,
                self._best_opt_w,
                self._role_base_weights,
                self._role_base_w_sum,
                self._role_base_urgencies,
                self._role_owned_sigs,
                self._cur_reg_lvs,
                self._role_has_unmaxed_normal,
                self._rem_opt_lvs,
                self.total_opt_gap,
                self._best_owned_opt_donor_w,
            ) = inv_cached
            self.owned_by_role = tuple(d.copy() for d in cached_role_dicts)
        else:
            owned_by_role_list: list[dict[str, int]] = [{} for _ in self.roles]
            cur_reg_lvs = 0
            for (rname, pname), lv in self.owned_levels.items():
                if lv <= 0:
                    continue
                clv = min(6, int(lv))
                cur_reg_lvs += clv
                r = self.role_by_name.get(rname)
                if r is not None:
                    owned_by_role_list[r.slot][pname] = clv
            self._cur_reg_lvs = cur_reg_lvs
            cached_role_dicts = tuple(owned_by_role_list)
            self.owned_by_role = tuple(d.copy() for d in cached_role_dicts)

            self.role_reg_counts = tuple(len(d) for d in self.owned_by_role)
            self.role_upgradable_counts = tuple(
                sum(1 for lv in d.values() if 1 <= lv < 6) for d in self.owned_by_role
            )
            unop_lv6_list: list[int] = []
            unop_must1_list: list[int] = []
            open_gap_list: list[int] = []
            opt_gap_list: list[int] = []

            self.unmaxed_core_count = 0
            self.unmaxed_other_count = 0
            self.zero_loss_donor_pts = 0
            self.opt_donor_pts = 0
            self.total_core_weight_sum = 0.0
            opened_upg_weights_list: list[float] = []

            for r in self.roles:
                owned_r = self.owned_by_role[r.slot]
                core_weights_r = r.core_weights
                opts_r = r.optionals
                unop_6 = 0
                unop_m1 = 0
                open_gap_6 = 0
                for nm in r.lv6_cores:
                    lv = owned_r.get(nm, 0)
                    w = core_weights_r[nm]
                    self.total_core_weight_sum += w
                    if lv <= 0:
                        unop_6 += 1
                    elif lv < 6:
                        open_gap_6 += 6 - lv
                        self.unmaxed_core_count += 1
                        opened_upg_weights_list.append(1.34 * w)
                for nm in r.lv1_must:
                    lv = owned_r.get(nm, 0)
                    if lv <= 0:
                        unop_m1 += 1
                    elif lv > 1:
                        self.zero_loss_donor_pts += lv - 1
                        if lv < 6:
                            self.unmaxed_other_count += 1
                    else:
                        self.unmaxed_other_count += 1

                opt_g = 0
                for nm in opts_r:
                    lv = owned_r.get(nm, 0)
                    if lv < 6:
                        opt_g += 6 - lv

                forb_self = self.forbidden
                for nm, lv in owned_r.items():
                    if nm in core_weights_r:
                        continue
                    if forb_self and any(bad in nm for bad in forb_self):
                        continue
                    if lv < 6:
                        self.unmaxed_other_count += 1
                    if nm in opts_r:
                        if lv > 1:
                            self.opt_donor_pts += lv - 1
                    else:
                        if lv > 1:
                            self.zero_loss_donor_pts += lv - 1

                unop_lv6_list.append(unop_6)
                unop_must1_list.append(unop_m1)
                open_gap_list.append(open_gap_6)
                opt_gap_list.append(opt_g)

            self.role_unopened_lv6 = tuple(unop_lv6_list)
            self.role_unopened_must1 = tuple(unop_must1_list)
            self.role_opened_core_gap = tuple(open_gap_list)
            self.role_opt_gap = tuple(opt_gap_list)
            self.opened_core_upg_weights = tuple(opened_upg_weights_list)

            self.total_unopened_lv6 = sum(self.role_unopened_lv6)
            self.total_unopened_must1 = sum(self.role_unopened_must1)
            self.total_opened_core_gap = sum(self.role_opened_core_gap)
            self.total_opt_gap = sum(self.role_opt_gap)
            self.total_raw_core_gap = self.total_unopened_lv6 * 6 + self.total_unopened_must1 + self.total_opened_core_gap
            self.avg_core_upg_val = (
                sum(self.opened_core_upg_weights) / len(self.opened_core_upg_weights)
                if self.opened_core_upg_weights
                else 1.42
            )

            # Remaining natural free upgrades & draws from current floor through F20
            self.rem_fixed_draws = STAGE_REM_FIXED_DRAWS[self.shop_visits]
            self.rem_enhances = STAGE_REM_ENHANCES[self.shop_visits] + (1.5 if self.in_shop else 0.0)
            self.rem_free_notes = STAGE_REM_FREE_NOTES[self.shop_visits]
            self.future_coins = (
                STAGE_FUTURE_COINS_INShop[max(1, self.shop_visits)]
                if self.in_shop
                else STAGE_FUTURE_COINS_OUTShop[self.shop_visits]
            )

            # Continuous probability [0, 1] that 5-pt edit at F20 will need donor surplus for Lv.6 cores
            natural_core_Supply = self.rem_fixed_draws * 1.45 + self.rem_enhances * 1.15 + self.zero_loss_donor_pts
            deficit_vs_supply = self.total_raw_core_gap - natural_core_Supply
            # Smooth logistic probability of needing additional donor points for cores
            self.p_core_needs_donor = 1.0 / (1.0 + math.exp(-0.28 * (deficit_vs_supply + 2.0)))
            if self.total_unopened_lv6 == 0 and self.total_opened_core_gap <= self.zero_loss_donor_pts:
                self.p_core_needs_donor = 0.05 if self.shop_visits >= 3 else 0.12
            self.rem_5pt_zero_loss_room = max(0, 5 - self.zero_loss_donor_pts)
            self.rem_5pt_total_room = max(0, 5 - (self.zero_loss_donor_pts + self.opt_donor_pts))

            self._enh_dilute_add_factor = self._precompute_enh_dilute_factor(+1)
            self._enh_dilute_rem_factor = self._precompute_enh_dilute_factor(-1)
            self._all_preset_done = (self.total_raw_core_gap == 0 and all(g == 0 for g in self.role_opt_gap))
            best_ow = 0.0
            for rk in self.roles:
                for ow in rk.opt_weights.values():
                    if ow > best_ow:
                        best_ow = ow
            self._best_opt_w = best_ow
            best_owned_opt_dw = 0.0
            for rk in self.roles:
                owned_rk = self.owned_by_role[rk.slot]
                for onm, ow_v in rk.opt_weights.items():
                    if owned_rk.get(onm, 0) > 1 and ow_v > best_owned_opt_dw:
                        best_owned_opt_dw = ow_v
            self._best_owned_opt_donor_w = best_owned_opt_dw
            self._role_base_weights = tuple(
                r4_role_weight(self.role_reg_counts[i], i) for i in range(len(self.roles))
            )
            self._role_base_w_sum = max(1, sum(self._role_base_weights))
            self._role_base_urgencies = tuple(
                self.role_unopened_lv6[i] * 2.10 * ri.role_factor
                + self.role_unopened_must1[i] * 1.15 * ri.role_factor
                + self.role_opened_core_gap[i] * 0.22 * ri.role_factor
                for i, ri in enumerate(self.roles)
            )
            self._role_owned_sigs = tuple(tuple(sorted(d.items())) for d in cached_role_dicts)
            self._role_has_unmaxed_normal = tuple(
                any(cached_role_dicts[r.slot].get(nm, 0) < 6 for nm in r.all_normals)
                for r in self.roles
            )
            self._rem_opt_lvs = sum(
                max(0, 6 - cached_role_dicts[r.slot].get(nm, 0)) * (ow / 0.92)
                for r in self.roles
                for nm, ow in r.opt_weights.items()
            )

            _INVENTORY_SUMMARY_LRU[inv_key] = (
                cached_role_dicts,
                self.role_reg_counts,
                self.role_upgradable_counts,
                self.role_unopened_lv6,
                self.role_unopened_must1,
                self.role_opened_core_gap,
                self.role_opt_gap,
                self.unmaxed_core_count,
                self.unmaxed_other_count,
                self.zero_loss_donor_pts,
                self.opt_donor_pts,
                self.total_core_weight_sum,
                self.opened_core_upg_weights,
                self.total_unopened_lv6,
                self.total_unopened_must1,
                self.total_opened_core_gap,
                self.total_raw_core_gap,
                self.avg_core_upg_val,
                self.rem_fixed_draws,
                self.rem_enhances,
                self.rem_free_notes,
                self.future_coins,
                self.p_core_needs_donor,
                self.rem_5pt_zero_loss_room,
                self.rem_5pt_total_room,
                self._enh_dilute_add_factor,
                self._enh_dilute_rem_factor,
                self._all_preset_done,
                self._best_opt_w,
                self._role_base_weights,
                self._role_base_w_sum,
                self._role_base_urgencies,
                self._role_owned_sigs,
                self._cur_reg_lvs,
                self._role_has_unmaxed_normal,
                self._rem_opt_lvs,
                self.total_opt_gap,
                self._best_owned_opt_donor_w,
            )
            if len(_INVENTORY_SUMMARY_LRU) > 256:
                _INVENTORY_SUMMARY_LRU.popitem(last=False)

        # Coin/inventory-independent note & harmony projection summary LRU
        notes_items_sig = self._notes_items_sig
        if notes_items_sig is None:
            notes_items_sig = tuple(sorted(self.note_counts.items()))
            self._notes_items_sig = notes_items_sig
        h_spec_imm_key = self._h_spec_imm_key_init
        if h_spec_imm_key is None:
            h_spec_imm_key = _freeze_harmonies_spec(self.harmonies_spec)
        self._h_spec_imm_key = h_spec_imm_key
        note_stage_key = (
            self.master_note,
            self.core_note_ids,
            tuple(self.core_note_freq.items()),
            notes_items_sig,
            self.shop_visits,
            h_spec_imm_key,
            tuple(self.harmony_weights),
            tuple(self.base_harmony_weights),
        )
        note_stage_cached = _NOTE_STAGE_SUMMARY_LRU.get(note_stage_key)
        if note_stage_cached is not None:
            _NOTE_STAGE_SUMMARY_LRU.move_to_end(note_stage_key)
            (
                self.active_melody_pool,
                self.active_melody_set,
                self.preferred_notes,
                self.junk_notes_now,
                cached_proj_notes,
                self._proj_note_and_h_pts,
                self._melody_h_rows,
            ) = note_stage_cached
            self.projected_notes = cached_proj_notes.copy()
        else:
            pool_entry = _ACTIVE_MELODY_POOL_CACHE.get(self.master_note)
            if pool_entry is not None:
                self.active_melody_pool, self.active_melody_set = pool_entry
            else:
                self.active_melody_pool = (self.master_note, *NON_ELEMENT_MELODIES) if self.master_note else NON_ELEMENT_MELODIES
                self.active_melody_set = frozenset(self.active_melody_pool)
            self.preferred_notes = tuple(m for m in self.core_note_ids if m in self.active_melody_set)
            self.junk_notes_now = sum(v for k, v in self.note_counts.items() if k not in self.core_note_freq)
            proj_notes_tmpl = self._project_free_notes()
            self.projected_notes = proj_notes_tmpl.copy()
            self._proj_note_and_h_pts = self._compute_proj_note_and_h_pts(proj_notes_tmpl)
            self._melody_h_rows = _get_compiled_harmony_melody_rows(
                self.harmonies_spec,
                self.harmony_weights,
                self.base_harmony_weights,
            )
            _NOTE_STAGE_SUMMARY_LRU[note_stage_key] = (
                self.active_melody_pool,
                self.active_melody_set,
                self.preferred_notes,
                self.junk_notes_now,
                proj_notes_tmpl,
                self._proj_note_and_h_pts,
                self._melody_h_rows,
            )
            if len(_NOTE_STAGE_SUMMARY_LRU) > 128:
                _NOTE_STAGE_SUMMARY_LRU.popitem(last=False)

        self.projected_build_score = self._estimate_projected_build_score()

        # Precompute fast per-ledger invariants (eliminates 300k redundant calls per 20 runs)
        self._pot_lv_score_bonus = (
            build_rank_white_dps_gain(self.projected_build_score, self.projected_build_score + 60.0) * 0.35
        )
        self._harm_lv_score_bonus = (
            build_rank_white_dps_gain(self.projected_build_score, self.projected_build_score + 120.0) * 0.45
        )
        self._role_shift_cache: dict[tuple[int, bool, bool, bool], float] = {}
        self._ctv_cache: dict[tuple[int, str, float, int, int, bool], float] = {}
        self._enh_ev_cache: dict[float | None, float] = {}
        self._note_pack_cache: dict[tuple[str, int], float] = {}
        if self.enhance_plus2_used < 5 and self.rem_enhances > 0.5:
            _p2 = r4_enhance_plus2_prob(self.enhance_plus2_used, self.enhance_streak_f)
            self._enh_lv5_bonus = 0.14 + 0.14 * _p2
            self._enh_lv5_pen = 0.12 + 0.12 * _p2
        else:
            self._enh_lv5_bonus = 0.0
            self._enh_lv5_pen = 0.0

        # Per-role probability that an unopened core dies at Lv.0 if not picked on the current draw
        # Accounts for remaining fixed TeamExp draws + expected affordable future shop drinks!
        est_future_drinks = min(13.0, max(0.0, (float(self.coins) + self.future_coins - self.rem_enhances * 95.0) / 175.0))
        expected_rem_lvs = self.rem_fixed_draws * 1.65 + self.rem_enhances * 1.25 + est_future_drinks * 1.62
        net_core_gap = max(0.0, float(self.total_raw_core_gap - self.zero_loss_donor_pts))
        surplus_opt_room = expected_rem_lvs - net_core_gap
        self.surplus_opt_room = surplus_opt_room
        # Continuous probability that grabbed optional levels fit inside the run's total level budget without starving cores
        self.opt_retention_prob = 1.0 / (1.0 + math.exp(-0.15 * (surplus_opt_room - 1.5)))
        self._plus3_opp_cost = self._compute_plus3_opp_cost()

        tot_rem_draws = self.rem_fixed_draws + (est_future_drinks if self.shop_visits < 4 else max(0.0, float(self.coins) / 180.0))
        r_weights = self._role_base_weights
        rw_sum = self._role_base_w_sum
        self.role_unopened_die_prob: list[float] = []
        for r in self.roles:
            s_idx = r.slot
            share_r = r_weights[s_idx] / float(rw_sum)
            # Main also gets specified drinks (~20% of shop drinks)
            spec_bonus = 0.20 * est_future_drinks if (s_idx == 0 and self.shop_visits < 4) else 0.0
            eff_role_draws = tot_rem_draws * share_r + spec_bonus
            c_r = self.role_reg_counts[s_idx]
            u_r = self.role_upgradable_counts[s_idx]
            unop_mand_r = self.role_unopened_lv6[s_idx] + self.role_unopened_must1[s_idx]
            if c_r < r.tau and (c_r + unop_mand_r) > r.tau:
                n_pre = r.tau - c_r
                n_post = (c_r + unop_mand_r) - r.tau
                pre_new_frac = sum(1.0 - r4_old_prob(c_step, s_idx) for c_step in range(c_r, r.tau)) / float(n_pre)
                pre_hit_rate = min(0.85, (3.0 * pre_new_frac) / float(max(1, 12 - c_r)))
                pre_exp_hits = eff_role_draws * 1.42 * pre_hit_rate

                w_cap = r4_role_weight(r.tau, s_idx)
                share_cap = w_cap / float(max(1, rw_sum - r_weights[s_idx] + w_cap))
                eff_draws_cap = tot_rem_draws * share_cap + spec_bonus
                post_hit_rate = min(0.85, (3.0 * 0.22) / float(max(1, 12 - r.tau)))
                post_exp_hits = eff_draws_cap * 1.0 * post_hit_rate

                expected_hits = (n_pre * pre_exp_hits + n_post * post_exp_hits) / float(unop_mand_r)
                self.role_unopened_die_prob.append(math.exp(-expected_hits))
            else:
                if c_r >= r.tau and u_r >= 3:
                    new_slot_frac = 0.22  # Must wait for enhance/upgrade to trigger 3-slot padding
                elif c_r >= r.tau:
                    new_slot_frac = max(0.33, (3 - u_r) / 3.0)
                else:
                    # Average new-card slot fraction across the trajectory c_r .. min(r.tau - 1, c_r + unop_mand_r)
                    c_end = min(r.tau - 1, c_r + max(0, unop_mand_r - 1))
                    steps = range(c_r, max(c_r, c_end) + 1)
                    new_slot_frac = sum(1.0 - r4_old_prob(c_step, s_idx) for c_step in steps) / float(len(steps))
                unowned_cnt = max(1, 12 - c_r)
                hit_rate_per_role_draw = min(0.85, (3.0 * new_slot_frac) / float(unowned_cnt))
                reroll_mult = 1.0 if (c_r >= r.tau and u_r >= 3) else 1.42
                expected_hits = eff_role_draws * reroll_mult * hit_rate_per_role_draw
                self.role_unopened_die_prob.append(math.exp(-expected_hits))

        # Coin shadow price (%DPS per coin) via lazy exact scale-invariant Dantzig knapsack dual
        self._lambda_coin: float | None = None
        self._computing_lambda: bool = False
        self._screen_ev_cache: dict[tuple[str, int | None, str, bool], float] = {}
        self._screen_dist_cache: dict[tuple[str, int | None, str, bool], list[tuple[float, float]]] = {}
        self._role_max3_cache: dict[tuple[int, str, bool], list[tuple[float, float]]] = {}
        self._draw_reroll_cache: dict[tuple[str, int | None, str, int, float], float] = {}

    @property
    def pot_engine(self) -> PotentialEngine:
        return PotentialEngine(self)

    @property
    def lambda_coin(self) -> float:
        if self._lambda_coin is not None:
            return self._lambda_coin
        if self._computing_lambda:
            return 0.0080
        self._computing_lambda = True
        try:
            self._lambda_coin = self._compute_coin_shadow_price()
        finally:
            self._computing_lambda = False
        return self._lambda_coin

    def _project_free_notes(self) -> dict[str, float]:
        proj = {k: float(v) for k, v in self.note_counts.items()}
        rem = self.rem_free_notes
        if rem <= 0.0 or not self.active_melody_pool:
            return proj
        if self.preferred_notes:
            # 4/5 Polya urn bias toward preferred notes, weighted slightly by current stock (alpha0=7)
            pref_weights = {m: 7.0 + max(0.0, proj.get(m, 0.0) * 0.35) for m in self.preferred_notes}
            w_sum = sum(pref_weights.values())
            for m, w in pref_weights.items():
                proj[m] = min(99.0, proj.get(m, 0.0) + rem * 0.80 * (w / w_sum))
            comp = [m for m in self.active_melody_pool if m not in pref_weights]
            if comp:
                per_c = (rem * 0.20) / len(comp)
                for m in comp:
                    proj[m] = min(99.0, proj.get(m, 0.0) + per_c)
        else:
            per_m = rem / len(self.active_melody_pool)
            for m in self.active_melody_pool:
                proj[m] = min(99.0, proj.get(m, 0.0) + per_m)
        # Note: off-tower elemental melodies (m in ELEMENT_MELODIES and m != master_note) get 0.0 free drops!
        return proj

    def _compute_proj_note_and_h_pts(self, proj_notes: dict[str, float]) -> float:
        proj_note_sum = 0.0
        for v in proj_notes.values():
            proj_note_sum += 99.0 if v > 99.0 else v
        proj_h_sum = 0
        if self.harmonies_spec:
            int_proj = {k: int(round(99.0 if v > 99.0 else v)) for k, v in proj_notes.items()}
            for _, lv_rows in self.harmonies_spec:
                lv_hit = 0
                prev_lv = -1
                is_sorted = True
                for lv, _ in lv_rows:
                    if lv < prev_lv:
                        is_sorted = False
                        break
                    prev_lv = lv
                iter_rows = lv_rows if is_sorted else sorted(lv_rows, key=lambda x: x[0])
                for lv, need in iter_rows:
                    if not need:
                        break
                    for mid, thr in need.items():
                        if int_proj.get(mid, 0) < thr:
                            break
                    else:
                        lv_hit = lv
                        continue
                    break
                proj_h_sum += lv_hit
        return proj_note_sum * 15.0 + proj_h_sum * 120.0

    def _estimate_projected_build_score(self) -> float:
        cur_reg_lvs = self._cur_reg_lvs
        c_div = (self.coins + self.future_coins) / 230.0
        exp_future_lvs = self.rem_fixed_draws * 1.65 + self.rem_enhances * 1.35 + (12.0 if c_div > 12.0 else c_div)
        raw_reg = cur_reg_lvs + exp_future_lvs
        proj_reg_lvs = 96.0 if raw_reg > 96.0 else raw_reg
        proj_pinks = 6 if self.shop_visits < 4 else (self.pink_core_count if self.pink_core_count > 6 else 6)
        return self._proj_note_and_h_pts + proj_reg_lvs * 60.0 + proj_pinks * 180.0

    def _compute_coin_shadow_price(self) -> float:
        """Scale-invariant Dantzig continuous-knapsack dual shadow price using live PotentialEngine & EconomyEngine EVs."""
        lam_key = (
            self._preset_sig,
            self.forbidden,
            self.has_tier_split,
            self.shop_visits,
            self.in_shop,
            self.shop_refresh_remaining,
            self._owned_items_sig,
            self.pink_core_count if self.shop_visits >= 4 else 6,
            self.plus3_used,
            self.enhance_plus2_used,
            self.enhance_streak_f,
            self.coins,
            self.master_note,
            self.core_note_ids,
            tuple(self.core_note_freq.items()),
            self._notes_items_sig,
            self._h_spec_imm_key,
            tuple(self.harmony_weights),
            tuple(self.base_harmony_weights),
        )
        cached_lam = _LAMBDA_COIN_LRU.get(lam_key)
        if cached_lam is not None:
            _LAMBDA_COIN_LRU.move_to_end(lam_key)
            return cached_lam

        rem_shops = (5 - self.shop_visits) if self.in_shop else max(0, 4 - self.shop_visits)
        eff_pages = (
            (max(0.50, float(rem_shops) - 0.35) if self.in_shop else float(rem_shops))
            + float(self.shop_refresh_remaining)
        )
        total_wealth = max(60.0, float(self.coins) + self.future_coins - 100.0 * float(self.shop_refresh_remaining))

        ps = self.projected_build_score
        g75 = build_rank_white_dps_gain(ps, ps + 75.0)
        if self.shop_visits >= 4 or not self.core_note_ids:
            note5_score_sig: Any = g75
        else:
            nc_get = self.note_counts.get
            if all(nc_get(m, 0) <= NOTE_COUNT_LIMIT - 5 for m in self.core_note_ids):
                note5_score_sig = g75
            else:
                sig_list: list[float] = []
                for m in self.core_note_ids:
                    c = nc_get(m, 0)
                    if c <= NOTE_COUNT_LIMIT - 5:
                        sig_list.append(g75)
                    elif c < NOTE_COUNT_LIMIT:
                        sig_list.append(build_rank_white_dps_gain(ps, ps + (NOTE_COUNT_LIMIT - c) * 15.0))
                    else:
                        sig_list.append(0.0)
                note5_score_sig = tuple(sig_list)
        note5_key = (
            self.master_note,
            self.core_note_ids,
            tuple(self.core_note_freq.items()),
            self._notes_items_sig,
            self.shop_visits,
            self._h_spec_imm_key,
            tuple(self.harmony_weights),
            tuple(self.base_harmony_weights),
            self._harm_lv_score_bonus,
            note5_score_sig,
        )
        v_note5_core = _NOTE5_VAL_LRU.get(note5_key)
        if v_note5_core is not None:
            _NOTE5_VAL_LRU.move_to_end(note5_key)
        else:
            ee_note = EconomyEngine(self, self.pot_engine)
            if self.shop_visits >= 4:
                v_note5_core = ee_note.random_notes_gain_value(5) * 1.12
            else:
                core_note_vals = [ee_note.note_pack_value(m, 5) for m in self.core_note_ids] if self.core_note_ids else []
                v_note5_core = (
                    (sum(core_note_vals) / len(core_note_vals))
                    if core_note_vals
                    else ee_note.random_notes_gain_value(5)
                )
            _NOTE5_VAL_LRU[note5_key] = v_note5_core
            if len(_NOTE5_VAL_LRU) > 512:
                _NOTE5_VAL_LRU.popitem(last=False)

        bucket_key = (
            self._preset_sig,
            self.forbidden,
            self.has_tier_split,
            self.shop_visits,
            self.in_shop,
            self.shop_refresh_remaining,
            self._owned_items_sig,
            self.plus3_used,
            self.enhance_plus2_used,
            self.enhance_streak_f,
            self.p_core_needs_donor,
            self.opt_retention_prob,
            tuple(self.role_unopened_die_prob),
            self.avg_core_upg_val,
            self._pot_lv_score_bonus,
            self._plus3_opp_cost,
            len(self.core_note_ids),
            v_note5_core,
        )
        buckets_tuple = _LAMBDA_BUCKETS_LRU.get(bucket_key)
        if buckets_tuple is not None:
            _LAMBDA_BUCKETS_LRU.move_to_end(bucket_key)
        else:
            # Query exact live screen, enhance, and note values on the identical Bellman utility scale used by shop/reroll decisions
            pe = self.pot_engine
            v_gen_raw = pe.expected_screen_value(role_mode="any", rarity_mode="regular", use_live_pity=False)
            # Bootstrap c_reroll from raw screen value (~1/4.3 of a drink) before running Bellman drink valuation
            boot_c_reroll = 40.0 * max(0.0040, v_gen_raw / 172.0)
            v_gen = pe.expected_draw_with_rerolls_value(
                role_mode="any",
                rarity_mode="regular",
                avail_coins_after_buy=160,
                reroll_unit_cost=boot_c_reroll,
            )
            v_main = pe.expected_draw_with_rerolls_value(
                role_mode="main",
                rarity_mode="regular",
                avail_coins_after_buy=160,
                reroll_unit_cost=boot_c_reroll,
            )
            v_drink_base = max(0.25, 0.80 * v_gen + 0.20 * max(v_gen * 0.65, v_main))

            ee = EconomyEngine(self, pe)
            avg_p2 = 0.36 if self.enhance_plus2_used < 5 else 0.0
            v_enh_base = max(0.25, ee.expected_enhance_value(plus2_prob_override=avg_p2))
            if self.unmaxed_core_count + self.unmaxed_other_count < 2 and self.shop_visits <= 1:
                # Early F1-F5 before cards are opened, future enhances will operate on opened cores (~1.25 * avg_core_upg_val)
                v_enh_base = max(v_enh_base, self.avg_core_upg_val * 1.22)

            free_pot_lvs = self.rem_fixed_draws * 1.55 + (1.25 if self.shop_visits == 0 else 0.0)
            rem_core_lvs = max(0.0, float(self.total_raw_core_gap - self.zero_loss_donor_pts) - free_pot_lvs * 0.72)
            rem_opt_lvs = self._rem_opt_lvs

            p3_share = min(1.0, self.plus3_rem / max(1.0, eff_pages * 1.8))
            p2_share = min(1.0, max(0, 5 - self.enhance_plus2_used) / max(1.0, float(rem_shops) * 2.0))
            drink_lvs = 1.48 + 0.38 * p3_share
            enh_lvs = 1.08 + 0.34 * p2_share

            cum_lvs = 0.0

            def _saturation_mult(unit_lvs: float, count: float) -> float:
                nonlocal cum_lvs
                if count <= 0.0:
                    return 0.0
                mid = cum_lvs + 0.5 * count * unit_lvs
                cum_lvs += count * unit_lvs
                if mid <= max(3.0, rem_core_lvs):
                    return 1.00
                if mid <= max(4.0, rem_core_lvs + rem_opt_lvs):
                    return 0.68
                return 0.16

            buckets: list[tuple[float, float]] = []

            def _add_bucket(unit_cost: float, count: float, unit_gain: float) -> None:
                if count > 0.01 and unit_cost > 0.0 and unit_gain > 0.0:
                    buckets.append((unit_gain / unit_cost, count * unit_cost))

            if rem_shops > 0:
                _add_bucket(60.0, float(rem_shops), v_enh_base * _saturation_mult(enh_lvs, float(rem_shops)))
            if eff_pages > 0.0:
                n_d100 = 0.74 * eff_pages
                _add_bucket(100.0, n_d100, v_drink_base * _saturation_mult(drink_lvs, n_d100))
            if rem_shops > 0:
                _add_bucket(120.0, float(rem_shops), v_enh_base * 0.96 * _saturation_mult(enh_lvs, float(rem_shops)))
            if eff_pages > 0.0:
                n_d160 = 1.38 * eff_pages
                _add_bucket(160.0, n_d160, v_drink_base * _saturation_mult(drink_lvs, n_d160))
            if rem_shops > 0:
                _add_bucket(180.0, float(rem_shops), v_enh_base * 0.92 * _saturation_mult(enh_lvs, float(rem_shops)))
            if eff_pages > 0.0:
                n_d200 = 2.13 * eff_pages
                _add_bucket(200.0, n_d200, v_drink_base * 0.97 * _saturation_mult(drink_lvs, n_d200))
            if rem_shops > 0:
                _add_bucket(260.0, float(rem_shops), v_enh_base * 0.88 * _saturation_mult(enh_lvs, float(rem_shops)))
                _add_bucket(340.0, float(rem_shops), v_enh_base * 0.84 * _saturation_mult(enh_lvs, float(rem_shops)))

            if eff_pages > 0.0 and v_note5_core > 0.02:
                core_share = min(0.75, max(0.25, len(self.core_note_ids) / 8.0))
                n_core_slots = 3.75 * core_share * eff_pages
                _add_bucket(45.0, 0.18 * n_core_slots, v_note5_core)
                _add_bucket(72.0, 0.32 * n_core_slots, v_note5_core)
                _add_bucket(90.0, 0.35 * n_core_slots, v_note5_core * 0.94)
                _add_bucket(216.0, 0.15 * n_core_slots, v_note5_core * 2.50)

            reroll_screens = self.rem_fixed_draws + eff_pages * 2.0
            if reroll_screens > 0.5:
                urg = 1.0 if self.total_unopened_lv6 >= 3 else (0.65 if self.total_unopened_lv6 >= 1 else 0.30)
                _add_bucket(40.0, reroll_screens * 0.28, v_gen * 0.26 * urg)
                _add_bucket(40.0, reroll_screens * 0.25, v_gen * 0.18 * urg)

            buckets.sort(key=lambda row: row[0], reverse=True)
            buckets_tuple = tuple(buckets)
            _LAMBDA_BUCKETS_LRU[bucket_key] = buckets_tuple
            if len(_LAMBDA_BUCKETS_LRU) > 1024:
                _LAMBDA_BUCKETS_LRU.popitem(last=False)

        if not buckets_tuple:
            res_lam = 0.0025
        else:
            acc = 0.0
            prev_eff = buckets_tuple[0][0]
            res_lam = max(0.0018, min(0.0180, buckets_tuple[-1][0] * 0.75))
            for eff, cost in buckets_tuple:
                if acc + cost >= total_wealth:
                    frac = max(0.0, min(1.0, (total_wealth - acc) / max(1.0, cost)))
                    lam = prev_eff * (1.0 - frac) + eff * frac
                    res_lam = max(0.0018, min(0.0180, lam))
                    break
                acc += cost
                prev_eff = eff
        _LAMBDA_COIN_LRU[lam_key] = res_lam
        if len(_LAMBDA_COIN_LRU) > 2048:
            _LAMBDA_COIN_LRU.popitem(last=False)
        return res_lam

    # ------------------------------------------------------------------
    # Card & Pool Marginal Valuation Helpers
    # ------------------------------------------------------------------

    def classify_card(self, role_name: str, pot_name: str, is_core_pink: bool = False) -> tuple[RoleSpec | None, str]:
        if is_core_pink:
            r = self.role_by_name.get(role_name)
            if r is not None:
                return (r, "pink") if pot_name in r.pink_cores else (r, "junk")
            for cand in self.roles:
                if pot_name in cand.pink_cores:
                    return cand, "pink"
            return None, "junk"
        r = self.role_by_name.get(role_name)
        if r is None:
            for cand in self.roles:
                if pot_name in cand.all_normals:
                    r = cand
                    break
        if r is None:
            return None, "junk"
        if pot_name in r.lv6_cores:
            return r, "lv6"
        if pot_name in r.lv1_must:
            return r, "must1"
        if pot_name in r.optionals:
            return r, "opt"
        return r, "junk"

    def _precompute_enh_dilute_factor(self, delta_unmaxed_other: int) -> float:
        if delta_unmaxed_other == 0 or self.rem_enhances <= 0.0 or self.unmaxed_core_count <= 0:
            return 0.0
        uc = self.unmaxed_core_count
        uo_before = max(0, self.unmaxed_other_count)
        uo_after = max(0, uo_before + delta_unmaxed_other)

        def _miss_prob(u_c: int, u_o: int) -> float:
            tot = u_c + u_o
            if tot <= 3:
                return 0.0 if u_c > 0 else 1.0
            if u_o < 3:
                return 0.0
            return (u_o * (u_o - 1) * (u_o - 2)) / float(tot * (tot - 1) * (tot - 2))

        p_miss_0 = _miss_prob(uc, uo_before)
        p_miss_1 = _miss_prob(uc, uo_after)
        conc_delta = (uo_after / float(max(3, uc + uo_after))) - (uo_before / float(max(3, uc + uo_before)))
        return self.rem_enhances * ((p_miss_1 - p_miss_0) + 0.16 * conc_delta)

    def enhance_pool_dilution_cost(self, delta_unmaxed_other: int, card_upg_val: float) -> float:
        """Exact hypergeometric enhance-pool dilution cost of adding/removing an unmaxed non-core card."""
        factor = self._enh_dilute_add_factor if delta_unmaxed_other > 0 else (
            self._enh_dilute_rem_factor if delta_unmaxed_other < 0 else 0.0
        )
        if factor == 0.0:
            return 0.0
        val_gap = max(0.0, self.avg_core_upg_val * 1.28 - card_upg_val)
        return factor * val_gap

    def role_slot_shift_value(self, r: RoleSpec, opens_new_regular: bool, finishes_to_lv6: bool, is_mandatory_target: bool) -> float:
        """Cached exact %DPS impact of changing role r's regular card count c_r and upgradable count u_r."""
        ck = (r.slot, opens_new_regular, finishes_to_lv6, is_mandatory_target)
        cached = self._role_shift_cache.get(ck)
        if cached is not None:
            return cached
        slot = r.slot
        c_now = self.role_reg_counts[slot]
        u_now = self.role_upgradable_counts[slot]
        c_next = c_now + (1 if opens_new_regular else 0)
        u_next = u_now + (1 if (opens_new_regular and not finishes_to_lv6) else (-1 if (not opens_new_regular and finishes_to_lv6) else 0))

        unop_mand_r = self.role_unopened_lv6[slot] + self.role_unopened_must1[slot]
        if opens_new_regular and is_mandatory_target:
            unop_mand_after = max(0, unop_mand_r - 1)
        else:
            unop_mand_after = unop_mand_r

        val = 0.0

        # 1) Slot-lock & pre-cap weight cliff protection when role r STILL has unopened mandatory targets
        if opens_new_regular and not is_mandatory_target and unop_mand_after > 0:
            free_after = r.tau - c_next
            if free_after < unop_mand_after:
                # Hard slot lock! Role r will hit tau BEFORE opening its mandatory core(s),
                # forcing 3-slot padding before the locked core can ever appear!
                val -= 5.80 * unop_mand_after
            elif free_after == unop_mand_after:
                # Zero buffer left: opening all but last core will drop r's weight to minimum pre-cap step (60/80)
                val -= 1.45

        # 2) 3-slot padding unlock bonus! When role r is ALREADY at cap (c_now >= r.tau) AND still has
        #    unopened mandatory targets (e.g. 7-core carry), finishing an owned card to Lv.6 so u_next < 3
        #    physically unlocks new-card padding slots!
        if finishes_to_lv6 and not opens_new_regular and c_now >= r.tau and unop_mand_r > 0:
            if u_now >= 3 and u_next < 3:
                val += 2.65
            elif u_now == 4 and u_next == 3:
                val += 0.95
            elif u_next < 3:
                val += 0.75

        # 3) Symmetric cross-role draw-routing effect on remaining general draws!
        if opens_new_regular and self.rem_fixed_draws > 0.0:
            w_before = self._role_base_weights
            s_before = self._role_base_w_sum
            w_slot_new = r4_role_weight(c_next, slot)
            s_after = max(1, s_before - w_before[slot] + w_slot_new)
            base_u = self._role_base_urgencies

            ev_before = 0.0
            ev_after = 0.0
            for i in range(len(self.roles)):
                u_i = base_u[i]
                if i == slot and is_mandatory_target:
                    u_i = max(0.0, u_i - 2.10 * self.roles[i].role_factor)
                ev_before += (w_before[i] / s_before) * u_i
                ev_after += ((w_slot_new if i == slot else w_before[i]) / s_after) * u_i
            # Scale over effective upcoming general + drink draws
            eff_draws = min(8.0, self.rem_fixed_draws + 2.0)
            val += (ev_after - ev_before) * eff_draws * 0.38

        self._role_shift_cache[ck] = val
        return val

    def _compute_plus3_opp_cost(self) -> float:
        if self.plus3_rem <= 0:
            return 0.0
        unop_6 = self.total_unopened_lv6
        if unop_6 <= 0:
            return 0.05
        # Expected future +3 procs across unopened Lv.6 cores, Lv.1 mechanics, and retained optionals
        unop_opt = sum(1 for r in self.roles for nm in r.optionals if self.owned_by_role[r.slot].get(nm, 0) <= 0)
        exp_p3 = (
            0.65 * float(unop_6)
            + 0.25 * float(self.total_unopened_must1)
            + 0.16 * self.opt_retention_prob * min(4.0, float(unop_opt))
        )
        ratio = exp_p3 / float(self.plus3_rem)
        collision_prob = min(0.95, 1.0 - math.exp(-0.92 * (ratio ** 1.65)))
        return collision_prob * self.avg_core_upg_val

    def plus3_quota_opportunity_cost(self) -> float:
        """Shadow cost of consuming 1 of the 10 global new-card 0->3 charges right now."""
        return self._plus3_opp_cost

    def card_transition_value(
        self,
        r: RoleSpec | None,
        pot_name: str,
        kind: str,
        old_lv: int,
        new_lv: int,
        *,
        is_enhance: bool,
    ) -> float:
        """Continuous net %DPS value of taking transition ``old_lv -> new_lv`` on ``(r, pot_name)``."""
        if kind == "pink":
            return 50.0
        if r is None or new_lv <= old_lv:
            return -20.0

        ol = int(old_lv)
        if ol < 0:
            ol = 0
        elif ol > 6:
            ol = 6
        nl = int(new_lv)
        if nl <= ol:
            nl = ol + 1
        if nl > 6:
            nl = 6
        if kind == "lv6" or kind == "must1":
            weight_val = r.core_weights.get(pot_name, r.role_factor)
        elif kind == "opt":
            weight_val = r.opt_weights.get(pot_name, 0.45)
        else:
            weight_val = 0.0
        ctv_key = (r.slot, kind, weight_val, ol, nl, is_enhance)
        cached_v = self._ctv_cache.get(ctv_key)
        if cached_v is not None:
            return cached_v
        span = nl - ol
        opens_new = (ol == 0)
        finishes_6 = (nl >= 6)

        val = 0.0

        if kind == "lv6":
            w = weight_val
            if opens_new:
                # MDP-consistent tie-break activation (0.16*w) + true Lv.0 stranding prevention (2.30*p_die*w) + level gain
                p_die = self.role_unopened_die_prob[r.slot]
                open_val = (0.16 + 2.30 * p_die) * w
                val += open_val + nl * (1.34 * w)
                if nl == 1:
                    # Premature 0->1 lock + old_prob pool-clog cost: opening a safe core at Lv.1 forfeits ~1.2 free birth
                    # levels AND adds 2 extra upgrade steps of pool clog before clearing (smoothly vanishes as p_die rises!)
                    unop_6_denom = self.total_unopened_lv6 if self.total_unopened_lv6 > 1 else 1
                    p3_ratio = float(self.plus3_rem) / float(unop_6_denom)
                    p3_avail = 1.0 if p3_ratio > 1.0 else p3_ratio
                    clog_pen = 0.34 if self.role_reg_counts[r.slot] < r.tau else 0.0
                    val -= (1.0 - p_die) * (0.88 + 0.52 * p3_avail + clog_pen) * w
            else:
                val += span * (1.34 * w)
                if finishes_6:
                    # Finishing an owned Lv.6 core permanently shrinks both enhance and old_prob upgrade pools
                    val += 0.26 * w
            if opens_new or finishes_6:
                val += self.role_slot_shift_value(r, opens_new, finishes_6, is_mandatory_target=True)
            if not is_enhance and opens_new and nl >= 3 and self.plus3_rem > 0:
                val -= self._plus3_opp_cost

        elif kind == "must1":
            w = weight_val
            if opens_new:
                p_die = self.role_unopened_die_prob[r.slot]
                val += (1.42 + 2.50 * p_die) * w
                extra_donor = nl - 1 if nl > 1 else 0
            else:
                extra_donor = span

            eff_must1_step = 0.25
            if extra_donor > 0:
                core_ref = 0.86 * self.avg_core_upg_val
                opt_ret_scale = 0.35 + 0.65 * self.opt_retention_prob
                must1_direct_step = 0.22 * w * (0.25 + 0.75 * self.opt_retention_prob)

                d_a_new = extra_donor if extra_donor < self.rem_5pt_total_room else self.rem_5pt_total_room
                rem_a = extra_donor - d_a_new
                disp_room = self.rem_5pt_zero_loss_room - self.rem_5pt_total_room
                if disp_room < 0:
                    disp_room = 0
                d_a_disp = rem_a if rem_a < disp_room else disp_room
                d_a_over = rem_a - d_a_disp

                eff_opt_dw = self._best_opt_w * self.opt_retention_prob
                if self._best_owned_opt_donor_w > eff_opt_dw:
                    eff_opt_dw = self._best_owned_opt_donor_w
                disp_core_step = 0.80 * eff_opt_dw * opt_ret_scale
                if disp_core_step < must1_direct_step:
                    disp_core_step = must1_direct_step
                if disp_core_step > core_ref:
                    disp_core_step = core_ref
                branch_a = d_a_new * core_ref + d_a_disp * disp_core_step + d_a_over * must1_direct_step

                tot_opt_gap = self.total_opt_gap
                stage_b_room = self.rem_5pt_zero_loss_room if self.rem_5pt_zero_loss_room < tot_opt_gap else tot_opt_gap
                d_b_opt = extra_donor if extra_donor < stage_b_room else stage_b_room
                d_b_over = extra_donor - d_b_opt
                b_opt_step = 0.62 * self._best_opt_w
                if b_opt_step < must1_direct_step:
                    b_opt_step = must1_direct_step
                branch_b = d_b_opt * b_opt_step + d_b_over * must1_direct_step

                p_c = self.p_core_needs_donor
                donor_gain = p_c * branch_a + (1.0 - p_c) * branch_b
                val += donor_gain
                if not opens_new:
                    eff_must1_step = donor_gain / float(span)

            # Dilution cost if card enters/stays unmaxed in enhance pool
            if opens_new and not finishes_6:
                val -= self.enhance_pool_dilution_cost(+1, 0.25)
            elif not opens_new and finishes_6:
                dil_step = (eff_must1_step if eff_must1_step > 0.25 else 0.25) if is_enhance else 0.25
                val -= self.enhance_pool_dilution_cost(-1, dil_step)

            if opens_new or finishes_6:
                val += self.role_slot_shift_value(r, opens_new, finishes_6, is_mandatory_target=opens_new)
            if not is_enhance and opens_new and nl >= 3 and self.plus3_rem > 0:
                val -= self._plus3_opp_cost

        elif kind == "opt":
            raw_ow = weight_val
            ow = raw_ow * (0.35 + 0.65 * self.opt_retention_prob)
            direct_open = 0.88 * ow
            direct_step = 0.80 * ow
            # Levels >= 2 within the 5-pt edit room transfer 1-for-1 into Lv.6 cores when cores need donors,
            # and remain as real combat optional levels when cores finish natively!
            core_cand = 0.94 * self.avg_core_upg_val
            hi_step = direct_step if direct_step >= core_cand else core_cand
            transfer_step_val = self.p_core_needs_donor * hi_step + (1.0 - self.p_core_needs_donor) * direct_step
            if opens_new:
                extra_lvs = nl - 1
                useful_d = extra_lvs if extra_lvs < self.rem_5pt_total_room else self.rem_5pt_total_room
                rem_lvs = extra_lvs - useful_d
                val += direct_open + useful_d * transfer_step_val + rem_lvs * direct_step
                if not finishes_6:
                    val -= self.enhance_pool_dilution_cost(+1, direct_step)
            else:
                useful_d = span if span < self.rem_5pt_total_room else self.rem_5pt_total_room
                rem_lvs = span - useful_d
                upg_gain = useful_d * transfer_step_val + rem_lvs * direct_step
                val += upg_gain
                if finishes_6:
                    eff_opt_step = upg_gain / float(span)
                    dil_step = (eff_opt_step if eff_opt_step > direct_step else direct_step) if is_enhance else direct_step
                    val -= self.enhance_pool_dilution_cost(-1, dil_step)

            if opens_new or finishes_6:
                val += self.role_slot_shift_value(r, opens_new, finishes_6, is_mandatory_target=False)
            if not is_enhance and opens_new and nl >= 3 and self.plus3_rem > 0:
                eff_last_step = transfer_step_val if self.rem_5pt_total_room >= 2 else direct_step
                cap_p3 = eff_last_step * 0.88
                val -= cap_p3 if cap_p3 < self._plus3_opp_cost else self._plus3_opp_cost

        else:  # "junk" (off-preset non-forbidden card)
            direct_step = 0.05
            if opens_new:
                # Never voluntarily open an off-preset junk card ahead of rerolling unless all preset targets are maxed
                base_open = 0.08 if self._all_preset_done else -0.35
                val += base_open + 0.03 * nl - self.enhance_pool_dilution_cost(+1, direct_step)
            else:
                # Already-owned off-preset card: only late-run stop-loss 5-pt donor value when cores still need donors
                donor_room = self.rem_5pt_zero_loss_room if self._all_preset_done else self.rem_5pt_total_room
                useful_d = (span if span < donor_room else donor_room) if self.shop_visits >= 3 else 0
                recip_val = self.p_core_needs_donor * (self.avg_core_upg_val * 0.45) + 0.04
                upg_gain = useful_d * recip_val + (span - useful_d) * 0.04
                val += upg_gain
                if finishes_6:
                    eff_j_step = upg_gain / float(span)
                    dil_step = (eff_j_step if eff_j_step > direct_step else direct_step) if is_enhance else direct_step
                    val -= self.enhance_pool_dilution_cost(-1, dil_step)

            if opens_new or finishes_6:
                shift_v = self.role_slot_shift_value(r, opens_new, finishes_6, is_mandatory_target=False)
                if opens_new and not self._all_preset_done and shift_v > 0.0:
                    unop_mand_r = self.role_unopened_lv6[r.slot] + self.role_unopened_must1[r.slot]
                    cap_s = 0.0 if unop_mand_r > 0 else 0.95
                    if shift_v > cap_s:
                        shift_v = cap_s
                val += shift_v
            if not is_enhance and opens_new and nl >= 3 and self.plus3_rem > 0:
                val -= self._plus3_opp_cost * 1.20

        # BuildScore white-stat contribution (+60 score per level, precomputed per ledger)
        val += span * self._pot_lv_score_bonus

        # Enhance 5x +2 anti-waste adjustment on Lv.5 boundary while +2 charges remain
        if self._enh_lv5_bonus > 0.0:
            if ol == 5 and nl == 6:
                w_scale = 1.0 if kind == "lv6" else 0.45
                val += self._enh_lv5_bonus * w_scale
            elif ol < 5 and nl == 5:
                w_scale_pen = 1.0 if (kind == "lv6" or is_enhance) else 0.45
                val -= self._enh_lv5_pen * w_scale_pen

        self._ctv_cache[ctv_key] = val
        return val


class PotentialEngine:
    """Continuous potential card evaluator & dynamic 40c upper-tail reroll solver."""

    def __init__(self, ledger: CeilingLedger) -> None:
        self.ledger = ledger
        self._screen_ev_cache = ledger._screen_ev_cache
        self._screen_dist_cache = ledger._screen_dist_cache
        self._role_max3_cache = ledger._role_max3_cache
        self._draw_reroll_cache = ledger._draw_reroll_cache

    def score_offer(self, offer: ScreenOffer, *, is_enhance: bool) -> float:
        if offer.is_forbidden:
            return -1000.0
        if offer.is_core_pink:
            return 50.0 if offer.kind == "pink" else -5.0
        r = self.ledger.roles[offer.slot] if 0 <= offer.slot < len(self.ledger.roles) else self.ledger.role_by_name.get(offer.role)
        return self.ledger.card_transition_value(
            r,
            offer.name,
            offer.kind,
            offer.old_lv,
            offer.new_lv,
            is_enhance=is_enhance,
        )

    def expected_new_card_spans(self, *, first_card: bool = True) -> tuple[tuple[int, float], ...]:
        """Exact R4 (P, Q, plus3_rem) new-card span distribution."""
        L = self.ledger
        if L.plus3_rem <= 0:
            if first_card and L.obs_p:
                return ((2, 1.0),)
            return ((1, 0.329), (2, 0.671))

        if first_card and L.obs_p:
            if L.obs_q:
                return ((3, 1.0),)
            return ((2, 1.0 / 3.0), (3, 2.0 / 3.0))

        p_lv1 = 0.329
        p_jump = 0.671
        if first_card and L.obs_q:
            return ((1, p_lv1), (3, p_jump))
        return ((1, p_lv1), (2, p_jump / 3.0), (3, p_jump * 2.0 / 3.0))

    def expected_role_slot_values(
        self,
        r: RoleSpec,
        rarity_mode: str,
        *,
        first_card: bool = False,
    ) -> list[tuple[float, float]]:
        """Return the exact R4 probability-weighted ``(prob, %DPS)`` distribution for role ``r``."""
        L = self.ledger
        owned_r = L.owned_by_role[r.slot]
        c_r = L.role_reg_counts[r.slot]
        rare_set = r.rare_set
        forb_r = r.forbidden_cards
        kinds_r = r.card_kinds
        ctv = L.card_transition_value

        old_rare: list[tuple[str, int]] = []
        old_comm: list[tuple[str, int]] = []
        for nm, lv in owned_r.items():
            if 1 <= lv < 6:
                if nm in rare_set:
                    old_rare.append((nm, lv))
                elif nm in r.common_set:
                    old_comm.append((nm, lv))

        n_old_elig = (
            len(old_rare)
            if rarity_mode == "rare"
            else (len(old_comm) if rarity_mode == "common" else len(old_rare) + len(old_comm))
        )
        if c_r >= r.tau:
            p_old = 1.0 if n_old_elig >= 3 else (n_old_elig / 3.0)
        else:
            p_old = r4_old_prob(c_r, r.slot)

        def _weighted_pool(rare_vals: list[float], comm_vals: list[float]) -> list[tuple[float, float]]:
            if rarity_mode == "rare":
                src = rare_vals
                return [(1.0 / len(src), v) for v in src] if src else []
            if rarity_mode == "common":
                src = comm_vals
                return [(1.0 / len(src), v) for v in src] if src else []
            if rare_vals and comm_vals:
                pr = 0.20 / len(rare_vals)
                pc = 0.80 / len(comm_vals)
                return [(pr, v) for v in rare_vals] + [(pc, v) for v in comm_vals]
            src = rare_vals or comm_vals
            return [(1.0 / len(src), v) for v in src] if src else []

        old_dist: list[tuple[float, float]] = []
        if n_old_elig > 0 and p_old > 0.0:
            if rarity_mode == "rare":
                old_r_vals = [
                    -25.0 if nm in forb_r else ctv(r, nm, kinds_r.get(nm, "junk"), lv, 6 if lv >= 5 else lv + 1, is_enhance=False)
                    for nm, lv in old_rare
                ]
                old_dist = _weighted_pool(old_r_vals, [])
            elif rarity_mode == "common":
                old_c_vals = [
                    -25.0 if nm in forb_r else ctv(r, nm, kinds_r.get(nm, "junk"), lv, 6 if lv >= 5 else lv + 1, is_enhance=False)
                    for nm, lv in old_comm
                ]
                old_dist = _weighted_pool([], old_c_vals)
            else:
                old_r_vals = [
                    -25.0 if nm in forb_r else ctv(r, nm, kinds_r.get(nm, "junk"), lv, 6 if lv >= 5 else lv + 1, is_enhance=False)
                    for nm, lv in old_rare
                ]
                old_c_vals = [
                    -25.0 if nm in forb_r else ctv(r, nm, kinds_r.get(nm, "junk"), lv, 6 if lv >= 5 else lv + 1, is_enhance=False)
                    for nm, lv in old_comm
                ]
                old_dist = _weighted_pool(old_r_vals, old_c_vals)

        if p_old >= 1.0 and old_dist:
            return old_dist

        spans = self.expected_new_card_spans(first_card=first_card)
        new_val_memo: dict[tuple[str, float], float] = {}
        meta_r = r.card_meta

        rare_new_vals: list[float] = []
        if rarity_mode != "common":
            for nm in r.rare_normals:
                if nm in owned_r:
                    continue
                if nm in forb_r:
                    rare_new_vals.append(-25.0)
                    continue
                mk = meta_r.get(nm, ("junk", 0.0))
                nv = new_val_memo.get(mk)
                if nv is None:
                    kind = mk[0]
                    acc = 0.0
                    for sp, prob in spans:
                        acc += prob * ctv(r, nm, kind, 0, sp, is_enhance=False)
                    new_val_memo[mk] = acc
                    nv = acc
                rare_new_vals.append(nv)

        comm_new_vals: list[float] = []
        if rarity_mode != "rare":
            for nm in r.common_normals:
                if nm in owned_r:
                    continue
                if nm in forb_r:
                    comm_new_vals.append(-25.0)
                    continue
                mk = meta_r.get(nm, ("junk", 0.0))
                nv = new_val_memo.get(mk)
                if nv is None:
                    kind = mk[0]
                    acc = 0.0
                    for sp, prob in spans:
                        acc += prob * ctv(r, nm, kind, 0, sp, is_enhance=False)
                    new_val_memo[mk] = acc
                    nv = acc
                comm_new_vals.append(nv)

        if rarity_mode == "rare":
            new_dist = _weighted_pool(rare_new_vals, [])
        elif rarity_mode == "common":
            new_dist = _weighted_pool([], comm_new_vals)
        else:
            new_dist = _weighted_pool(rare_new_vals, comm_new_vals)

        if not new_dist and not old_dist:
            return [(1.0, 0.0)]
        if not new_dist:
            return old_dist
        if not old_dist or p_old <= 0.0:
            return new_dist
        p_new = 1.0 - p_old
        return [(p_old * p, v) for p, v in old_dist] + [(p_new * p, v) for p, v in new_dist]

    @staticmethod
    def _max_of_3_dist(dist: list[tuple[float, float]]) -> list[tuple[float, float]]:
        """Exact discrete distribution ``[(w_i, v_i), ...]`` of max(X1, X2, X3)."""
        if not dist:
            return [(1.0, 0.0)]
        if len(dist) == 1:
            return [(1.0, dist[0][1])]
        sv = sorted(dist, key=_ITEM1)
        out: list[tuple[float, float]] = []
        cdf_prev = 0.0
        for p, v in sv:
            cdf_now = min(1.0, cdf_prev + p)
            w = cdf_now * cdf_now * cdf_now - cdf_prev * cdf_prev * cdf_prev
            if w > 1e-9:
                if out and out[-1][1] == v:
                    out[-1] = (out[-1][0] + w, v)
                else:
                    out.append((w, v))
            cdf_prev = cdf_now
        return out or [(1.0, sv[-1][1])]

    @staticmethod
    def _sample_without_replacement_max_dist(vals: list[float], m: int) -> list[tuple[float, float]]:
        """Exact distribution ``[(prob, max_val), ...]`` of ``max(rng.sample(vals, m))`` for ``0 <= m <= 3``."""
        if m <= 0 or not vals:
            return [(1.0, -1e9)]
        n = len(vals)
        sv = sorted(vals, reverse=True)
        if m >= n:
            return [(1.0, sv[0])]
        if m == 1:
            p = 1.0 / float(n)
            return [(p, v) for v in sv]
        if m == 2:
            denom = float(n * (n - 1)) * 0.5
            return [((n - 1 - i) / denom, sv[i]) for i in range(n - 1)]
        if m == 3:
            denom = float(n * (n - 1) * (n - 2)) / 6.0
            return [(((n - 1 - i) * (n - 2 - i) * 0.5) / denom, sv[i]) for i in range(n - 2)]
        raise ValueError(f"Unexpected sample size m={m}")

    @classmethod
    def _exact_r4_padding_max_dist(
        cls,
        rare_vals: list[float],
        comm_vals: list[float],
        k_new: int,
        old_floor: float = -1e9,
    ) -> list[tuple[float, float]]:
        """Exact R4 ``r4_quality_count`` + hypergeometric without-replacement maximum distribution."""
        nr = len(rare_vals)
        nc = len(comm_vals)
        if k_new <= 0 or (nr + nc) == 0:
            return [(1.0, old_floor if old_floor > -1e8 else 0.0)]
        if (nr + nc) <= k_new:
            all_v = [v for v in (old_floor, *rare_vals, *comm_vals) if v > -1e8]
            return [(1.0, max(all_v) if all_v else 0.0)]

        kr_probs: dict[int, float] = {}
        min_kr = max(0, k_new - nc)
        max_kr = min(k_new, nr)
        for raw, p_raw in _BINOM_RARE_PROBS[k_new]:
            kr = min(max_kr, max(min_kr, raw))
            kr_probs[kr] = kr_probs.get(kr, 0.0) + p_raw

        pairs: list[tuple[float, float]] = []
        for kr, p_kr in kr_probs.items():
            kc = k_new - kr
            r_dist = cls._sample_without_replacement_max_dist(rare_vals, kr)
            c_dist = cls._sample_without_replacement_max_dist(comm_vals, kc)
            for pr, vr in r_dist:
                mr = vr if vr >= old_floor else old_floor
                p_rc_base = p_kr * pr
                for pc, vc in c_dist:
                    mv = vc if vc >= mr else mr
                    if mv <= -1e8:
                        mv = 0.0
                    pairs.append((p_rc_base * pc, mv))

        pairs.sort(key=_ITEM1)
        out: list[tuple[float, float]] = []
        for p, v in pairs:
            if p <= 1e-12:
                continue
            if out and abs(out[-1][1] - v) <= 1e-9:
                out[-1] = (out[-1][0] + p, out[-1][1])
            else:
                out.append((p, v))
        return out or [(1.0, old_floor if old_floor > -1e8 else 0.0)]

    def _role_max_dist(self, r: RoleSpec, rarity_mode: str, eff_pity: bool) -> list[tuple[float, float]]:
        rk = (r.slot, rarity_mode, eff_pity)
        cached = self._role_max3_cache.get(rk)
        if cached is not None:
            return cached
        L = self.ledger
        s_idx = r.slot
        has_unop_mand = (L.role_unopened_lv6[s_idx] + L.role_unopened_must1[s_idx]) > 0
        gk = (
            L._preset_sig,
            L.forbidden,
            L.has_tier_split,
            s_idx,
            L._role_owned_sigs[s_idx],
            L.role_reg_counts,
            L.role_unopened_lv6,
            L.role_unopened_must1,
            L.role_opened_core_gap,
            L.unmaxed_core_count,
            L.unmaxed_other_count,
            L.rem_5pt_zero_loss_room,
            L.rem_5pt_total_room,
            L._all_preset_done,
            L.shop_visits,
            L.in_shop,
            L.plus3_used,
            L.enhance_plus2_used,
            L.enhance_streak_f,
            L.p_core_needs_donor,
            L.opt_retention_prob if (r.optionals or r.lv1_must) else 0.0,
            (L.total_opt_gap, L._best_owned_opt_donor_w) if r.lv1_must else (0, 0.0),
            L.role_unopened_die_prob[s_idx] if has_unop_mand else 0.0,
            L.avg_core_upg_val,
            L._pot_lv_score_bonus,
            L._plus3_opp_cost if L.plus3_rem > 0 else 0.0,
            L._best_opt_w,
            L._enh_dilute_add_factor,
            L._enh_dilute_rem_factor,
            L._enh_lv5_bonus,
            L._enh_lv5_pen,
            rarity_mode,
            eff_pity,
            (L.obs_p, L.obs_q) if eff_pity else (False, False),
        )
        g_cached = _GLOBAL_ROLE_MAX3_LRU.get(gk)
        if g_cached is not None:
            _GLOBAL_ROLE_MAX3_LRU.move_to_end(gk)
            self._role_max3_cache[rk] = g_cached
            return g_cached
        if L.role_reg_counts[s_idx] >= r.tau and L.role_upgradable_counts[s_idx] < 3 and rarity_mode == "regular":
            owned_r = L.owned_by_role[s_idx]
            unowned_rare = [nm for nm in r.rare_normals if nm not in owned_r]
            unowned_comm = [nm for nm in r.common_normals if nm not in owned_r]
            old_cards = [(nm, lv) for nm, lv in owned_r.items() if 1 <= lv < 6]
            spans = self.expected_new_card_spans(first_card=eff_pity)
            forb_r = r.forbidden_cards
            kinds_r = r.card_kinds
            ctv = L.card_transition_value

            old_floor = -1e9
            for nm, lv in old_cards:
                v_old = (
                    -25.0
                    if nm in forb_r
                    else ctv(r, nm, kinds_r.get(nm, "junk"), lv, 6 if lv >= 5 else lv + 1, is_enhance=False)
                )
                if v_old > old_floor:
                    old_floor = v_old

            new_val_memo_p: dict[tuple[str, float], float] = {}
            core_w_r = r.core_weights
            opt_w_r = r.opt_weights
            rf_r = r.role_factor

            def _new_val(nm: str) -> float:
                if nm in forb_r:
                    return -25.0
                kind = kinds_r.get(nm, "junk")
                if kind == "lv6" or kind == "must1":
                    mk = (kind, core_w_r.get(nm, rf_r))
                elif kind == "opt":
                    mk = (kind, opt_w_r.get(nm, 0.45))
                else:
                    mk = ("junk", 0.0)
                cached_nv = new_val_memo_p.get(mk)
                if cached_nv is not None:
                    return cached_nv
                acc = 0.0
                for sp, prob in spans:
                    acc += prob * ctv(r, nm, kind, 0, sp, is_enhance=False)
                new_val_memo_p[mk] = acc
                return acc

            rare_vals = [_new_val(nm) for nm in unowned_rare]
            comm_vals = [_new_val(nm) for nm in unowned_comm]
            k_new = max(0, 3 - len(old_cards))
            res = self._exact_r4_padding_max_dist(rare_vals, comm_vals, k_new, old_floor)
        else:
            res = self._max_of_3_dist(self.expected_role_slot_values(r, rarity_mode, first_card=eff_pity))
        self._role_max3_cache[rk] = res
        _GLOBAL_ROLE_MAX3_LRU[gk] = res
        if len(_GLOBAL_ROLE_MAX3_LRU) > 4096:
            _GLOBAL_ROLE_MAX3_LRU.popitem(last=False)
        return res

    def screen_max_distribution(
        self,
        *,
        role_mode: str = "any",
        bound_slot: int | None = None,
        rarity_mode: str = "regular",
        use_live_pity: bool = True,
    ) -> list[tuple[float, float]]:
        """Exact probability distribution of the best card's %DPS on a 3-card screen."""
        L = self.ledger
        if not L.roles:
            return [(1.0, 0.0)]
        eff_pity = bool(use_live_pity and (L.obs_p or (L.obs_q and L.plus3_rem > 0)))
        ck = (role_mode, bound_slot, rarity_mode, eff_pity)
        cached = self._screen_dist_cache.get(ck)
        if cached is not None:
            return cached

        if role_mode == "main":
            res = self._role_max_dist(L.roles[0], rarity_mode, eff_pity)
            self._screen_dist_cache[ck] = res
            return res

        if role_mode == "bound" and bound_slot is not None and 0 <= bound_slot < len(L.roles):
            res = self._role_max_dist(L.roles[bound_slot], rarity_mode, eff_pity)
            self._screen_dist_cache[ck] = res
            return res

        if role_mode == "support" and len(L.roles) >= 3:
            d1 = self._role_max_dist(L.roles[1], rarity_mode, eff_pity)
            d2 = self._role_max_dist(L.roles[2], rarity_mode, eff_pity)
            res = [(0.5 * w, v) for w, v in d1] + [(0.5 * w, v) for w, v in d2]
            self._screen_dist_cache[ck] = res
            return res

        role_dists: list[tuple[int, list[tuple[float, float]]]] = []
        for r in L.roles:
            if not L._role_has_unmaxed_normal[r.slot]:
                continue
            w = L._role_base_weights[r.slot]
            d_r = self._role_max_dist(r, rarity_mode, eff_pity)
            role_dists.append((w, d_r))
        if not role_dists:
            return [(1.0, 0.0)]
        w_tot = float(max(1, sum(w for w, _ in role_dists)))
        res = [((rw / w_tot) * pw, v) for rw, d_r in role_dists for pw, v in d_r]
        self._screen_dist_cache[ck] = res
        return res

    def expected_screen_value(
        self,
        *,
        role_mode: str = "any",          # "any" | "main" | "support" | "bound"
        bound_slot: int | None = None,
        rarity_mode: str = "regular",    # "regular" | "rare" | "common"
        use_live_pity: bool = True,
    ) -> float:
        """Expected %DPS value of the best card on a single 3-card potential screen."""
        L = self.ledger
        eff_pity = bool(use_live_pity and (L.obs_p or (L.obs_q and L.plus3_rem > 0)))
        ck = (role_mode, bound_slot, rarity_mode, eff_pity)
        cached = self._screen_ev_cache.get(ck)
        if cached is not None:
            return cached
        dist = self.screen_max_distribution(
            role_mode=role_mode,
            bound_slot=bound_slot,
            rarity_mode=rarity_mode,
            use_live_pity=eff_pity,
        )
        res = sum(w * v for w, v in dist)
        self._screen_ev_cache[ck] = res
        return res

    def expected_draw_with_rerolls_value(
        self,
        *,
        role_mode: str = "any",
        bound_slot: int | None = None,
        rarity_mode: str = "regular",
        avail_coins_after_buy: int | None = None,
        max_rerolls: int = 3,
        reroll_unit_cost: float | None = None,
    ) -> float:
        """Exact backward Bellman optimal-stopping %DPS value of a draw over up to ``max_rerolls`` 40c rerolls."""
        L = self.ledger
        rem_c = L.coins if avail_coins_after_buy is None else max(0, avail_coins_after_buy)
        k_steps = min(max(0, int(max_rerolls)), rem_c // 40)
        if k_steps <= 0:
            return self.expected_screen_value(
                role_mode=role_mode,
                bound_slot=bound_slot,
                rarity_mode=rarity_mode,
                use_live_pity=False,
            )
        c_reroll = (40.0 * L.lambda_coin) if reroll_unit_cost is None else float(reroll_unit_cost)
        dr_key = (role_mode, bound_slot, rarity_mode, k_steps, c_reroll)
        cached_dr = self._draw_reroll_cache.get(dr_key)
        if cached_dr is not None:
            return cached_dr
        dist = self.screen_max_distribution(
            role_mode=role_mode,
            bound_slot=bound_slot,
            rarity_mode=rarity_mode,
            use_live_pity=False,
        )
        val = self.expected_screen_value(
            role_mode=role_mode,
            bound_slot=bound_slot,
            rarity_mode=rarity_mode,
            use_live_pity=False,
        )
        for _ in range(k_steps):
            thresh = val - c_reroll
            acc = 0.0
            for w, v in dist:
                acc += w * (v if v >= thresh else thresh)
            val = acc
        self._draw_reroll_cache[dr_key] = val
        return val

    def choose_on_screen(
        self,
        offers: list[ScreenOffer],
        *,
        source: str,
        can_refresh: bool,
        refresh_cost: int,
        coins_now: int,
        potential_scopes: list[str] | tuple[str, ...] = (),
        rem_refreshes_after: int = 2,
        refresh_count: int = 0,
    ) -> tuple[ScreenOffer | None, float, str]:
        """Decide whether to pick the best card on screen or pay ``refresh_cost`` to reroll.

        Returns ``(chosen_offer_or_None_to_refresh, best_score, reason)``.
        """
        if not offers:
            return None, -1000.0, "无候选潜能"

        is_enhance = (source == "enhance")
        scored: list[tuple[float, int, ScreenOffer]] = []
        for off in offers:
            sc = self.score_offer(off, is_enhance=is_enhance)
            scored.append((sc, -off.index, off))

        if is_enhance:
            L_enh = self.ledger
            core_floor_by_span: dict[int, float] = {}
            for sc_c, _, off_c in scored:
                if off_c.kind == "lv6" and not off_c.is_forbidden:
                    for sp_k in (1, 2):
                        if off_c.span >= sp_k:
                            prev_f = core_floor_by_span.get(sp_k)
                            if prev_f is None or sc_c < prev_f:
                                core_floor_by_span[sp_k] = sc_c
            if core_floor_by_span:
                adjusted_scored: list[tuple[float, int, ScreenOffer]] = []
                for sc_o, neg_idx, off_o in scored:
                    if (
                        off_o.kind in ("opt", "must1", "junk")
                        and not off_o.is_core_pink
                        and not off_o.is_forbidden
                    ):
                        r_o = (
                            L_enh.roles[off_o.slot]
                            if 0 <= off_o.slot < len(L_enh.roles)
                            else L_enh.role_by_name.get(off_o.role)
                        )
                        is_heart_opt = (
                            off_o.kind == "opt"
                            and r_o is not None
                            and off_o.name in r_o.heart_set
                        )
                        is_pad_unlock = (
                            r_o is not None
                            and off_o.new_lv >= 6
                            and L_enh.role_slot_shift_value(r_o, False, True, is_mandatory_target=False) >= 0.50
                        )
                        if not is_heart_opt and not is_pad_unlock:
                            sp_req = 1 if off_o.span <= 1 else 2
                            c_floor = core_floor_by_span.get(sp_req)
                            if c_floor is not None and sc_o >= c_floor:
                                sc_o = c_floor - 0.02 + 0.015 * (sc_o / (abs(sc_o) + 4.0))
                    adjusted_scored.append((sc_o, neg_idx, off_o))
                scored = adjusted_scored

        scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
        best_score, _, best_offer = scored[0]

        if best_offer.kind == "pink":
            return best_offer, best_score, "粉核必拿"
        if best_offer.is_core_pink:
            return best_offer, best_score, "粉核兜底"

        if is_enhance:
            if best_offer.is_forbidden:
                return None, best_score, "全屏禁抓卡"
            if best_offer.kind == "lv6" and best_offer.span >= 2:
                return best_offer, best_score, "高跨度核心直接拿取"
            return best_offer, best_score, "同屏最优直接拿取"

        # Exact Jensen upper-bound dominance: a multi-level (0->2 / 0->3) Lv.6 core hit strictly exceeds
        # any discounted 3-card screen average minus 40c reroll cost; return immediately without shadow-price solve.
        if best_offer.kind == "lv6" and best_offer.span >= 2 and not best_offer.is_forbidden:
            return best_offer, best_score, "高跨度核心直接拿取"

        if not can_refresh or refresh_cost <= 0 or coins_now < refresh_cost:
            if best_offer.is_forbidden:
                return None, best_score, "全屏禁抓卡"
            return best_offer, best_score, "同屏最优直接拿取"

        # Determine role & rarity lock on this draw screen for exact reroll EV
        # Guard against stale last_consequence from a prior floor's dialogue when team_level OCR was skipped
        scopes = set(potential_scopes)
        if source != "specified_drink":
            if "main" in scopes and any(off.slot in (1, 2) for off in offers):
                scopes.clear()
            elif "support" in scopes and any(off.slot == 0 for off in offers):
                scopes.clear()
            if "rare" in scopes and any(
                0 <= off.slot < len(self.ledger.roles) and off.name in self.ledger.roles[off.slot].common_set
                for off in offers
            ):
                scopes.discard("rare")
            elif "common" in scopes and any(
                0 <= off.slot < len(self.ledger.roles) and off.name in self.ledger.roles[off.slot].rare_set
                for off in offers
            ):
                scopes.discard("common")
        if source == "specified_drink" or "main" in scopes:
            role_mode = "main"
            bound_slot = 0
        elif "support" in scopes:
            sup_slots = [off.slot for off in offers if off.slot in (1, 2)]
            if sup_slots and len(set(sup_slots)) == 1:
                role_mode = "bound"
                bound_slot = sup_slots[0]
            else:
                role_mode = "support"
                bound_slot = None
        else:
            role_mode = "any"
            bound_slot = None

        if "rare" in scopes:
            rarity_mode = "rare"
        elif "common" in scopes:
            rarity_mode = "common"
        else:
            rarity_mode = "regular"

        # Unit-consistent coin opportunity cost: while shop drinks remain ahead, 1 general drink costs ~152..186c;
        # smoothly scale coin scarcity when total core-level demand squeezes remaining tower level capacity.
        L = self.ledger
        cap_scarcity = 1.0 + 0.32 / (1.0 + math.exp(0.35 * (L.surplus_opt_room - 1.0)))
        if L.shop_visits < 4 or not L.in_shop or L.shop_refresh_remaining > 0:
            ev_gen_bell = self.expected_draw_with_rerolls_value(
                role_mode="any",
                rarity_mode="regular",
                avail_coins_after_buy=max(0, coins_now - refresh_cost),
                max_rerolls=1,
            )
            tot_w = float(coins_now) + L.future_coins
            marginal_drink_price = min(170.0, max(136.0, 122.0 + 0.0085 * tot_w))
            eff_lam = max(L.lambda_coin, ev_gen_bell / marginal_drink_price) * cap_scarcity
        else:
            eff_lam = L.lambda_coin * cap_scarcity
        reroll_coin_cost = float(refresh_cost) * eff_lam * (1.0 + 0.055 * max(0, int(refresh_count)))

        ev_live_1 = self.expected_screen_value(
            role_mode=role_mode,
            bound_slot=bound_slot,
            rarity_mode=rarity_mode,
            use_live_pity=True,
        )
        ev_stat_1 = self.expected_screen_value(
            role_mode=role_mode,
            bound_slot=bound_slot,
            rarity_mode=rarity_mode,
            use_live_pity=False,
        )
        bellman_cont = self.expected_draw_with_rerolls_value(
            role_mode=role_mode,
            bound_slot=bound_slot,
            rarity_mode=rarity_mode,
            avail_coins_after_buy=max(0, coins_now - refresh_cost),
            max_rerolls=min(1, max(0, int(rem_refreshes_after))),
            reroll_unit_cost=reroll_coin_cost,
        )

        # Subtract displaced future one-time open-span bonus when pulling a surviving unopened core's 0->2/3 open forward
        if role_mode == "main":
            cand_roles = [(1.0, L.roles[0])] if L.roles else []
        elif role_mode == "bound" and bound_slot is not None and 0 <= bound_slot < len(L.roles):
            cand_roles = [(1.0, L.roles[bound_slot])]
        elif role_mode == "support" and len(L.roles) >= 3:
            cand_roles = [(0.5, L.roles[1]), (0.5, L.roles[2])]
        else:
            rws = [
                (L._role_base_weights[r.slot], r)
                for r in L.roles
                if L._role_has_unmaxed_normal[r.slot]
            ]
            rw_tot = float(max(1, sum(w for w, _ in rws)))
            cand_roles = [(w / rw_tot, r) for w, r in rws]

        displaced_open_gift = 0.0
        for rw_share, r in cand_roles:
            unop_r = L.role_unopened_lv6[r.slot]
            if unop_r <= 0:
                continue
            c_r = L.role_reg_counts[r.slot]
            u_r = L.role_upgradable_counts[r.slot]
            p_new_r = (1.0 - r4_old_prob(c_r, r.slot)) if c_r < r.tau else (max(0.0, 3 - u_r) / 3.0)
            q_slot = min(0.95, p_new_r * (unop_r / float(max(1, 12 - c_r))) * 0.671)
            p_hit_ge2 = 1.0 - ((1.0 - q_slot) ** 3)
            step_v = 1.34 * r.role_factor
            stat_future_gift = 0.671 * step_v + (0.447 * max(0.0, step_v - L._plus3_opp_cost) if L.plus3_rem > 0 else 0.0)
            displaced_open_gift += 0.78 * rw_share * p_hit_ge2 * (1.0 - L.role_unopened_die_prob[r.slot]) * stat_future_gift

        reroll_ev = bellman_cont + 0.56 * (ev_live_1 - ev_stat_1) - displaced_open_gift

        if best_offer.is_forbidden or (reroll_ev - reroll_coin_cost > best_score + 0.08):
            return (
                None,
                best_score,
                f"动态刷新(屏上最优={best_offer.name}:{best_score:.2f} < 刷新期望={reroll_ev:.2f}-币耗={reroll_coin_cost:.2f})",
            )

        return best_offer, best_score, f"动态选牌(净值={best_score:.2f} >= 刷新净值={reroll_ev - reroll_coin_cost:.2f})"


class EconomyEngine:
    """Unified %DPS/coin shop allocator, exact hypergeometric enhance evaluator & 28-event solver."""

    def __init__(self, ledger: CeilingLedger, pot_engine: PotentialEngine | None = None) -> None:
        self.ledger = ledger
        self.pot_engine = pot_engine if pot_engine is not None else getattr(ledger, "pot_engine", PotentialEngine(ledger))
        self._f20_base_dp_cache: tuple[int, float, float] | None = None
        self._refresh_eval_cache: tuple[float, float, float] | None = None

    # ------------------------------------------------------------------
    # 1. Exact 15-Note DP Edit & Marginal Note Pack Valuation
    # ------------------------------------------------------------------

    @staticmethod
    def harmony_utility(
        levels: tuple[int, ...] | list[int],
        harmony_weights: list[int] | tuple[int, ...],
    ) -> float:
        """Continuous %DPS combat utility of a harmony level vector."""
        u = 0.0
        for i, lv in enumerate(levels):
            lv_i = int(lv)
            if lv_i <= 0:
                continue
            hw = int(harmony_weights[i]) if i < len(harmony_weights) else 1
            if hw < 0 and hw != -2:
                continue  # Explicitly ignored 0-value harmony
            unlock_g = HARMONY_F20_UNLOCK_GAIN.get(hw, 0.44)
            step_g = HARMONY_F20_STEP_GAIN.get(hw, 0.24)
            u += unlock_g + max(0, lv_i - 1) * step_g
        return u

    @classmethod
    def plan_ceiling_note_edit(
        cls,
        note_counts: dict[str, int],
        harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]],
        harmony_weights: list[int] | tuple[int, ...] | None = None,
        base_score_no_h: int | None = None,
        *,
        _compiled_spec: tuple[Any, ...] | None = None,
    ) -> tuple[HarmonyPlan, float, tuple[int, ...]]:
        """Exact 15-note ``万籁之音`` DP solver maximizing continuous (Harmony %DPS + BuildRank White-Stat %DPS)."""
        counts = {k: min(NOTE_COUNT_LIMIT, max(0, int(v))) for k, v in note_counts.items()}
        if not harmonies_spec:
            return HarmonyPlan(0, 0, {}), 0.0, ()

        hw_list = list(harmony_weights) if (harmony_weights and len(harmony_weights) == len(harmonies_spec)) else [1] * len(harmonies_spec)
        spec_key, ids, zero, compiled_req_steps, compiled_eval = (
            _compiled_spec if _compiled_spec is not None else _get_compiled_dp_spec(harmonies_spec)
        )

        stock = tuple(counts.get(k, 0) for k in ids)
        stock_sum = sum(stock)
        total = sum(counts.values())
        non_core_supply = max(0, total - stock_sum)
        non_core_eff = NOTE_EDIT_LIMIT if non_core_supply > NOTE_EDIT_LIMIT else non_core_supply
        base_sc = float(base_score_no_h) if base_score_no_h is not None else float(total * 15 + 72 * 60 + 6 * 180)
        hw_tuple = tuple(int(w) for w in hw_list)

        lru_key = (
            spec_key,
            hw_tuple,
            stock,
            non_core_eff,
        )
        pareto_rows = _NOTE_EDIT_LRU_CACHE.get(lru_key)
        if pareto_rows is not None:
            _NOTE_EDIT_LRU_CACHE.move_to_end(lru_key)
        else:
            max_core_drain = NOTE_EDIT_LIMIT - non_core_eff
            total_eff = stock_sum + non_core_eff
            # Tight lossless lower bound: no core note can ever drop by more than max_core_drain!
            lower = tuple(max(0, s - max_core_drain) for s in stock)
            targets: set[tuple[int, ...]] = {lower}

            for h_steps in compiled_req_steps:
                nxt = set(targets)
                for required in h_steps:
                    exceed = False
                    for n, cur in zip(required, stock):
                        if n > cur + NOTE_EDIT_LIMIT:
                            exceed = True
                            break
                    if exceed:
                        break
                    for prev in targets:
                        target = tuple(map(max, prev, required))
                        if target in nxt or sum(target) > total_eff:
                            continue
                        moved_chk = 0
                        for n, cur in zip(target, stock):
                            if n > cur:
                                moved_chk += n - cur
                                if moved_chk > NOTE_EDIT_LIMIT:
                                    break
                        else:
                            nxt.add(target)
                targets = nxt

            best_by_lv: dict[int, tuple[float, int, tuple[int, ...], tuple[int, ...]]] = {}
            for target in targets:
                lvs_list: list[int] = []
                tot_lv = 0
                for c_rows in compiled_eval:
                    lv_hit = 0
                    for lv_i, req_pairs in c_rows:
                        for pos, thr in req_pairs:
                            if target[pos] < thr:
                                break
                        else:
                            lv_hit = lv_i
                            continue
                        break
                    lvs_list.append(lv_hit)
                    tot_lv += lv_hit
                lvs = tuple(lvs_list)
                moved_n = 0
                for n, cur in zip(target, stock):
                    if n > cur:
                        moved_n += n - cur
                h_net = round(cls.harmony_utility(lvs, hw_list) - moved_n * 0.001, 8)
                cand_row = (h_net, -moved_n, lvs, target)
                prev_row = best_by_lv.get(tot_lv)
                if prev_row is None or cand_row > prev_row:
                    best_by_lv[tot_lv] = cand_row

            pareto_rows = tuple(
                (tot_lv, row[0], -row[1], row[3], row[2])
                for tot_lv, row in sorted(best_by_lv.items())
            )
            _NOTE_EDIT_LRU_CACHE[lru_key] = pareto_rows
            if len(_NOTE_EDIT_LRU_CACHE) > 2048:
                _NOTE_EDIT_LRU_CACHE.popitem(last=False)

        best_target = pareto_rows[0][3]
        best_lvs = pareto_rows[0][4]
        best_val = -1e9
        best_tie: tuple[float, int, int] = (-1e9, 0, 0)
        for tot_lv, h_net, moved_n, target, lvs in pareto_rows:
            total_util = h_net + build_rank_white_dps_gain(base_sc, base_sc + tot_lv * 120.0)
            tie = (round(total_util, 5), tot_lv, -moved_n)
            if tie > best_tie:
                best_tie = tie
                best_val = total_util
                best_target = target
                best_lvs = lvs

        floors = dict(zip(ids, best_target))
        changes = {k: n - counts.get(k, 0) for k, n in floors.items() if n > counts.get(k, 0)}
        moved = remaining = sum(changes.values())
        for k in sorted(counts, key=lambda k: (k in floors, k != "melody_of_stamina", -counts[k], k)):
            if not remaining:
                break
            take = min(remaining, counts[k] - floors.get(k, 0))
            if take > 0:
                changes[k] = -take
                remaining -= take
        return HarmonyPlan(sum(best_lvs), moved, changes), best_val, best_lvs

    def note_pack_value(self, melody_id: str, qty: int, *, _use_cache: bool = True) -> float:
        """Continuous %DPS marginal gain of adding ``qty`` notes of ``melody_id``."""
        L = self.ledger
        ck = (melody_id, int(qty))
        if _use_cache:
            cached_np = L._note_pack_cache.get(ck)
            if cached_np is not None:
                return cached_np
        cur = L.note_counts.get(melody_id, 0)
        eff_q = max(0, min(NOTE_COUNT_LIMIT, cur + int(qty)) - cur)
        if eff_q <= 0:
            if _use_cache:
                L._note_pack_cache[ck] = 0.0
            return 0.0

        # BuildScore white-stat gain from +15 score per note
        score_gain = build_rank_white_dps_gain(L.projected_build_score, L.projected_build_score + eff_q * 15.0)
        is_core_note = melody_id in L.core_note_freq
        passive_stat = eff_q * (0.014 if is_core_note else 0.001)

        if not L.harmonies_spec:
            # Discless 27B fallback before bag discovery: value master & output notes gently
            fallback_mult = 0.45 if melody_id == L.master_note else (0.20 if melody_id in NON_ELEMENT_MELODIES[:5] else 0.02)
            return score_gain + eff_q * fallback_mult * 0.12

        # At F20 (visit == 4): evaluate exact 15-note DP delta + smooth lookahead to next high-tier threshold!
        if L.shop_visits >= 4:
            if self._f20_base_dp_cache is None:
                cur_reg = sum(L.owned_levels.values())
                b0 = (
                    sum(min(NOTE_COUNT_LIMIT, v) for v in L.note_counts.values()) * 15
                    + cur_reg * 60
                    + max(6, L.pink_core_count) * 180
                )
                plan0, _, lvs0 = self.plan_ceiling_note_edit(L.note_counts, L.harmonies_spec, L.harmony_weights, b0)
                h_net_0 = self.harmony_utility(lvs0, L.harmony_weights) - plan0.moved * 0.001
                score_0 = float(b0 + sum(lvs0) * 120)
                self._f20_base_dp_cache = (b0, h_net_0, score_0)
            base_no_h, h_net_0, score_0 = self._f20_base_dp_cache
            after_counts = dict(L.note_counts)
            after_counts[melody_id] = cur + eff_q
            base_no_h_after = base_no_h + eff_q * 15
            plan1, _, lvs1 = self.plan_ceiling_note_edit(after_counts, L.harmonies_spec, L.harmony_weights, base_no_h_after)
            h_net_1 = self.harmony_utility(lvs1, L.harmony_weights) - plan1.moved * 0.001
            score_1 = float(base_no_h_after + sum(lvs1) * 120)
            exact_dp_delta = max(0.0, (h_net_1 - h_net_0) + build_rank_white_dps_gain(score_0, score_1))

            # If we still have shop refreshes or additional packs on F20, credit partial progress toward next reachable threshold
            partial_bridge = self._smooth_threshold_progress_gain(
                {k: float(v) for k, v in L.note_counts.items()},
                melody_id,
                float(eff_q),
                horizon=10.0 + 12.0 * L.shop_refresh_remaining,
                edit_slack=min(15.0, float(L.junk_notes_now)) * 0.75,
            )
            # Blend exact DP jump with partial bridge (so multi-note thresholds don't deadlock when each needs 1 pack!)
            res_f20 = max(exact_dp_delta, exact_dp_delta * 0.65 + partial_bridge * 0.72) + passive_stat
            if _use_cache:
                L._note_pack_cache[ck] = res_f20
            return res_f20

        # Regular shops & events (F1..F19): smooth projected threshold progress across all harmonies
        edit_slack = min(15.0, float(L.junk_notes_now) + L.rem_free_notes * 0.16) * 0.60
        harm_gain = self._smooth_threshold_progress_gain(
            L.projected_notes,
            melody_id,
            float(eff_q),
            horizon=STAGE_NOTE_HORIZON[L.shop_visits],
            edit_slack=edit_slack,
        )
        # Off-tower elemental note bonus: if a main disc uses an off-tower element, 0 free drops occur, so shop/event is sole source
        if is_core_note and melody_id in ELEMENT_MELODIES and melody_id != L.master_note:
            harm_gain *= 1.25

        # Donor edit value if non-core note and current junk notes < 15
        donor_edit_val = 0.0
        if not is_core_note and L.junk_notes_now < 15 and any(hw >= 2 for hw in L.harmony_weights):
            donor_room = max(0.0, 15.0 - float(L.junk_notes_now) - L.rem_free_notes * 0.18)
            donor_edit_val = min(float(eff_q), donor_room) * 0.035

        res_reg = harm_gain + score_gain * 0.88 + passive_stat + donor_edit_val
        if _use_cache:
            L._note_pack_cache[ck] = res_reg
        return res_reg

    def _smooth_threshold_progress_gain(
        self,
        proj_stock: dict[str, float],
        melody_id: str,
        qty: float,
        *,
        horizon: float,
        edit_slack: float,
    ) -> float:
        L = self.ledger
        rows = L._melody_h_rows.get(melody_id)
        if not rows:
            return 0.0
        cur_p = proj_stock.get(melody_id, 0.0)
        new_p = 99.0 if (cur_p + qty) > 99.0 else (cur_p + qty)
        if new_p <= cur_p:
            return 0.0

        inv_hor = 1.0 / (horizon if horizon > 8.0 else 8.0)
        lv_score_g = L._harm_lv_score_bonus
        gain = 0.0
        for lv_gain, prev_thr, thr_m, step_w, need_f in rows:
            lo = cur_p if cur_p > prev_thr else prev_thr
            hi = new_p if new_p < thr_m else thr_m
            if hi <= lo:
                continue
            closed = hi - lo
            tot_def = 0.0
            for mk, req in need_f:
                d = req - proj_stock.get(mk, 0.0)
                if d > 0.0:
                    tot_def += d
            denom = step_w if step_w > tot_def else tot_def
            net_def = tot_def - edit_slack - closed
            if net_def > 0.0:
                ratio = net_def * inv_hor
                reach_w = 1.0 / (1.0 + ratio * ratio)
            else:
                reach_w = 1.0
            gain += (lv_gain + lv_score_g) * (closed / denom) * reach_w
        return gain

    def random_notes_gain_value(self, count: int) -> float:
        """Expected %DPS gain of receiving ``count`` random event notes (4/5 Polya urn)."""
        L = self.ledger
        if count <= 0 or not L.active_melody_pool:
            return 0.0
        # Fast smooth evaluation even if queried at visit == 4 during shop refresh estimation
        edit_slack = min(15.0, float(L.junk_notes_now) + L.rem_free_notes * 0.16) * 0.65
        hor = STAGE_NOTE_HORIZON[L.shop_visits]
        score_g = build_rank_white_dps_gain(L.projected_build_score, L.projected_build_score + count * 15.0) * 0.65

        def _fast_m_val(m: str) -> float:
            if not L.harmonies_spec:
                return count * (0.05 if m == L.master_note else 0.02) + score_g
            hg = self._smooth_threshold_progress_gain(L.projected_notes, m, float(count), horizon=hor, edit_slack=edit_slack)
            ps = count * (0.014 if m in L.core_note_freq else 0.001)
            return hg + score_g + ps

        if L.preferred_notes:
            p_pref = 0.80 / len(L.preferred_notes)
            comp = [m for m in L.active_melody_pool if m not in L.preferred_notes]
            p_comp = (0.20 / len(comp)) if comp else 0.0
            ev = sum(p_pref * _fast_m_val(m) for m in L.preferred_notes)
            ev += sum(p_comp * _fast_m_val(m) for m in comp)
            return ev
        p_u = 1.0 / len(L.active_melody_pool)
        return sum(p_u * _fast_m_val(m) for m in L.active_melody_pool)

    def random_notes_loss_value(self, count: int) -> float:
        """Expected %DPS loss of losing ``count`` random notes proportionally from current bag."""
        L = self.ledger
        if count <= 0:
            return 0.0
        tot_now = sum(L.note_counts.values())
        if tot_now <= 0:
            return self.random_notes_gain_value(count) * 0.95
        eff_cnt = min(count, tot_now)
        loss = 0.0
        for mid, cnt in L.note_counts.items():
            if cnt <= 0:
                continue
            share = float(cnt) / float(tot_now)
            # Marginal loss of losing `eff_cnt` of `mid`, weighted by bag share
            # Evaluate via negative perturbation on projected_notes!
            saved_c = L.note_counts[mid]
            saved_p = L.projected_notes.get(mid, 0.0)
            drop = min(saved_c, eff_cnt)
            L.note_counts[mid] = saved_c - drop
            L.projected_notes[mid] = max(0.0, saved_p - drop)
            try:
                re_gain = self.note_pack_value(mid, drop, _use_cache=False)
            finally:
                L.note_counts[mid] = saved_c
                L.projected_notes[mid] = saved_p
            loss += share * re_gain
        return loss

    # ------------------------------------------------------------------
    # 2. Exact Hypergeometric Enhance Valuation
    # ------------------------------------------------------------------

    def expected_enhance_value(self, *, plus2_prob_override: float | None = None) -> float:
        """Exact O(U log U) hypergeometric expected %DPS gain of 1 Enhance Machine roll right now."""
        L = self.ledger
        cached_enh = L._enh_ev_cache.get(plus2_prob_override)
        if cached_enh is not None:
            return cached_enh
        p2 = (
            r4_enhance_plus2_prob(L.enhance_plus2_used, L.enhance_streak_f)
            if plus2_prob_override is None
            else plus2_prob_override
        )
        v1_list: list[float] = []
        v2_list: list[float] = []
        ctv = L.card_transition_value
        for r in L.roles:
            owned_r = L.owned_by_role[r.slot]
            forb_r = r.forbidden_cards
            kinds_r = r.card_kinds
            for nm, lv in owned_r.items():
                if not (1 <= lv < 6):
                    continue
                if nm in forb_r:
                    v1_list.append(-25.0)
                    v2_list.append(-25.0)
                    continue
                kind = kinds_r.get(nm, "junk")
                g1 = ctv(r, nm, kind, lv, 6 if lv >= 5 else lv + 1, is_enhance=True)
                g2 = ctv(r, nm, kind, lv, 6 if lv >= 4 else lv + 2, is_enhance=True)
                v1_list.append(g1)
                v2_list.append(g2)

        if not v1_list:
            L._enh_ev_cache[plus2_prob_override] = 0.0
            return 0.0

        def _exact_3subset_max(vals: list[float]) -> float:
            u = len(vals)
            sv = sorted(vals, reverse=True)
            if u <= 3:
                return sv[0]
            denom = u * (u - 1) * (u - 2) / 6.0
            acc = 0.0
            for idx in range(u - 2):
                rem = u - 1 - idx
                ways = rem * (rem - 1) / 2.0
                acc += (ways / denom) * sv[idx]
            return acc

        ev1 = _exact_3subset_max(v1_list)
        if p2 <= 0.0:
            res_e = max(0.0, ev1)
            L._enh_ev_cache[plus2_prob_override] = res_e
            return res_e
        ev2 = _exact_3subset_max(v2_list)
        # Conserve the 5 global +2 enhance charges: upcoming cheap (<=180c) enhances across remaining shops
        # naturally proc ~0.43 +2 charges per roll, so early expensive enhances partially displace future cheap procs.
        rem_plus2 = max(0, 5 - L.enhance_plus2_used)
        future_shops = max(0, 4 - L.shop_visits)
        exp_future_cheap_procs = float(future_shops) * 3.0 * 0.43
        p2_displaced = (
            min(0.90, exp_future_cheap_procs / max(1.0, float(rem_plus2) * 1.25))
            if rem_plus2 > 0
            else 1.0
        )
        net_p2_bonus = max(0.0, ev2 - ev1) * (1.0 - p2_displaced)
        res_e = max(0.0, ev1 + p2 * net_p2_bonus)
        L._enh_ev_cache[plus2_prob_override] = res_e
        return res_e

    # ------------------------------------------------------------------
    # 3. Unified Shop Shelf / Enhance / Refresh Decisions
    # ------------------------------------------------------------------

    def shop_reservation_lambda(self, *, current_enh_cost: int, can_refresh_later: bool) -> float:
        """Minimum %DPS/coin hurdle rate for spending coins on the current shop shelf."""
        L = self.ledger
        if L.shop_visits >= 4 and not can_refresh_later:
            # F20 final page! The ONLY remaining alternative coin sink is F20's own Enhance Machine!
            # Any coin beyond worthwhile F20 enhances has 0 future value (zero dead coins!).
            return 0.0
        # Regular shops (F5/F12/F19) or F20 with pending refresh: preserve hurdle for upcoming discounted pages
        visit_decay = {0: 1.00, 1: 0.96, 2: 0.92, 3: 0.88, 4: 0.90}[L.shop_visits]
        return L.lambda_coin * visit_decay

    def achievable_enhance_utility(self, current_enh_cost: int, budget_coins: int, min_eff: float = 0.0) -> tuple[int, float]:
        """Exact (coins_spent, total_ev) of enhance steps achievable within ``budget_coins`` beating ``min_eff``."""
        ev_single = self.expected_enhance_value()
        if ev_single <= 0.015 or current_enh_cost < 0 or budget_coins < current_enh_cost:
            return 0, 0.0

        costs: list[int] = []
        if current_enh_cost == 0:
            costs.append(0)
            start_idx = 0
        else:
            start_idx = next((i for i, c in enumerate(ENHANCE_PAID_LADDER) if c >= current_enh_cost), len(ENHANCE_PAID_LADDER))
        costs.extend(ENHANCE_PAID_LADDER[start_idx:])

        unmaxed_total = self.ledger.unmaxed_core_count + self.ledger.unmaxed_other_count
        if unmaxed_total <= 0:
            return 0, 0.0

        rem_c = budget_coins
        spent = 0
        tot_ev = 0.0
        for step_i, c in enumerate(costs):
            if step_i >= unmaxed_total or rem_c < c:
                break
            step_ev = ev_single * (0.94 ** step_i)
            if c == 0 or (step_ev / float(c)) >= min_eff:
                spent += c
                tot_ev += step_ev
                rem_c -= c
            else:
                break
        return spent, tot_ev

    def planned_enhance_reserve(self, current_enh_cost: int, coins_now: int, hurdle_lambda: float) -> tuple[int, float]:
        """Compute total coin cost & EV of enhance steps in THIS shop whose EV/cost beats ``hurdle_lambda``."""
        return self.achievable_enhance_utility(current_enh_cost, coins_now, max(0.0005, hurdle_lambda))

    def should_enhance_before_buying(self, current_enh_cost: int, coins_now: int) -> bool:
        """Decide whether to run 1 enhance step BEFORE buying shelf items on the current page."""
        L = self.ledger
        if current_enh_cost < 0 or coins_now < current_enh_cost:
            return False
        unmaxed_tot = L.unmaxed_core_count + L.unmaxed_other_count
        if unmaxed_tot <= 0:
            return False

        # Check cheap structural trigger conditions FIRST before solving shadow price or enhance EV:
        # (a) Any at-cap role still needs new cores and sits at upgradable == 3..4 (finishing unlocks padding!), OR
        # (b) F12/F19 unmaxed pool >= 4 has >= 30% ready-to-finish cores so finishing shrinks pool before drinks!
        min_lv_pad = 4 if L.enhance_plus2_used < 5 else 5
        trigger_padding = False
        for r in L.roles:
            if (
                L.role_reg_counts[r.slot] >= r.tau
                and (L.role_unopened_lv6[r.slot] + L.role_unopened_must1[r.slot]) > 0
                and L.role_upgradable_counts[r.slot] in (3, 4)
                and any(min_lv_pad <= lv < 6 for lv in L.owned_by_role[r.slot].values())
            ):
                if L.shop_visits == 1 and L.unmaxed_core_count < 3 and L.role_upgradable_counts[r.slot] != 3:
                    continue
                trigger_padding = True
                break

        trigger_pool_shrink = False
        if not trigger_padding and L.shop_visits in (2, 3) and unmaxed_tot >= 4:
            ready = sum(
                1
                for r in L.roles
                for lv in L.owned_by_role[r.slot].values()
                if lv == min_lv_pad
            )
            trigger_pool_shrink = (ready / float(unmaxed_tot)) >= 0.30

        if not trigger_padding and not trigger_pool_shrink:
            return False

        if L.shop_visits == 1 and L.unmaxed_core_count < 3 and not trigger_padding:
            return False

        if current_enh_cost > 0:
            ev_enh = self.expected_enhance_value()
            hurdle = self.shop_reservation_lambda(
                current_enh_cost=current_enh_cost,
                can_refresh_later=(L.shop_refresh_remaining > 0),
            )
            if (ev_enh / float(current_enh_cost)) < max(0.003, hurdle):
                return False
        return True

    def score_shop_item(self, item: Any, coins_now: int) -> float:
        """Return raw %DPS gain of buying ``item`` (before dividing by ``item.price``)."""
        price = int(getattr(item, "price", 0) or 0)
        if getattr(item, "bought", False) or price <= 0 or coins_now < price:
            return -1.0
        iname = str(getattr(item, "internal_name", "") or "")
        if iname == "potential_drink":
            is_spec = bool(getattr(item, "trekker_specified", False))
            rmode = "main" if is_spec else "any"
            return self.pot_engine.expected_draw_with_rerolls_value(
                role_mode=rmode,
                rarity_mode="regular",
                avail_coins_after_buy=coins_now - price,
            )
        qty = int(getattr(item, "quantity", 0) or 0)
        if qty <= 0:
            return -1.0
        return self.note_pack_value(iname, qty)

    def select_best_shop_item(
        self,
        items: list[Any],
        *,
        coins_now: int,
        current_enh_cost: int,
        can_refresh_later: bool,
        refresh_cost: int = 100,
        f19_refreshes_done: int = 0,
    ) -> Any | None:
        """Select the single highest-%DPS/coin item on the shelf beating reservation & exact displaced enhance EV."""
        L = self.ledger
        # Determine whether a future refresh in THIS shop is actually going to happen!
        will_refresh = can_refresh_later and self.should_refresh_shop(
            coins_now=coins_now,
            refresh_cost=refresh_cost,
            refresh_remaining=L.shop_refresh_remaining,
            current_enh_cost=current_enh_cost,
            f19_refreshes_done=f19_refreshes_done,
        )
        is_final_page_of_run = (L.shop_visits >= 4 and not will_refresh)

        if is_final_page_of_run:
            return self._solve_final_page_knapsack(items, coins_now=coins_now, current_enh_cost=current_enh_cost)

        base_hurdle = self.shop_reservation_lambda(
            current_enh_cost=current_enh_cost,
            can_refresh_later=will_refresh,
        )

        _, enh_ev_before = self.achievable_enhance_utility(
            current_enh_cost,
            coins_now,
            max(base_hurdle, 0.0040),
        )

        best_item = None
        best_net_surplus = 0.0
        best_eff = -1.0
        ref_page_eff = 0.0
        if will_refresh:
            v_ref_d = self.pot_engine.expected_draw_with_rerolls_value(
                role_mode="any",
                avail_coins_after_buy=max(0, coins_now - refresh_cost),
            )
            ref_page_eff = v_ref_d / 172.0

        for it in items:
            price = int(getattr(it, "price", 0) or 0)
            if getattr(it, "bought", False) or price <= 0 or coins_now < price:
                continue
            gain = self.score_shop_item(it, coins_now)
            if gain <= 0.015:
                continue

            # Exact displaced enhance utility when spending `price` now
            _, enh_ev_after = self.achievable_enhance_utility(
                current_enh_cost,
                coins_now - price,
                max(base_hurdle, 0.0040),
            )
            displaced_enh_ev = max(0.0, enh_ev_before - enh_ev_after)

            # Regular page or pre-refresh F20 page: never let a lower-efficiency item kill a higher-efficiency shop refresh!
            eff = gain / float(price)
            if will_refresh and eff < ref_page_eff:
                if not self.should_refresh_shop(
                    coins_now=coins_now - price,
                    refresh_cost=refresh_cost,
                    refresh_remaining=L.shop_refresh_remaining,
                    current_enh_cost=current_enh_cost,
                    f19_refreshes_done=f19_refreshes_done,
                ):
                    continue
            coin_opp_cost = max(float(price) * base_hurdle, displaced_enh_ev * 0.92 + max(0.0, float(price) * base_hurdle * 0.25))
            net_surplus = gain - coin_opp_cost
            if net_surplus > 0.0 and (eff > best_eff + 1e-6 or (abs(eff - best_eff) <= 1e-6 and net_surplus > best_net_surplus)):
                best_eff = eff
                best_net_surplus = net_surplus
                best_item = it

        return best_item

    def _solve_final_page_knapsack(self, items: list[Any], *, coins_now: int, current_enh_cost: int) -> Any | None:
        """Exact 0-1 joint-subset 15-note DP + F20 Enhance Machine knapsack solver for F20's final shelf page."""
        L = self.ledger
        cands: list[tuple[Any, int, bool, str, int, float]] = []
        for it in items:
            price = int(getattr(it, "price", 0) or 0)
            if getattr(it, "bought", False) or price <= 0 or price > coins_now:
                continue
            iname = str(getattr(it, "internal_name", "") or "")
            if iname == "potential_drink":
                g = self.score_shop_item(it, coins_now)
                if g > 0.002:
                    cands.append((it, price, True, iname, 0, g))
            else:
                qty = int(getattr(it, "quantity", 0) or 0)
                if qty > 0:
                    cands.append((it, price, False, iname, qty, 0.0))
        if not cands:
            return None
        if len(cands) > 10:
            cands.sort(
                key=lambda row: (
                    1 if row[2] else 0,
                    (row[5] / float(row[1])) if row[2] else (float(row[4]) / float(row[1])),
                ),
                reverse=True,
            )
            cands = cands[:10]

        cur_reg = sum(L.owned_levels.values())
        base_no_h_0 = (
            sum(min(NOTE_COUNT_LIMIT, v) for v in L.note_counts.values()) * 15
            + cur_reg * 60
            + max(6, L.pink_core_count) * 180
        )
        compiled_spec = _get_compiled_dp_spec(L.harmonies_spec) if L.harmonies_spec else None
        if L.harmonies_spec:
            plan0, _, lvs0 = self.plan_ceiling_note_edit(
                L.note_counts,
                L.harmonies_spec,
                L.harmony_weights,
                base_no_h_0,
                _compiled_spec=compiled_spec,
            )
            h_net_0 = self.harmony_utility(lvs0, L.harmony_weights) - plan0.moved * 0.001
            score_0 = float(base_no_h_0 + sum(lvs0) * 120)
        else:
            h_net_0 = 0.0
            score_0 = float(base_no_h_0)

        note_subset_cache: dict[tuple[tuple[str, int], ...], float] = {(): 0.0}

        def _joint_note_gain(deltas: dict[str, int]) -> float:
            if not deltas:
                return 0.0
            key = tuple(sorted(deltas.items()))
            cached = note_subset_cache.get(key)
            if cached is not None:
                return cached
            after_counts = dict(L.note_counts)
            eff_added_pts = 0
            passive_bonus = 0.0
            fallback_bonus = 0.0
            for mid, add_q in key:
                cur_v = min(NOTE_COUNT_LIMIT, max(0, int(after_counts.get(mid, 0))))
                new_v = min(NOTE_COUNT_LIMIT, cur_v + add_q)
                eff_q = max(0, new_v - cur_v)
                after_counts[mid] = new_v
                if eff_q <= 0:
                    continue
                eff_added_pts += eff_q * 15
                passive_bonus += eff_q * (0.014 if mid in L.core_note_freq else 0.001)
                if not L.harmonies_spec:
                    fb_mult = 0.45 if mid == L.master_note else (0.20 if mid in NON_ELEMENT_MELODIES[:5] else 0.02)
                    fallback_bonus += eff_q * fb_mult * 0.12
            if eff_added_pts <= 0:
                note_subset_cache[key] = 0.0
                return 0.0
            if L.harmonies_spec:
                base_no_h_1 = base_no_h_0 + eff_added_pts
                plan1, _, lvs1 = self.plan_ceiling_note_edit(
                    after_counts,
                    L.harmonies_spec,
                    L.harmony_weights,
                    base_no_h_1,
                    _compiled_spec=compiled_spec,
                )
                h_net_1 = self.harmony_utility(lvs1, L.harmony_weights) - plan1.moved * 0.001
                score_1 = float(base_no_h_1 + sum(lvs1) * 120)
                dp_gain = max(0.0, (h_net_1 - h_net_0) + build_rank_white_dps_gain(score_0, score_1))
                res = dp_gain + passive_bonus
            else:
                res = build_rank_white_dps_gain(score_0, score_0 + float(eff_added_pts)) + fallback_bonus
            note_subset_cache[key] = res
            return res

        enh_cache: dict[int, float] = {}

        def _enh_u(rem_c: int) -> float:
            cached = enh_cache.get(rem_c)
            if cached is not None:
                return cached
            _, u = self.achievable_enhance_utility(current_enh_cost, rem_c, 0.0)
            enh_cache[rem_c] = u
            return u

        base_total = _enh_u(coins_now)
        best_total = base_total + 1e-4
        best_mask = 0
        best_spent = 0
        m = len(cands)

        for mask in range(1, 1 << m):
            cost = 0
            drink_gain = 0.0
            note_deltas: dict[str, int] = {}
            for i in range(m):
                if (mask >> i) & 1:
                    cost += cands[i][1]
                    if cost > coins_now:
                        break
                    if cands[i][2]:
                        drink_gain += cands[i][5]
                    else:
                        mid = cands[i][3]
                        note_deltas[mid] = note_deltas.get(mid, 0) + cands[i][4]
            else:
                tot = drink_gain + _joint_note_gain(note_deltas) + _enh_u(coins_now - cost)
                if tot > best_total + 1e-6 or (abs(tot - best_total) <= 1e-6 and cost > best_spent):
                    best_total = tot
                    best_mask = mask
                    best_spent = cost

        if best_mask == 0:
            return None
        chosen_group = [cands[i] for i in range(m) if (best_mask >> i) & 1]
        # Execute drinks & larger-ticket items in the winning bundle first so potential state updates before final notes
        chosen_group.sort(
            key=lambda row: (
                0 if row[2] else 1,
                -row[1],
                int(getattr(row[0], "grid_num", 0)),
            )
        )
        return chosen_group[0][0]

    def should_buy_enhance_step(self, current_enh_cost: int, coins_now: int) -> bool:
        """Continuous EV/cost decision for each step in ``enhance_all()`` (0, 60, 120, 180, 260, 340, 540...)."""
        L = self.ledger
        if current_enh_cost < 0 or coins_now < current_enh_cost:
            return False
        if (L.unmaxed_core_count + L.unmaxed_other_count) <= 0:
            if not L.potentials_reliable and not L.owned_levels:
                return current_enh_cost <= 180 or L.shop_visits >= 4
            return False
        ev = self.expected_enhance_value()
        if ev <= 0.015:
            return False
        if current_enh_cost == 0:
            return True
        if L.shop_visits >= 4:
            # Final shop after all shelf pages are done: coins have 0 value after leaving! Spend on every positive enhance!
            return True
        hurdle = self.shop_reservation_lambda(current_enh_cost=current_enh_cost, can_refresh_later=False)
        return (ev / float(current_enh_cost)) >= hurdle * 0.92

    def should_refresh_shop(
        self,
        *,
        coins_now: int,
        refresh_cost: int,
        refresh_remaining: int,
        current_enh_cost: int,
        f19_refreshes_done: int = 0,
    ) -> bool:
        """Continuous decision for spending 1 of the 2 global 100c shop refreshes."""
        L = self.ledger
        if refresh_remaining <= 0 or refresh_cost < 0 or coins_now - refresh_cost < 90:
            return False
        if L.shop_visits <= 1:
            return False
        if L.shop_visits == 2 and not (refresh_remaining >= 2 and coins_now - refresh_cost >= 540):
            return False
        if L.shop_visits == 3:
            if refresh_remaining >= 2 and f19_refreshes_done == 0:
                if coins_now - refresh_cost < 230:
                    return False
            else:
                if f19_refreshes_done >= 1 and coins_now - refresh_cost < 950:
                    return False
                if refresh_remaining == 1 and coins_now - refresh_cost < 760:
                    return False

        # Expected value of a fresh 8-slot page: ~4.35 drinks (2x 5-off 100c, 2x 8-off 160c) + ~3.65 note packs
        if self._refresh_eval_cache is not None and (coins_now - refresh_cost) >= 120:
            v_drink, hurdle, page_surplus = self._refresh_eval_cache
        else:
            v_gen = self.pot_engine.expected_draw_with_rerolls_value(
                role_mode="any", avail_coins_after_buy=coins_now - refresh_cost
            )
            v_main = self.pot_engine.expected_draw_with_rerolls_value(
                role_mode="main", avail_coins_after_buy=coins_now - refresh_cost
            )
            spec_r = 0.36 if L.shop_visits == 1 else 0.14
            v_drink = (1.0 - spec_r) * v_gen + spec_r * max(v_gen * 0.5, v_main)
            hurdle = max(0.0025, L.lambda_coin * (0.68 if L.shop_visits >= 4 else 0.85))
            avg_note_5 = self.random_notes_gain_value(5)
            page_surplus = (
                1.10 * max(0.0, v_drink - 100.0 * hurdle)
                + 1.10 * max(0.0, v_drink - 160.0 * hurdle)
                + 0.90 * max(0.0, avg_note_5 - 45.0 * hurdle)
                + 0.90 * max(0.0, avg_note_5 - 72.0 * hurdle)
            )
            if (coins_now - refresh_cost) >= 120:
                self._refresh_eval_cache = (v_drink, hurdle, page_surplus)

        # Never let inferior mid-tower 120c/180c/260c enhances pre-emptively block a 100c shop refresh whose
        # 5-off drink beats the enhance step (upcoming shops reset the enhance ladder back to [60, 120, 180]).
        has_unopened_mand = (L.total_unopened_lv6 + L.total_unopened_must1) > 0
        if L.shop_visits >= 4 and has_unopened_mand:
            enh_res = 0
        elif L.shop_visits == 3 and has_unopened_mand:
            enh_reserve_hurdle = max(hurdle, v_drink / 96.0)
            enh_res, _ = self.planned_enhance_reserve(current_enh_cost, coins_now - refresh_cost, enh_reserve_hurdle)
        else:
            enh_reserve_hurdle = max(hurdle, v_drink / (102.0 if L.shop_visits >= 4 else 110.0))
            enh_res, _ = self.planned_enhance_reserve(current_enh_cost, coins_now - refresh_cost, enh_reserve_hurdle)
        spendable_on_new_page = coins_now - refresh_cost - enh_res
        if spendable_on_new_page < 90:
            return False

        # Clamp page surplus by actual spendable coins after refresh
        afford_scale = min(1.0, spendable_on_new_page / 400.0)
        net_page_gain = page_surplus * afford_scale - float(refresh_cost) * hurdle

        if L.shop_visits >= 4:
            # F20: zero future shops! Refresh whenever expected new-page surplus exceeds 100c hurdle!
            return net_page_gain > 0.02

        if L.shop_visits == 3:
            # F19: first global refresh preserves 1 refresh (2 pages) for F20; last remaining refresh is
            # protected for F20 unless the F19 wallet overflows past the higher spendable threshold.
            if refresh_remaining >= 2 and f19_refreshes_done == 0:
                return spendable_on_new_page >= 230 and net_page_gain > 0.05
            if f19_refreshes_done >= 1 and spendable_on_new_page < 950:
                return False
            return spendable_on_new_page >= 760 and net_page_gain > 0.16

        # F12: allow spending only the first global refresh when sufficiently funded
        if L.shop_visits == 2 and refresh_remaining >= 2:
            min_f12 = 540 if L.total_unopened_lv6 >= 2 else 740
            return spendable_on_new_page >= min_f12 and net_page_gain > 0.14
        return False

    # ------------------------------------------------------------------
    # 4. Universal 5-Language Event Consequence Parser & Upper-Tail Solver
    # ------------------------------------------------------------------

    # 5-region (CN / TW / EN / JP / KR) semantic event regexes
    _RE_SPEND_COIN = re.compile(
        r"(?:消耗|Spend)\s*[^0-9，,]{0,6}?(\d+)\s*(?:[^，,.\d]{0,4})?(?:辉光币|輝光幣|Coins?)?"
        r"|を\s*(\d+)\s*枚消費"
        r"|(\d+)(?:0(?=\s*소모)|(?![\d%]))\D{0,6}?소모",
        re.IGNORECASE,
    )
    _RE_SPEND_NOTES = re.compile(
        r"(?:消耗|Spend)\s*(\d+)\s*(?:个|個)?\s*(?:随机|隨機)?(?:音符|Musical\s*Notes?)"
        r"|Spend\s+(?:random\s+)?Musical\s+Notes?\s*[×xX]?\s*(\d+)"
        r"|音符を(?:ランダムで\s*)?(\d+)\s*個消費"
        r"|(?:랜[덤럼]\s*)?소리\s*(\d+)\s*개\s*소모",
        re.IGNORECASE,
    )
    _RE_SPEND_HP = re.compile(
        r"(?:消耗|Spend)\s*\d+[%％]\s*(?:最大|Max\s*)?(?:生命|HP)"
        r"|HPを\s*\d+[%％]\s*消費"
        r"|(?:HP|비)\s*(?:의\s*)?\d+[%％]를?\s*소모"
        r"|\d+[%％]\s*(?:HP|비)\s*소모",
        re.IGNORECASE,
    )
    _RE_GAIN_COIN_PROB = re.compile(
        r"(\d+)[%％]\s*(?:概率|機率|chance\s*to\s*|확률로\s*)?(?:获得|獲得|obtain\s*[^0-9]{0,6})\s*(\d{2,})\s*(?![个個]\s*(?:随机|隨機|主控|援护|援護|普通|稀有)?(?:潜能|潛能|音符|之音))(?:辉光币|輝光幣|Coins?|코인)?"
        r"|(\d{2,})\s*枚獲得[（(](\d+)[%％][）)]",
        re.IGNORECASE,
    )
    _RE_LOSE_COIN_PROB = re.compile(
        r"(\d+)[%％]\s*(?:概率|機率|chance\s*to\s*|확률로\s*)?(?:失去|lose\s*[^0-9]{0,6})\s*(\d{2,})\s*(?:辉光币|輝光幣|Coins?|코인)?"
        r"|(\d{2,})\s*枚失う[（(](\d+)[%％][）)]",
        re.IGNORECASE,
    )
    _RE_GAIN_COIN = re.compile(
        r"(?:获得|獲得|Obtain\s*[^0-9]{0,6})\s*(\d+)\s*(?:辉光币|輝光幣|Coins?)?"
        r"|を\s*(\d+)\s*枚獲得"
        r"|(\d+)(?:0(?=\s*획득)|(?![\d%]))\D{0,6}?획득",
        re.IGNORECASE,
    )
    _RE_POT_PROB = re.compile(
        r"(\d+)[%％][^，,。!！/]*?(?:潜能|潛能|Potential|잠재력)"
        r"|素質[^/]*?獲得[（(](\d+)[%％][）)]",
        re.IGNORECASE,
    )
    _RE_NOTE_PROB = re.compile(
        r"(\d+)[%％][^，,。!！/]*?(?:音符|Musical\s*Notes?|소리)"
        r"|音符[^/]*?獲得[（(](\d+)[%％][）)]",
        re.IGNORECASE,
    )
    _RE_NOTE_COUNT = re.compile(
        r"(?:获得|獲得|Obtain)\s*(\d+)\s*(?:个|個)?[^，,]*?(?:之音|音符|Melody|Musical\s*Notes?)"
        r"|(?:Melody|Musical\s*Notes?)\s*[×xX]\s*(\d+)"
        r"|(?:の音符|ランダムで)\s*(\d+)\s*個獲得"
        r"|(\d+)\s*개의\s*[^\s,，]*?\s*소리"
        r"|랜[덤럼]\s*소리\s*(\d+)\s*개",
        re.IGNORECASE,
    )

    def evaluate_event_choices(self, choices: list[Any], coins_now: int) -> Any | None:
        """Score all choices on an event screen on the tilted upper-tail %DPS objective.

        Returns the optimal ``Choice`` object, or ``None`` if no choice consequence could be parsed
        (allowing graceful fallback to regional JSON rules).
        """
        if not choices:
            return None

        L = self.ledger
        lam = L.lambda_coin
        # Upper-tail variance tilt gamma (rewards high-ceiling winning branches in record farming!)
        gamma = 0.28 if L.shop_visits >= 1 or coins_now >= 900 else 0.18

        parsed_any = False
        scored_choices: list[tuple[float, int, Any]] = []

        for idx, ch in enumerate(choices):
            cons = str(getattr(ch, "consequence", "") or "").strip()
            txt = str(getattr(ch, "text", "") or "").strip()
            val, ok = self._score_single_event_consequence(cons, txt, coins_now, lam, gamma)
            if ok:
                parsed_any = True
            scored_choices.append((val, -idx, ch))

        if not parsed_any:
            return None

        scored_choices.sort(key=lambda row: (row[0], row[1]), reverse=True)
        return scored_choices[0][2]

    def _score_single_event_consequence(
        self,
        cons: str,
        txt: str,
        coins_now: int,
        lam: float,
        gamma: float,
    ) -> tuple[float, bool]:
        if not cons:
            low_t = txt.lower()
            if any(k in low_t for k in ("离开", "離開", "算了", "leave", "pass", "立ち去る", "떠난다")):
                return 0.0, True
            return -0.05, False

        cons_low = cons.lower()

        # 0) Neutral heal / leave / nothing happens (0 coins, 0 survival risk in maxed teams)
        has_any_reward_kw = any(
            k in cons_low
            for k in (
                "潜能", "潛能", "potential", "素質", "잠재력",
                "音符", "之音", "melody", "note", "소리",
                "辉光币", "輝光幣", "coin", "コイン", "코인",
            )
        )
        is_heal_only = any(k in cons_low for k in ("恢复", "恢復", "recover", "回復", "회복")) and not has_any_reward_kw
        is_nothing = (
            not has_any_reward_kw
            and "%" not in cons_low
            and "％" not in cons_low
            and any(
                k in cons_low
                for k in ("无事发生", "無事發生", "nothing happens", "何も起きない", "何も起こらない", "아무 일도")
            )
        )

        # 1) Random change events: E117 (Coin/HP), E118 (Coin/HP/Pot), E119 (Coin/Pot)
        is_random_change = any(
            k in cons_low
            for k in ("随机变化", "隨機發生變化", "隨機變化", "randomly changes", "ランダムで変動", "랜덤 변화")
        )
        if is_random_change:
            has_pot = any(k in cons_low for k in ("潜能", "潛能", "potential", "素質", "잠재력"))
            has_hp = any(k in cons_low for k in ("生命", "hp", "체력"))
            if not has_pot:
                # E117: 1/4 (+100c), 1/4 (-100c), 1/2 (0c)
                u_win = 100.0 * lam
                u_lose = -min(coins_now, 100) * lam
                mean_exp = 0.25 * math.exp(gamma * u_win) + 0.25 * math.exp(gamma * u_lose) + 0.50
                # Upper-tail ceiling dominance bonus: +100c winning branch strictly dominates +30c by +70c!
                tail_dom = 70.0 * lam * 0.48
                return (math.log(max(1e-9, mean_exp)) / gamma) + tail_dom, True
            if has_hp:
                # E118: 1/3 (+100c), 1/3 (-100c), 1/6 (0), 1/6 (regular pot)
                v_pot = self.pot_engine.expected_draw_with_rerolls_value(role_mode="any", rarity_mode="regular")
                outcomes = [
                    (1.0 / 3.0, 100.0 * lam),
                    (1.0 / 3.0, -min(coins_now, 100) * lam),
                    (1.0 / 6.0, 0.0),
                    (1.0 / 6.0, v_pot),
                ]
                return math.log(sum(p * math.exp(gamma * u) for p, u in outcomes)) / gamma, True
            # E119: 1/3 (+120c), 1/3 (-120c), 1/3 (rare pot)
            v_rpot = self.pot_engine.expected_draw_with_rerolls_value(role_mode="any", rarity_mode="rare")
            outcomes = [
                (1.0 / 3.0, 120.0 * lam),
                (1.0 / 3.0, -min(coins_now, 120) * lam),
                (1.0 / 3.0, v_rpot),
            ]
            return math.log(sum(p * math.exp(gamma * u) for p, u in outcomes)) / gamma, True

        # Parse coin cost / note cost (5-region groups)
        def _first_int(match_obj: re.Match[str] | None) -> int:
            if not match_obj:
                return 0
            for g in match_obj.groups():
                if g and g.isdigit():
                    return int(g)
            return 0

        coin_cost = 0
        note_cost = 0
        m_notes_sp = self._RE_SPEND_NOTES.search(cons)
        if m_notes_sp:
            note_cost = _first_int(m_notes_sp)
            if sum(self.ledger.note_counts.values()) < note_cost:
                return -999.0, True
        elif not self._RE_SPEND_HP.search(cons):
            m_coin_sp = self._RE_SPEND_COIN.search(cons)
            if m_coin_sp:
                coin_cost = _first_int(m_coin_sp)
                if coins_now < coin_cost:
                    return -999.0, True

        if is_heal_only:
            return -float(coin_cost) * lam, True
        if is_nothing:
            return 0.0, True

        cost_util = float(coin_cost) * lam + (self.random_notes_loss_value(note_cost) if note_cost > 0 else 0.0)

        # Check potential draw reward
        has_pot_kw = any(k in cons_low for k in ("潜能", "潛能", "potential", "素質", "잠재력"))
        if has_pot_kw:
            # Scope & rarity
            if any(k in cons_low for k in ("主控", "main", "主力", "메인")):
                rmode = "main"
            elif any(k in cons_low for k in ("援护", "援護", "support", "支援", "지원")):
                rmode = "support"
            else:
                rmode = "any"

            if any(k in cons_low for k in ("稀有", "rare", "虹", "희귀")):
                rar = "rare"
            elif any(k in cons_low for k in ("普通", "common", "金", "일반")):
                rar = "common"
            else:
                rar = "regular"

            v_pot = self.pot_engine.expected_draw_with_rerolls_value(
                role_mode=rmode,
                rarity_mode=rar,
                avail_coins_after_buy=max(0, coins_now - coin_cost),
            )
            # Off-shelf grab-slot capacity value: discounted shop drinks are finite, so an extra event draw slot
            # replaces marginal full-price (200c+) / enhance capacity rather than average (140c) discounted stock.
            if rmode == "support" and len(self.ledger.roles) >= 3:
                role_has_targets = (
                    (self.ledger.role_unopened_lv6[1] + self.ledger.role_unopened_lv6[2]) > 0
                    or (self.ledger.role_unopened_must1[1] + self.ledger.role_unopened_must1[2]) > 0
                    or (self.ledger.role_opened_core_gap[1] + self.ledger.role_opened_core_gap[2]) > 0
                    or (self.ledger.role_opt_gap[1] + self.ledger.role_opt_gap[2]) > 0
                )
            elif rmode == "main" and self.ledger.roles:
                role_has_targets = (
                    self.ledger.role_unopened_lv6[0] > 0
                    or self.ledger.role_unopened_must1[0] > 0
                    or self.ledger.role_opened_core_gap[0] > 0
                    or self.ledger.role_opt_gap[0] > 0
                )
            else:
                role_has_targets = (self.ledger.total_raw_core_gap > 0 or any(self.ledger.role_opt_gap))
            slot_scarcity_bonus = (60.0 * lam) if role_has_targets else 0.02
            v_pot_full = v_pot + slot_scarcity_bonus

            cons_no_hp = self._RE_SPEND_HP.sub("", cons)
            m_pp = self._RE_POT_PROB.search(cons_no_hp)
            if m_pp:
                prob = max(0.0, min(1.0, _first_int(m_pp) / 100.0))
                alt_c = 0
                lose_c = 0
                m_cp = self._RE_GAIN_COIN_PROB.search(cons_no_hp)
                if m_cp:
                    nums = [int(g) for g in m_cp.groups() if g and g.isdigit()]
                    if len(nums) >= 2:
                        # CN/TW/EN/KR: (pct, coins); JP: (coins, pct)
                        alt_c = nums[0] if "枚獲得" in cons_no_hp else nums[1]
                m_lp = self._RE_LOSE_COIN_PROB.search(cons_no_hp)
                if m_lp:
                    nums = [int(g) for g in m_lp.groups() if g and g.isdigit()]
                    if len(nums) >= 2:
                        lose_c = nums[0] if "枚失う" in cons_no_hp else nums[1]
                u_hit = v_pot_full - cost_util
                u_miss = float(alt_c) * lam - float(min(coins_now, lose_c)) * lam - cost_util
                ent = math.log(prob * math.exp(gamma * u_hit) + (1.0 - prob) * math.exp(gamma * u_miss)) / gamma
                return ent, True

            return v_pot_full - cost_util, True

        # Check note reward (targeted or random, deterministic or probabilistic)
        has_note_kw = any(k in cons_low for k in ("之音", "音符", "melody", "musical note", "소리"))
        if has_note_kw and note_cost == 0:
            matched_mel = match_melody_in_text(cons, self.ledger.decoded_preset.get("lang"))
            m_nc = self._RE_NOTE_COUNT.search(cons)
            n_qty = 5
            if m_nc:
                for g in m_nc.groups():
                    if g and g.isdigit():
                        n_qty = int(g)
                        break
            if matched_mel:
                v_notes = self.note_pack_value(matched_mel, n_qty)
            else:
                v_notes = self.random_notes_gain_value(n_qty)

            cons_no_hp = self._RE_SPEND_HP.sub("", cons)
            m_np = self._RE_NOTE_PROB.search(cons_no_hp)
            if m_np:
                prob = max(0.0, min(1.0, _first_int(m_np) / 100.0))
                u_hit = v_notes - cost_util
                u_miss = -cost_util
                ent = math.log(prob * math.exp(gamma * u_hit) + (1.0 - prob) * math.exp(gamma * u_miss)) / gamma
                return ent, True

            return v_notes - cost_util, True

        # Check pure coin gain (e.g. +30c fallback, or E103 -5 random notes -> +150c)
        m_cg = self._RE_GAIN_COIN.search(cons)
        if m_cg or note_cost > 0:
            gained_c = 0
            if m_cg:
                for g in m_cg.groups():
                    if g and g.isdigit():
                        gained_c = int(g)
                        break
            elif "150" in cons:
                gained_c = 150
            elif "30" in cons:
                gained_c = 30
            if gained_c > 0:
                return float(gained_c) * lam - cost_util, True

        return -0.05, False


class Pruner:
    """Moderate 12F continuous ceiling-reachability pruner (wired to ``god_roll_mode`` & ``f12_strictness``)."""

    def __init__(self, ledger: CeilingLedger) -> None:
        self.ledger = ledger
        self._screen_ev_cache = ledger._screen_ev_cache
        self._screen_dist_cache = ledger._screen_dist_cache
        self._role_max3_cache = ledger._role_max3_cache

    def evaluate_12f(self, *, strictness: float = 1.0, god_roll_mode: bool = True) -> tuple[bool, str, dict[str, Any]]:
        L = self.ledger
        core_note_sum = sum(L.note_counts.get(m, 0) for m in L.core_note_ids)
        junk_cards: list[str] = []
        forbidden_hit: list[str] = []

        core_lvs = 0
        must1_unlocked = 0
        opt_weighted_lvs = 0.0
        donor_lvs = 0

        for r in L.roles:
            owned_r = L.owned_by_role[r.slot]
            for nm, lv in owned_r.items():
                if any(bad in nm for bad in L.forbidden):
                    forbidden_hit.append(nm)
                    continue
                _, kind = L.classify_card(r.name, nm)
                if kind == "lv6":
                    core_lvs += lv
                elif kind == "must1":
                    must1_unlocked += 1
                    donor_lvs += max(0, lv - 1)
                elif kind == "opt":
                    ow = r.opt_weights.get(nm, 0.4)
                    opt_weighted_lvs += lv * min(1.0, ow / 0.85)
                    donor_lvs += max(0, lv - 1)
                else:
                    junk_cards.append(nm)
                    donor_lvs += max(0, lv - 1)

        core_grabs = L.pink_core_count + core_lvs + must1_unlocked
        main_r = L.roles[0] if L.roles else None
        main_opened = (len(main_r.lv6_cores) - L.role_unopened_lv6[0]) if main_r else 0
        main_maxed = sum(1 for nm in main_r.lv6_cores if L.owned_by_role[0].get(nm, 0) >= 6) if main_r else 0
        main_reg = L.role_reg_counts[0] if main_r else 0
        main_upg = L.role_upgradable_counts[0] if main_r else 0
        main_gap = (L.role_unopened_lv6[0] * 6 + L.role_opened_core_gap[0]) if main_r else 0

        metrics: dict[str, Any] = {
            "core_grabs": core_grabs,
            "core_note_sum": core_note_sum,
            "eff_min_grabs": 0,
            "eff_min_notes": 0,
            "junk_cards": junk_cards,
            "hypercarry_mode": bool(main_r and len(main_r.lv6_cores) >= 7),
            "main_opened": main_opened,
            "main_maxed": main_maxed,
            "main_regular": main_reg,
            "main_upgradable": main_upg,
            "main_gap": main_gap,
            "main_padding": bool(main_r and main_reg >= main_r.tau and main_upg < 3),
            "note_only_reject": False,
            "harmony_floor_shadow_pass": True,
            "budget_progress": 0.0,
        }

        if not L.potentials_reliable or not L.owned_levels:
            return False, "", metrics

        if forbidden_hit:
            return True, f"误抓禁抓陷阱卡({','.join(forbidden_hit)})", metrics

        # Continuous F12 resource wealth (in potential-level equivalents):
        # Credits core levels + opened-card bonus + usable donor/optional progress + +3 procs + coin surplus + high-harmony note surplus!
        opened_lv6_cnt = sum(len(r.lv6_cores) - L.role_unopened_lv6[r.slot] for r in L.roles)
        eff_pot_prog = (
            float(core_lvs)
            + float(must1_unlocked) * 1.5
            + min(5.0, float(donor_lvs)) * 0.75
            + opt_weighted_lvs * 0.55
            + opened_lv6_cnt * 0.35
            + float(L.plus3_used) * 0.25
        )
        coin_equiv = (float(L.coins) - 2100.0) / 150.0

        note_equiv = 0.0
        high_h_share = sum(1 for hw in L.harmony_weights if hw >= 3) / float(max(1, len(L.harmony_weights)))
        if L.bag_notes_verified and high_h_share > 0.0:
            expected_f12_notes = 76.0 if len(L.core_note_ids) <= 4 else 68.0
            note_equiv = ((float(core_note_sum) - expected_f12_notes) / 22.0) * high_h_share

        budget_progress = round(eff_pot_prog + coin_equiv + note_equiv, 2)
        metrics["budget_progress"] = budget_progress

        total_target_pts = max(36.0, float(sum(len(r.lv6_cores) * 6 + len(r.lv1_must) for r in L.roles)))
        # Supply-anchored moderate 12F pruning threshold: F1-F11 tower supply is fixed (~33.5 eq levels after 650),
        # blended gently with preset core demand so GodRoll prunes bottom ~18-25% hopeless starts across 10..14-core builds.
        supply_anchored_base = 21.8 + 0.105 * total_target_pts
        mode_mult = 1.00 if god_roll_mode else 0.80
        req_progress = round(supply_anchored_base * mode_mult * max(0.25, float(strictness)), 2)
        metrics["min_budget_progress"] = req_progress

        if budget_progress < req_progress:
            return (
                True,
                f"12层综合冲顶潜力不足({budget_progress:.1f}<{req_progress:.1f}, 潜能={core_lvs}+机制{must1_unlocked}, 金币={L.coins}, 核心音符={core_note_sum})",
                metrics,
            )
        return False, "", metrics


# ---------------------------------------------------------------------------
# Live Runtime & Simulator State Bridge Helpers
# ---------------------------------------------------------------------------

def update_observed_pity_from_screen(
    potentials: list[Any],
    *,
    is_core: bool,
    is_enhance: bool,
    plus3_used: int,
    prev_p: bool,
    prev_q: bool,
) -> tuple[bool, bool]:
    """Update exact R4 ``(obs_P, obs_Q)`` belief from visible new cards on a regular draw screen."""
    if is_core or is_enhance:
        return prev_p, prev_q
    p_flag = bool(prev_p)
    q_flag = bool(prev_q) and (plus3_used < 10)
    for pot in potentials:
        ol = int(getattr(pot, "old_level", -1))
        nl = int(getattr(pot, "new_level", -1))
        if ol != 0 or nl <= 0:
            continue
        if nl == 1:
            p_flag = True
        elif nl == 2:
            p_flag = False
            q_flag = (plus3_used < 10)
        elif nl >= 3:
            p_flag = False
            q_flag = False
    if plus3_used >= 10:
        q_flag = False
    return p_flag, q_flag


def update_enhance_streak_from_screen(
    potentials: list[Any],
    *,
    prev_plus2_used: int,
    prev_streak_f: int,
) -> tuple[int, int]:
    """Update non-truncated ``(enhance_plus2_used, enhance_streak_f)`` from an enhance screen."""
    g = max(0, min(5, int(prev_plus2_used)))
    f = max(0, min(3, int(prev_streak_f)))
    if not potentials or g >= 5:
        return g, 0
    if any((int(getattr(p, "new_level", 0)) - int(getattr(p, "old_level", 0))) >= 2 for p in potentials):
        return min(5, g + 1), 0
    # If every card on screen was old_level >= 5, a +2 proc would be truncated to 5->6; do not inflate streak_f
    if all(int(getattr(p, "old_level", 0)) >= 5 for p in potentials):
        return g, f
    return g, min(3, f + 1)


_LEDGER_LRU_CACHE: OrderedDict[tuple[Any, ...], CeilingLedger] = OrderedDict()
_RUNTIME_STATE_BINDINGS: tuple[Any, Any, Any] | None = None
_PROGRESS_MOD: Any = None


def build_ledger_from_runtime_state(
    *,
    coins: int,
    in_shop: bool = False,
    shop_type: str = "",
    shop_refresh_remaining: int | None = None,
    note_counts_override: dict[str, int] | None = None,
) -> CeilingLedger:
    """Construct (or reuse from exact state LRU) a live :class:`CeilingLedger` from ``Universal650State``."""
    global _RUNTIME_STATE_BINDINGS, _PROGRESS_MOD
    if _RUNTIME_STATE_BINDINGS is None:
        from custom.climb_tower.climb_tower_potential.state import State as _State

        from . import progress as _progress_mod
        from .state import Universal650State as _st

        _PROGRESS_MOD = _progress_mod
        _RUNTIME_STATE_BINDINGS = (_State, _progress_mod, _st)
    State, progress_mod, st = _RUNTIME_STATE_BINDINGS

    tk_order = st.trekker_order
    owned_map: dict[tuple[str, str], int] = {}
    pink_cnt = 0
    needs_norm = False
    for p in State.owned_potentials:
        tk = p.trekker
        if tk is None or tk.name not in tk_order:
            needs_norm = True
            break
        lv = p.level
        if lv <= 0:
            continue
        if p.core:
            pink_cnt += 1
        elif tk.name:
            key = (tk.name, p.name)
            clv = 6 if lv > 6 else int(lv)
            prev_lv = owned_map.get(key)
            if prev_lv is None or clv > prev_lv:
                owned_map[key] = clv
    if needs_norm:
        progress_mod._normalize_owned_potentials()
        owned_map = {}
        pink_cnt = 0
        for p in State.owned_potentials:
            lv = p.level
            if lv <= 0:
                continue
            if p.core:
                pink_cnt += 1
            elif p.trekker is not None and p.trekker.name:
                key = (p.trekker.name, p.name)
                clv = 6 if lv > 6 else int(lv)
                prev_lv = owned_map.get(key)
                if prev_lv is None or clv > prev_lv:
                    owned_map[key] = clv

    if note_counts_override:
        notes_src: dict[str, int] = dict(st.note_counts)
        for k, v in note_counts_override.items():
            if v is not None and int(v) >= 0:
                notes_src[str(k)] = int(v)
    else:
        notes_src = st.note_counts

    notes_items_list: list[tuple[str, int]] = []
    for k, v in notes_src.items():
        ks = k if type(k) is str else str(k)
        if type(v) is int and 0 <= v <= NOTE_COUNT_LIMIT:
            notes_items_list.append((ks, v))
        else:
            iv = int(v)
            notes_items_list.append((ks, 0 if iv < 0 else (NOTE_COUNT_LIMIT if iv > NOTE_COUNT_LIMIT else iv)))
    notes_items_list.sort()
    notes_items_sig = tuple(notes_items_list)

    eff_shop_ref = (
        int(getattr(st, "shop_refresh_remaining_last", 2))
        if shop_refresh_remaining is None
        else int(shop_refresh_remaining)
    )

    enh_f = int(getattr(st, "enhance_streak_f", 0))
    obs_p = bool(getattr(st, "obs_pot_p", False))
    obs_q = bool(getattr(st, "obs_pot_q", False))
    ign_h_raw = getattr(st, "ignored_harmony_names", None)
    ign_h = frozenset(ign_h_raw) if ign_h_raw else _EMPTY_FROZENSET
    base_hw_raw = getattr(st, "base_harmony_weights", None)
    forb_fset = frozenset(st.forbidden_names) if st.forbidden_names else _EMPTY_FROZENSET

    owned_items_sig = tuple(sorted(owned_map.items()))
    h_spec_imm_key = _freeze_harmonies_spec(st.harmonies_spec)
    core_note_ids_sig = tuple(st.core_note_ids)
    core_note_freq_sig = tuple(sorted(st.core_note_freq.items())) if st.core_note_freq else ()
    state_key = (
        str(st.decoded_preset.get("code") or id(st.decoded_preset)),
        forb_fset,
        h_spec_imm_key,
        tuple(st.harmony_weights),
        tuple(base_hw_raw) if base_hw_raw else (),
        st.master_note,
        core_note_ids_sig,
        core_note_freq_sig,
        owned_items_sig,
        pink_cnt,
        notes_items_sig,
        int(coins),
        int(st.shop_visits),
        bool(in_shop),
        str(shop_type),
        eff_shop_ref,
        int(st.new_plus3_count),
        bool(st.plus3_count_reliable),
        int(st.enhance_plus2_count),
        enh_f,
        obs_p,
        obs_q,
        bool(st.potentials_reliable),
        bool(st.bag_notes_verified),
        ign_h,
    )
    cached_ledger = _LEDGER_LRU_CACHE.get(state_key)
    if cached_ledger is not None:
        _LEDGER_LRU_CACHE.move_to_end(state_key)
        return cached_ledger

    ledger = CeilingLedger(
        decoded_preset=st.decoded_preset,
        forbidden_names=forb_fset,
        harmonies_spec=st.harmonies_spec,
        harmony_weights=st.harmony_weights,
        base_harmony_weights=base_hw_raw if base_hw_raw else (),
        master_note=st.master_note,
        core_note_ids=st.core_note_ids,
        core_note_freq=st.core_note_freq,
        owned_levels=owned_map,
        pink_core_count=pink_cnt,
        note_counts=notes_src,
        coins=coins,
        shop_visits=st.shop_visits,
        in_shop=in_shop,
        shop_type=shop_type,
        shop_refresh_remaining=eff_shop_ref,
        plus3_used=st.new_plus3_count,
        plus3_reliable=st.plus3_count_reliable,
        enhance_plus2_used=st.enhance_plus2_count,
        enhance_streak_f=enh_f,
        obs_p=obs_p,
        obs_q=obs_q,
        potentials_reliable=st.potentials_reliable,
        bag_notes_verified=st.bag_notes_verified,
        ignored_harmony_names=ign_h if ign_h else None,
        _owned_items_sig=owned_items_sig,
        _notes_items_sig=notes_items_sig,
        _h_spec_imm_key=h_spec_imm_key,
    )
    _LEDGER_LRU_CACHE[state_key] = ledger
    if len(_LEDGER_LRU_CACHE) > 128:
        _LEDGER_LRU_CACHE.popitem(last=False)
    return ledger


def build_screen_offers(
    ledger: CeilingLedger,
    potentials: list[Any],
    *,
    is_core_screen: bool,
) -> list[ScreenOffer]:
    """Normalize raw ``Potential`` objects on screen into :class:`ScreenOffer` records."""
    global _PROGRESS_MOD

    offers: list[ScreenOffer] = []
    roles = ledger.roles
    n_roles = len(roles)
    for idx, p in enumerate(potentials):
        raw_name = str(getattr(p, "name", "") or "").strip()
        tk = getattr(p, "trekker", None)
        hint_role = str(getattr(tk, "name", "") or "") if tk is not None else ""
        hint_slot = int(getattr(tk, "index", -1)) if tk is not None else -1
        is_pink = bool(is_core_screen or getattr(p, "core", False))
        role_nm = ""
        canon_nm = ""
        # Exact-slot canonical fast path (O(1) when raw_name already matches slot_role's canonical pool)
        if 0 <= hint_slot < n_roles:
            slot_role = roles[hint_slot]
            if (is_pink and raw_name in slot_role.pink_cores) or (not is_pink and raw_name in slot_role.card_kinds):
                role_nm = slot_role.name
                canon_nm = raw_name
            elif not hint_role or (
                not is_pink
                and raw_name in slot_role.all_normals
                and hint_role in ledger.role_by_name
                and raw_name not in ledger.role_by_name[hint_role].all_normals
            ):
                hint_role = slot_role.name
        if not role_nm:
            if _PROGRESS_MOD is None:
                from . import progress as _progress_mod

                _PROGRESS_MOD = _progress_mod
            role_nm, canon_nm, _ = _PROGRESS_MOD._potential_identity(raw_name, hint_role, is_pink)
            if not role_nm and 0 <= hint_slot < n_roles:
                role_nm = roles[hint_slot].name
        eff_name = canon_nm or raw_name
        r_spec, kind = ledger.classify_card(role_nm, eff_name, is_core_pink=is_pink)
        slot = r_spec.slot if r_spec is not None else (hint_slot if 0 <= hint_slot < 3 else -1)
        is_forb = bool(eff_name) and any(bad in eff_name for bad in ledger.forbidden)
        ol = 0 if is_pink else max(0, int(getattr(p, "old_level", 0)))
        nl = 1 if is_pink else max(ol, int(getattr(p, "new_level", ol)))
        offers.append(
            ScreenOffer(
                index=idx,
                slot=slot,
                role=role_nm,
                name=eff_name,
                old_lv=ol,
                new_lv=nl,
                span=max(0, nl - ol),
                rarity=str(getattr(p, "rarity", "") or ""),
                is_core_pink=is_pink,
                is_forbidden=is_forb,
                kind=kind,
            )
        )
    return offers


def evaluate_completed_record_quality(
    *,
    decoded_preset: dict[str, Any],
    forbidden_names: set[str] | frozenset[str],
    harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]],
    harmony_weights: list[int] | tuple[int, ...],
    base_harmony_weights: list[int] | tuple[int, ...] | None = None,
    master_note: str = "",
    core_note_ids: list[str] | tuple[str, ...] = (),
    core_note_freq: dict[str, int] | None = None,
    owned_potentials: list[Any] | tuple[Any, ...] | Any = (),
    note_counts: dict[str, int] | None = None,
    panel_score: int | None = None,
    rec_level: int = -1,
    potentials_reliable: bool = True,
    resumed_without_checkpoint: bool = False,
    settlement_notes_read: bool = False,
    settlement_notes_complete: bool | None = None,
    donor_inventory_reliable: bool = True,
) -> dict[str, Any]:
    """Evaluate a completed F20 record's universal post-edit %DPS utility and culling reliability.

    Uses zero character-specific hardcoding: simulates optimal 5-pt potential transfer
    (``臻藏之酿``) + exact 15-note DP transfer (``万籁之音``) + ``StarTowerBuildRank``
    white-ATK cliffs + 3-tier concerto weights onto one continuous ``post_edit_utility`` scale.
    """
    try:
        from custom.climb_tower.climb_tower_potential.handler_json import AssistantPriorityHandler

        match_pot_name = AssistantPriorityHandler._match_potential_name
    except Exception:
        match_pot_name = lambda a, b: a == b

    forb_set = {str(x).strip() for x in (forbidden_names or ()) if str(x).strip()}
    notes = {
        str(k): min(NOTE_COUNT_LIMIT, max(0, int(v)))
        for k, v in (note_counts or {}).items()
        if v is not None and int(v) >= 0
    }
    raw_trekkers = list(decoded_preset.get("trekkers") or [])
    trekker_names = [str(t.get("name") or "") for t in raw_trekkers]
    trekker_set = set(trekker_names)
    normals_by_tk = {str(t.get("name") or ""): tuple(t.get("all_normals") or ()) for t in raw_trekkers}
    pinks_by_tk = {str(t.get("name") or ""): tuple(t.get("pink_cores") or ()) for t in raw_trekkers}
    normals_set_by_tk = {tn: set(vals) for tn, vals in normals_by_tk.items()}
    pinks_set_by_tk = {tn: set(vals) for tn, vals in pinks_by_tk.items()}

    owned_pinks_by_role: dict[str, set[str]] = {tn: set() for tn in trekker_names}
    owned_levels: dict[tuple[str, str], int] = {}
    unassigned_grabs = 0
    unassigned_pink_cnt = 0
    all_assigned = True
    raw_pot_list = list(owned_potentials or ())

    for p in raw_pot_list:
        raw_name = str(getattr(p, "name", "") or "").strip()
        lv = int(getattr(p, "level", 0) or 0)
        is_pink = bool(getattr(p, "core", False))
        if not raw_name or lv <= 0:
            continue
        tk_obj = getattr(p, "trekker", None)
        tk_name = str(getattr(tk_obj, "name", "") or "").strip() if tk_obj is not None else ""

        pool_set_map = pinks_set_by_tk if is_pink else normals_set_by_tk
        pool_seq_map = pinks_by_tk if is_pink else normals_by_tk
        resolved_role = ""
        canon_name = ""

        # 1) Exact match on hinted trekker, else unique exact match across all 3 trekkers
        if tk_name in trekker_set and raw_name in pool_set_map.get(tk_name, set()):
            resolved_role = tk_name
            canon_name = raw_name
        else:
            exact_matches = [tn for tn in trekker_names if raw_name in pool_set_map.get(tn, set())]
            if len(exact_matches) == 1:
                resolved_role = exact_matches[0]
                canon_name = raw_name
            else:
                # 2) Unique fuzzy catalog normalization (handles minor OCR drops cleanly;
                # require >=2 non-punctuation chars so 1-char noise never falsely matches a card)
                if len(re.sub(r"\W", "", raw_name)) >= 2:
                    scoped_roles = [tk_name] if tk_name in trekker_set else trekker_names
                    fuzzy_matches = [
                        (tn, cand)
                        for tn in scoped_roles
                        for cand in pool_seq_map.get(tn, ())
                        if match_pot_name(raw_name, cand)
                    ]
                    if not fuzzy_matches and tk_name in trekker_set:
                        fuzzy_matches = [
                            (tn, cand)
                            for tn in trekker_names
                            for cand in pool_seq_map.get(tn, ())
                            if match_pot_name(raw_name, cand)
                        ]
                    if len(fuzzy_matches) == 1:
                        resolved_role, canon_name = fuzzy_matches[0]

        if resolved_role and canon_name:
            if is_pink:
                owned_pinks_by_role.setdefault(resolved_role, set()).add(canon_name)
            else:
                key = (resolved_role, canon_name)
                owned_levels[key] = max(owned_levels.get(key, 0), min(6, lv))
        else:
            # Unrecognized card name or ambiguous owner -> mark unreliable so auto-cull never misclassifies it as junk
            all_assigned = False
            if is_pink:
                unassigned_pink_cnt += 1
                unassigned_grabs += 1
            else:
                unassigned_grabs += min(6, max(1, lv))

    # Compute deduplicated per-trekker grabs & pink counts after normalization
    per_tk_grabs_map: dict[str, int] = {tn: len(owned_pinks_by_role.get(tn, set())) for tn in trekker_names}
    for (r_nm, _c_nm), lv_val in owned_levels.items():
        per_tk_grabs_map[r_nm] = per_tk_grabs_map.get(r_nm, 0) + lv_val
    total_pink_cnt = sum(len(s) for s in owned_pinks_by_role.values()) + unassigned_pink_cnt
    per_trekker_grabs = [per_tk_grabs_map.get(tn, 0) for tn in trekker_names]
    total_grabs = sum(per_trekker_grabs) + unassigned_grabs

    ledger = CeilingLedger(
        decoded_preset=decoded_preset,
        forbidden_names=forb_set,
        harmonies_spec=list(harmonies_spec or []),
        harmony_weights=list(harmony_weights or []),
        base_harmony_weights=list(base_harmony_weights) if base_harmony_weights is not None else None,
        master_note=master_note,
        core_note_ids=list(core_note_ids or ()),
        core_note_freq=dict(core_note_freq or {}),
        owned_levels=owned_levels,
        pink_core_count=total_pink_cnt,
        note_counts=notes,
        coins=0,
        shop_visits=4,
        in_shop=False,
        shop_type="final",
        shop_refresh_remaining=0,
        plus3_used=10,
        plus3_reliable=True,
        enhance_plus2_used=5,
        enhance_streak_f=0,
        obs_p=False,
        obs_q=False,
        potentials_reliable=potentials_reliable,
        bag_notes_verified=settlement_notes_read,
    )

    missing_pink_names: list[str] = []
    req_pink_total = 0
    for r in ledger.roles:
        have_pinks = owned_pinks_by_role.get(r.name, set())
        for p_nm in r.pink_cores:
            req_pink_total += 1
            if p_nm not in have_pinks:
                missing_pink_names.append(p_nm)
    missing_pinks = len(missing_pink_names)

    can_edit = (
        (rec_level >= 21)
        or (panel_score is not None and panel_score >= 5800)
        or (rec_level < 0 and panel_score is None)
    )

    # Optimal 5-pt potential transfer simulation across owned regular cards (levels clamped to 1..6;
    # preset Lv.6 core targets only receive and never cannibalize other Lv.6 core targets).
    edited_by_role: list[dict[str, int]] = [dict(d) for d in ledger.owned_by_role]
    edit_cards: list[list[Any]] = []  # [slot, name, cur_lv, step_val, can_receive, can_donate]
    for r in ledger.roles:
        for nm, cur_lv in edited_by_role[r.slot].items():
            if cur_lv <= 0:
                continue
            is_forb = any(bad in nm for bad in ledger.forbidden)
            _, kind = ledger.classify_card(r.name, nm)
            if is_forb:
                step_v = -0.50
                can_recv = False
                can_donate = True
            elif kind == "lv6":
                step_v = 1.34 * r.core_weights.get(nm, r.role_factor)
                can_recv = True
                can_donate = False
            elif kind == "opt":
                step_v = 0.80 * r.opt_weights.get(nm, 0.45)
                can_recv = True
                can_donate = True
            elif kind == "must1":
                step_v = 0.04
                can_recv = False
                can_donate = True
            else:
                step_v = 0.03
                can_recv = False
                can_donate = True
            edit_cards.append([r.slot, nm, int(cur_lv), float(step_v), can_recv, can_donate])

    pot_edit_moved = 0
    if can_edit and edit_cards:
        for _ in range(5):
            recips = [c for c in edit_cards if c[4] and c[2] < 6]
            donors = [c for c in edit_cards if c[5] and c[2] > 1]
            if not recips or not donors:
                break
            best_recip = max(recips, key=lambda c: (c[3], -c[0], c[1]))
            best_donor = min(donors, key=lambda c: (c[3], c[0], c[1]))
            if best_recip is best_donor or best_recip[3] <= best_donor[3] + 1e-6:
                break
            best_donor[2] -= 1
            best_recip[2] += 1
            pot_edit_moved += 1
        for slot_i, nm, final_lv, _, _, _ in edit_cards:
            edited_by_role[slot_i][nm] = int(final_lv)

    unopened_lv6_names: list[str] = []
    unopened_must1_names: list[str] = []
    post_edit_core_gap = 0
    retained_opt_levels = 0
    core_delta = 0.0
    opt_delta = 0.0

    for r in ledger.roles:
        ed_r = edited_by_role[r.slot]
        for nm in r.lv6_cores:
            w = r.core_weights.get(nm, r.role_factor)
            lv = ed_r.get(nm, 0)
            if lv <= 0:
                unopened_lv6_names.append(nm)
                post_edit_core_gap += 6
                core_delta -= (2.40 + 6.0 * 1.34) * w
            elif lv < 6:
                gap = 6 - lv
                post_edit_core_gap += gap
                core_delta -= float(gap) * (1.34 * w)
        for nm in r.lv1_must:
            w = r.core_weights.get(nm, r.role_factor)
            lv = ed_r.get(nm, 0)
            if lv <= 0:
                unopened_must1_names.append(nm)
                post_edit_core_gap += 1
                core_delta -= 4.20 * w

        lv6_set = set(r.lv6_cores)
        must_set = set(r.lv1_must)
        for nm, lv in ed_r.items():
            if lv <= 0:
                continue
            if any(bad in nm for bad in ledger.forbidden):
                opt_delta -= 12.0 + float(lv) * 0.50
            elif nm in lv6_set or nm in must_set:
                continue
            elif nm in r.optionals:
                retained_opt_levels += lv
                ow = r.opt_weights.get(nm, 0.45)
                opt_delta += 0.45 * ow + float(lv) * 0.80 * ow
            else:
                opt_delta += float(lv) * 0.03

    raw_reg_lvs = sum(sum(d.values()) for d in ledger.owned_by_role)
    base_score_no_h = (
        sum(min(NOTE_COUNT_LIMIT, max(0, v)) for v in notes.values()) * 15
        + raw_reg_lvs * 60
        + max(6, total_pink_cnt) * 180
    )
    raw_h_pairs = (
        _compute_harmonies_from_notes(notes, ledger.harmonies_spec)
        if (notes and ledger.harmonies_spec)
        else []
    )
    raw_h_levels = tuple(int(lv) for _, lv in raw_h_pairs)
    raw_h_sum = sum(raw_h_levels)
    calc_raw_score = base_score_no_h + raw_h_sum * 120

    # Validate panel_score against official rec_level score bounds AND exact live BuildScore checksum
    panel_score_valid = True
    if panel_score is not None:
        ps_i = int(panel_score)
        if 1 <= rec_level <= len(BUILD_RANK_TABLE):
            lo_b = BUILD_RANK_TABLE[rec_level - 1][1]
            hi_b = (BUILD_RANK_TABLE[rec_level][1] - 1) if rec_level < len(BUILD_RANK_TABLE) else None
            if ps_i < lo_b or (hi_b is not None and ps_i > hi_b):
                panel_score_valid = False
        if (
            panel_score_valid
            and settlement_notes_complete is True
            and ledger.harmonies_spec
            and all_assigned
            and missing_pinks == 0
            and abs(ps_i - calc_raw_score) >= 60
        ):
            panel_score_valid = False

    dp_base_score_no_h = (
        max(0, int(panel_score) - raw_h_sum * 120)
        if (panel_score is not None and panel_score > 0 and panel_score_valid and settlement_notes_read)
        else base_score_no_h
    )

    edited_notes = dict(notes)
    if can_edit and ledger.harmonies_spec and notes:
        note_plan, _, edited_h_levels = EconomyEngine.plan_ceiling_note_edit(
            notes,
            ledger.harmonies_spec,
            ledger.harmony_weights,
            base_score_no_h=dp_base_score_no_h,
        )
        for mk, delta in note_plan.changes.items():
            edited_notes[mk] = max(0, min(NOTE_COUNT_LIMIT, edited_notes.get(mk, 0) + int(delta)))
    else:
        note_plan = HarmonyPlan(raw_h_sum, 0, {})
        edited_h_levels = raw_h_levels

    edited_h_sum = sum(edited_h_levels)
    h_util = (
        EconomyEngine.harmony_utility(edited_h_levels, ledger.harmony_weights)
        if ledger.harmonies_spec
        else 6.0
    )
    harm_delta = h_util - 6.0

    calc_ed_score = base_score_no_h + edited_h_sum * 120
    if panel_score is not None and panel_score > 0 and panel_score_valid:
        h_delta_pts = (
            (edited_h_sum - raw_h_sum) * 120
            if (can_edit and settlement_notes_read and ledger.harmonies_spec)
            else 0
        )
        edited_score = max(0, int(panel_score) + h_delta_pts)
    elif notes and settlement_notes_read:
        edited_score = int(calc_ed_score)
    elif 1 <= rec_level <= len(BUILD_RANK_TABLE):
        edited_score = int(BUILD_RANK_TABLE[rec_level - 1][1])
    else:
        edited_score = 0

    idx_rank = bisect_right(_RANK_MIN_SCORES, edited_score) - 1
    rank_row = BUILD_RANK_TABLE[idx_rank if idx_rank >= 0 else 0]
    edited_rank_lv = int(rank_row[0])
    atk_ed = float(rank_row[2])
    white_dps_delta = (
        ((atk_ed - 3136.0) / (16500.0 + 3136.0)) * 100.0
        + max(0.0, float(edited_score) - 9000.0) * 0.00015
    )

    eff_core_notes = ledger.core_note_ids or ((ledger.master_note,) if ledger.master_note else ())
    core_note_sum = sum(edited_notes.get(m, 0) for m in eff_core_notes)
    note_delta = (float(core_note_sum) - 160.0) * 0.012 if eff_core_notes else 0.0
    pink_delta = -50.0 * float(missing_pinks) + (
        min(0.0, (float(total_pink_cnt) - 6.0) * 3.0) if req_pink_total == 0 else 0.0
    )
    post_edit_utility = round(
        100.0 + pink_delta + core_delta + opt_delta + harm_delta + white_dps_delta + note_delta,
        2,
    )

    # Anti-false-delete reliability guard: EVERY tracking, disc, note & score check must hold.
    # - Tower 8 has 6 deterministic CORE nodes and only 4 pink cores (2 branches) per trekker,
    #   so missing a required preset pink core at F20 settlement indicates an OCR / state-tracking drop.
    # - Empty harmonies_spec means disc discovery failed on a discless ShareCode -> cannot evaluate concertos.
    # - settlement_notes_complete=False means at least one note slot (incl. junk donors) failed OCR on the bar.
    score_or_lv_valid = panel_score_valid and (
        (rec_level > 0) or (panel_score is not None and panel_score >= 1000)
    )
    bar_core_notes = [
        mid
        for mid in ledger.core_note_ids
        if mid == ledger.master_note or mid not in ELEMENT_MELODIES
    ]
    notes_valid = bool(
        ledger.harmonies_spec
        and settlement_notes_read
        and (settlement_notes_complete is not False)
        and all(mid in notes for mid in bar_core_notes)
    )
    reliable_for_cull = bool(
        potentials_reliable
        and not resumed_without_checkpoint
        and donor_inventory_reliable
        and bool(owned_levels)
        and all_assigned
        and missing_pinks == 0
        and score_or_lv_valid
        and notes_valid
    )

    return {
        "reliable_for_cull": reliable_for_cull,
        "can_edit": can_edit,
        "missing_pinks": missing_pinks,
        "missing_pink_names": tuple(missing_pink_names),
        "unopened_lv6_names": tuple(unopened_lv6_names),
        "unopened_must1_names": tuple(unopened_must1_names),
        "unopened_mandatory_cnt": len(unopened_lv6_names) + len(unopened_must1_names),
        "post_edit_core_gap": post_edit_core_gap,
        "pot_edit_moved": pot_edit_moved,
        "retained_opt_levels": retained_opt_levels,
        "raw_harmony_levels": raw_h_levels,
        "edited_harmony_levels": edited_h_levels,
        "note_edit_moved": note_plan.moved,
        "edited_score": edited_score,
        "edited_rank_lv": edited_rank_lv,
        "post_edit_utility": post_edit_utility,
        "per_trekker_grabs": per_trekker_grabs,
        "total_grabs": total_grabs,
    }


