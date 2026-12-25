"""Tower 8 (Difficulty 8) R4-Aligned 20-Floor World Model & Optimal Edit Solver.

Aligns the offline simulation kernels with the battle-tested Tower 8 state-space
specification ``state_space_v6_20261115_r4`` (``stella_sim.py``) and the joint
note belief/drop model ``NoteStateSpace v5/r3`` (``joint_current``):

    Portions of the Tower 8 state-space transition rules (ROUTE, EVENT_DATA
    weights & rational kernels, (P, Q, h) potential grade Markov chain,
    ordinary_old_probability, role weights, _quality_count, enhance (g, f)
    pity, shop _shelf stock/discount rules, scratch-card/EXTRA pity, and
    NoteStateSpace v5/r3 package allocation + Polya urn note drops) are
    adapted from Stella Sora neural critic/joint models:
    Copyright (c) 2026 dango636, licensed under the MIT License.

Preserves all AutoTowerEX strengths on top of the exact R4 state space:
- Production-in-the-Loop execution of real ``auto_tower_ex`` decision code
- Full 6-concerto + 15-note ``万籁之音`` + 5-pt ``臻藏之酿`` optimal edit solver
- 27B/59B ShareCode decoding, ♥ T0/T1 priority split, Lv.1+♥ mandatory unlocks
- F2 650 early-abort, F5 no-650 abort, 12F checkpoint abort & ``grad_per_hour``
- Deterministic stage-keyed RNG streams for bit-identical seeding & CRN pairing
"""

from __future__ import annotations

import copy
import json
import random
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

from .adapter import PolicyOverrides, ProductionPolicyAdapter
from .data_loader import (
    LV25_CLIFF_SCORE,
    RAINBOW_CLIFF_SCORE,
    SimTeamSpec,
    compute_build_score,
    compute_ceiling_dps_index,
    compute_dps_proxy,
    compute_harmony_levels,
    lookup_build_rank,
)

# ---------------------------------------------------------------------------
# R4 Exact State-Space Constants (state_space_v6_20261115_r4, MIT dango636)
# ---------------------------------------------------------------------------

R4_MODEL_VERSION = "state_space_v6_20261115_r4"
R4_INITIAL_POOL_LENGTHS: tuple[int, ...] = (3, 9, 3, 9, 3, 9)
R4_ENHANCE_PRICES: tuple[int, ...] = (60, 120, 180, 260, 340, 540, 740)
R4_DRINK_PRICES: tuple[int, ...] = (100, 160, 200)

# Exact 45-step Tower 8 route: 14 BATTLE, 6 CORE + 13 DRAW (= 19 TeamExp), 3 EVENT, 5 EXTRA, 4 SHOP
R4_ROUTE: tuple[tuple[str, int, int], ...] = (
    ("BATTLE", 1, 80), ("CORE", 1, 0), ("EXTRA", 1, 0), ("EVENT", 2, 0),
    ("BATTLE", 3, 80), ("DRAW", 3, 0), ("EXTRA", 3, 0),
    ("BATTLE", 4, 320), ("DRAW", 4, 0), ("SHOP", 5, 1),
    ("BATTLE", 6, 700), ("CORE", 6, 0), ("DRAW", 6, 0),
    ("BATTLE", 7, 80), ("BATTLE", 8, 320), ("CORE", 8, 0), ("DRAW", 8, 0),
    ("EVENT", 9, 0), ("BATTLE", 10, 80), ("CORE", 10, 0), ("EXTRA", 10, 0),
    ("BATTLE", 11, 320), ("DRAW", 11, 0), ("DRAW", 11, 0), ("SHOP", 12, 2),
    ("BATTLE", 13, 700), ("CORE", 13, 0), ("DRAW", 13, 0),
    ("BATTLE", 14, 80), ("EXTRA", 14, 0),
    ("BATTLE", 15, 320), ("CORE", 15, 0), ("DRAW", 15, 0), ("EVENT", 16, 0),
    ("BATTLE", 17, 80), ("DRAW", 17, 0), ("EXTRA", 17, 0),
    ("BATTLE", 18, 320), ("DRAW", 18, 0), ("DRAW", 18, 0), ("SHOP", 19, 3),
    ("BATTLE", 20, 700), ("DRAW", 20, 0), ("DRAW", 20, 0), ("SHOP", 20, 4),
)

# Exact R4 ordinary event spawn weights (sum = 382; Event 105 has weight 0 and uses pre-F5 2/3 gate)
R4_EVENT_WEIGHTS: dict[int, int] = {
    101: 10, 102: 6, 103: 60, 104: 4, 105: 0, 106: 4, 107: 40,
    108: 20, 109: 8, 110: 4, 111: 8, 112: 8, 113: 3, 114: 20,
    115: 10, 116: 3, 117: 60, 118: 8, 119: 3, 120: 20, 121: 8,
    122: 3, 123: 8, 124: 8, 125: 4, 126: 8, 127: 40, 128: 4,
}
R4_REPEATABLE_EVENTS: frozenset[int] = frozenset((121,))

# Exact stationary 3-tier Event 105 pity distribution:
# P(win) = 1 / (1 + 0.70 + 0.70 * 0.35) = 200 / 389 (~51.4139%)
R4_EVENT_105_WIN_PROB = Fraction(200, 389)
R4_EVENT_105_TIER_SHARES: tuple[Fraction, Fraction, Fraction] = (
    Fraction(200, 389),
    Fraction(140, 389),
    Fraction(49, 389),
)
R4_EVENT_105_TIER_PROBS: tuple[float, float, float] = (0.30, 0.65, 1.00)
R4_EVENT_105_TIER_ADV_PCT: tuple[int, int, int] = (30, 65, 100)

# Exact NoteStateSpace v5/r3 (joint_current/note_kernel.py & note_belief.py)
R4_BATTLE_NOTE_UNIT = 3
R4_NOTE_POLYA_ALPHA = 7
R4_EARLY_NOTE_FLOORS: tuple[int, ...] = (1, 3, 4)
R4_EARLY_NOTE_WEIGHTS: tuple[int, ...] = (2, 2, 1)
R4_MIDDLE_NOTE_FLOORS: tuple[int, ...] = (7, 8, 10, 11)
R4_MIDDLE_NOTE_WEIGHTS: tuple[int, ...] = (2, 3, 3, 2)
R4_LATE_NOTE_FLOORS: tuple[int, ...] = (14, 15, 17, 18)
R4_LATE_NOTE_WEIGHTS: tuple[int, ...] = (4, 4, 3, 3)
R4_BOSS_FLOORS: frozenset[int] = frozenset((6, 13, 20))
R4_BONUS_BUDGET_SUPPORT: tuple[int, ...] = (2, 3, 4)

# Backward-compatible 20-floor blueprint table ([6, 7, 7]): (floor_no, stage, kind, base_coins, base_exp)
TOWER8_FLOORS: tuple[tuple[int, int, str, int, int], ...] = (
    # Stage 1 (6F)
    (1, 1, "normal", 80, 50),
    (2, 1, "event", 0, 0),
    (3, 1, "normal", 80, 50),
    (4, 1, "elite", 320, 100),
    (5, 1, "shop", 0, 0),
    (6, 1, "boss", 700, 200),
    # Stage 2 (7F)
    (7, 2, "normal", 80, 50),
    (8, 2, "elite", 320, 200),
    (9, 2, "event", 0, 0),
    (10, 2, "normal", 80, 50),
    (11, 2, "elite", 320, 200),
    (12, 2, "shop", 0, 0),
    (13, 2, "boss", 700, 200),
    # Stage 3 (7F)
    (14, 3, "normal", 80, 50),
    (15, 3, "elite", 320, 200),
    (16, 3, "event", 0, 0),
    (17, 3, "normal", 80, 50),
    (18, 3, "elite", 320, 200),
    (19, 3, "shop", 0, 0),
    (20, 3, "boss", 700, 200),
)

# Official StarTowerTeamExp thresholds: Lv.1->2 (50), Lv.2->3 (50), Lv.3->20 (17 * 100) = 1800 -> 19 draws (6 CORE + 13 DRAW)
TEAM_EXP_THRESHOLDS: tuple[int, ...] = (50, 50) + (100,) * 17

MELODY_CN_MAP: dict[str, str] = {
    "melody_of_aqua": "水之音",
    "melody_of_ignis": "火之音",
    "melody_of_terra": "地之音",
    "melody_of_ventus": "风之音",
    "melody_of_lux": "光之音",
    "melody_of_umbra": "暗之音",
    "melody_of_pummel": "强攻之音",
    "melody_of_luck": "幸运之音",
    "melody_of_ultimate": "绝招之音",
    "melody_of_skill": "技巧之音",
    "melody_of_burst": "暴发之音",
    "melody_of_focus": "专注之音",
    "melody_of_stamina": "体力之音",
}

DEFAULT_CALIBRATION_PROFILE: dict[str, Any] = {
    "version": "2.0.0-r4-aligned",
    "economy": {
        "start_coins": 400,
        "floor_coin_rewards": {"normal": 80, "elite": 320, "boss": 700},
        "scratch_card_prob": 0.50,
        "scratch_card_amount": 50,
        "scratch_card_max": 5,
        "extra_coin_per_stage_estimate": {"stage1": 0, "stage2": 0, "stage3": 0},
    },
    "notes": {
        "starting_extra_notes": 3,
        "support_disc_starting_notes_default": 42,
        "surprise_note_prob": 0.20,
        "surprise_note_amount": 6,
        "surprise_note_max": 4,
        "boss_bonus_note_prob": 0.60,
        "boss_bonus_note_amount": 9,
        "primary_drop_bias": 0.80,
        "event_random_notes_inherit_primary_bias": True,
        "shop_note_uniform_drop_pool": True,
        "stage_base_note_drops": {"normal": 3.47, "elite": 5.55, "boss": 7.97},
    },
    "potentials": {
        "global_plus3_cap": 10,
        "enhance_plus2_total": 5,
        "enhance_plus2_window": 13,
        "kind_cap": {"main": 6, "assist1": 5, "assist2": 5},
        "refresh_cost": 40,
        "refresh_trekker_switch_prob": 0.5736,
        "new_card_plus3_prob_before_cap": 0.5034,
        "new_card_plus2_prob_before_cap_cond": 0.25,
        "new_card_plus2_prob_after_cap": 0.6711,
        "upgrade_plus2_prob": 0.0,
        "rare_vs_normal_draw_weight_ratio": 0.75,
    },
    "shop": {
        "slot_count": 8,
        "global_refresh_limit": 2,
        "refresh_cost": 100,
        "final_refresh_cost": 100,
        "discount_80_slots": 4,
        "discount_50_upgrade_prob": 0.70,
        "discount_50_max": 2,
        "enhance_cost_ladder": [0, 60, 120, 180, 260, 340, 540, 740],
        "drinks_per_page_dist": {"2": 0.006, "3": 0.127, "4": 0.375, "5": 0.492},
        "spec_drink_ratio": 0.206,
        "note_pack_5_ratio": 0.7694,
        "slot_type_weights": {
            "drink_general": 0.433,
            "drink_main_spec": 0.112,
            "note_pack_5": 0.350,
            "note_pack_15": 0.105,
        },
    },
    "events": {
        "post_combat_event_prob": 0.30,
        "post_combat_event_max": 5,
        "post_combat_eligible_room_types": ["normal"],
        "event_105_f2_prob": 2.0 / 3.0,
        "event_105_pre_f5_postcombat_prob": 2.0 / 3.0,
        "event_105_win_prob": float(R4_EVENT_105_WIN_PROB),
        "event_105_tiers": {
            "30pct": {"advertised_prob": 0.30, "tier_share": float(R4_EVENT_105_TIER_SHARES[0]), "n": 0},
            "65pct": {"advertised_prob": 0.65, "tier_share": float(R4_EVENT_105_TIER_SHARES[1]), "n": 0},
            "100pct": {"advertised_prob": 1.00, "tier_share": float(R4_EVENT_105_TIER_SHARES[2]), "n": 0},
        },
        "event_weights": {str(k): v for k, v in R4_EVENT_WEIGHTS.items() if v > 0},
    },
    "timing_seconds": {
        "f2_650_abort_sec": 43.6,
        "f5_no650_abort_sec": 50.4,
        "f12_abort_sec": 170.4,
        "full_clear_sec": 431.2,
        "per_shop_sec": 66.3,
        "per_pot_refresh_sec": 2.2,
        "per_shop_refresh_sec": 3.0,
        "per_enhance_sec": 1.8,
    },
    "empirical_targets": {},
}


# ---------------------------------------------------------------------------
# Pure R4 Exact Probability Kernel Functions (unit-testable building blocks)
# ---------------------------------------------------------------------------

def _bern(rng: random.Random, num: int, den: int) -> bool:
    return num >= den or (num > 0 and rng.randrange(den) < num)


def _weighted_int(rng: random.Random, weights: tuple[int, ...] | list[int]) -> int:
    total = sum(weights)
    if total <= 0:
        raise ValueError("nonpositive categorical total")
    x = rng.randrange(total)
    for i, w in enumerate(weights):
        if x < w:
            return i
        x -= w
    return len(weights) - 1


def ordinary_old_probability(count: int, role: int) -> Fraction:
    """R4 Section 5.2 exact probability an offer slot draws an owned potential.

    ``role`` is 1-based (1=Main, 2=Assist1, 3=Assist2). ``count`` is the total
    number of owned regular potentials for ``role`` (including Lv.6 maxed cards).
    """
    tau = 6 if role == 1 else 5
    if count <= 1:
        return Fraction(0)
    if count <= 3:
        return Fraction(1, 2)
    if count < tau:
        return Fraction(3, 4)
    return Fraction(1)


def r4_role_weight(count: int, role: int) -> int:
    """R4 exact role selection weight for ``roleMode == 'any'`` (1=Main, 2/3=Assist)."""
    tau = 6 if role == 1 else 5
    w = max(1, min(100, 30 * min(4, max(0, tau - count)) - 10))
    return (4 if role == 1 else 3) * w


def r4_quality_count(k: int, nr: int, nc: int, rarity: str, rng: random.Random) -> int:
    """R4 exact rare-card count out of ``k`` slots bounded by ``(nr, nc)``."""
    if k <= 0:
        return 0
    if rarity == "rare":
        raw = k
    elif rarity == "common":
        raw = 0
    elif rarity == "regular":
        raw = sum(1 for _ in range(k) if rng.randrange(5) == 0)
    else:
        raise ValueError(f"unknown rarity: {rarity!r}")
    return min(min(k, nr), max(max(0, k - nc), raw))


def r4_enhance_prob(g: int, f: int, *, max_procs: int = 5) -> Fraction:
    """R4 exact enhance +2 probability given ``g`` prior procs and ``f`` consecutive misses."""
    if g >= max_procs:
        return Fraction(0)
    return Fraction(min(3 * (f + 1), 10), 10)


def r4_scratch_prob(g: int, f: int, *, max_procs: int = 5) -> Fraction:
    """R4 exact post-battle scratch card (+50c) pity probability."""
    if g >= max_procs:
        return Fraction(0)
    return Fraction(min(30 * (f + 1), 100), 101)


def r4_extra_event_prob(k: int) -> Fraction:
    """R4 exact EXTRA checkpoint event trigger probability given ``k`` battles since last extra."""
    return Fraction(min(30 * k, 100), 101)


def r4_shop_shelf_counts(
    shop_ordinal: int,
    rng: random.Random,
    *,
    initial: bool = False,
) -> tuple[int, int, frozenset[int], frozenset[int]]:
    """R4 exact shop shelf composition: ``(n_general_drinks, n_main_drinks, discounted_set, half_set)``."""
    u, _ = rng.sample(range(10), 2)
    y = int(u < 6)
    p_x = 65 - 5 * y
    x = min(2, sum(1 for _ in range(4) if rng.randrange(100) < p_x))
    b = int(shop_ordinal == 1)
    ng = 2 - b + x
    nm = b + y
    middle_initial = initial and shop_ordinal in (2, 3)
    h_num, h_den = (3, 4) if middle_initial else (7, 10)
    half_n = min(2, sum(1 for _ in range(3) if rng.randrange(h_den) < h_num))
    discounted = rng.sample(range(8), 4)
    half = frozenset(rng.sample(discounted, half_n))
    return ng, nm, frozenset(discounted), half


def r4_sample_note_allocation(rng: random.Random) -> tuple[int, int | None, int | None, frozenset[int]]:
    """Sample exact NoteStateSpace v5/r3 bonus budget ``T`` and extra battle floors."""
    total = R4_BONUS_BUDGET_SUPPORT[rng.randrange(len(R4_BONUS_BUDGET_SUPPORT))]
    early = R4_EARLY_NOTE_FLOORS[_weighted_int(rng, R4_EARLY_NOTE_WEIGHTS)] if total == 4 else None
    middle = R4_MIDDLE_NOTE_FLOORS[_weighted_int(rng, R4_MIDDLE_NOTE_WEIGHTS)] if total >= 3 else None
    i1 = _weighted_int(rng, R4_LATE_NOTE_WEIGHTS)
    rem_idx = [i for i in range(len(R4_LATE_NOTE_FLOORS)) if i != i1]
    rem_w = [R4_LATE_NOTE_WEIGHTS[i] for i in rem_idx]
    i2 = rem_idx[_weighted_int(rng, rem_w)]
    late = frozenset((R4_LATE_NOTE_FLOORS[i1], R4_LATE_NOTE_FLOORS[i2]))
    return total, early, middle, late


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        elif v is not None:
            merged[k] = copy.deepcopy(v)
    return merged


def load_calibration_profile(profile_path: str | Path | None = None) -> dict[str, Any]:
    """Load ``sim/calibration_profile.json`` if present, merged cleanly over built-in defaults."""
    target = Path(__file__).resolve().parent / "calibration_profile.json" if profile_path is None else Path(profile_path)
    if target.exists():
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                merged = _deep_merge(DEFAULT_CALIBRATION_PROFILE, raw)
                merged["_loaded_from"] = str(target.name)
                return merged
        except Exception:
            pass
    fallback = copy.deepcopy(DEFAULT_CALIBRATION_PROFILE)
    fallback["_loaded_from"] = "builtin_defaults"
    return fallback


def _extract_numeric(obj: Any, default: float) -> float:
    if isinstance(obj, (int, float)) and not isinstance(obj, bool):
        return float(obj)
    if isinstance(obj, dict):
        for key in ("value", "mean", "p50", "rate", "prob"):
            val = obj.get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return float(val)
    return float(default)


@dataclass
class SimRunResult:
    seed: int
    preset_code: str
    completed: bool
    aborted_stage: str  # "" | "f2_650" | "f5_no650" | "f12_checkpoint"
    abort_reason: str
    gamble_650_triggered: bool
    gamble_650_won: bool
    f12_passed: bool | None

    # Economy & note snapshots by checkpoint
    f5_coins: int | None
    f12_coins: int | None
    f19_coins: int | None
    f20_coins: int | None
    coins_end: int
    f12_core_notes: int | None
    final_notes_total: int
    final_core_notes: int

    # Potential & graduation metrics
    team_exp_draws: int
    total_pot_draws: int
    pot_refreshes: int
    shop_refreshes: int
    drinks_bought: int
    total_enhances: int
    enhance_plus2_procs: int
    plus3_used: int
    plus3_offered_after_cap: int
    cap_violation_offers: int
    padding_events: int
    final_grabs: int
    pink_cores_owned: int
    regular_pot_levels: int

    # Raw & Edited build evaluation
    main_opened: int
    main_maxed: int
    team_unopened: int
    team_gap_raw: int
    team_gap_edited: int
    pot_edit_points_used: int
    core_grad_native: bool
    core_grad_edited: bool

    raw_harmony_sum: int
    edited_harmony_sum: int
    note_edit_moved: int

    raw_score: int
    edited_score: int
    raw_rank_lv: int
    edited_rank_lv: int
    lv25_7080: bool
    rainbow_9000: bool
    raw_dps_proxy: float
    edited_dps_proxy: float

    elapsed_sec: float
    owned_levels: dict[str, int] = field(default_factory=dict)
    final_note_counts: dict[str, int] = field(default_factory=dict)
    edited_owned_levels: dict[str, int] = field(default_factory=dict)
    edited_note_counts: dict[str, int] = field(default_factory=dict)
    optional_levels_edited: int = 0
    high_harmony_levels_edited: int = 0
    edited_ceiling_dps: float = 0.0


def solve_optimal_potential_edit(
    team: SimTeamSpec,
    owned_levels: dict[tuple[str, str], int],
    max_points: int = 5,
) -> tuple[dict[tuple[str, str], int], int, dict[str, Any]]:
    """Optimal 5-point cross-trekker ``臻藏之酿`` solver (min Lv.1, cannot unlock Lv.0).

    Stage A transfers surplus levels (``lv - 1``) from non-core donors (draining 0-loss
    ``lv1_must_have`` surplus first, then off-preset cards, then lowest-weight optionals)
    into opened unmaxed ``lv6_cores`` (``1 <= lv < 6``) in descending DPS weight order.
    Stage B uses any remaining edit budget to transfer surplus from strictly lower-value
    donors (e.g. ``lv1_must_have`` ``Lv.2+`` or off-preset cards) into opened unmaxed
    high-priority preset ``optionals`` (``1 <= lv < 6``).
    """
    edited = dict(owned_levels)

    target_lv6_keys: set[tuple[str, str]] = set()
    target_must1_keys: set[tuple[str, str]] = set()
    weight_map: dict[tuple[str, str], float] = {}
    opt_weight_map: dict[tuple[str, str], float] = {}
    for tk in team.trekkers:
        for nm in tk.lv6_cores:
            key = (tk.name, nm)
            target_lv6_keys.add(key)
            weight_map[key] = tk.dps_weights.get(nm, 1.0)
        for nm in tk.lv1_must_have:
            key = (tk.name, nm)
            target_must1_keys.add(key)
            weight_map[key] = tk.dps_weights.get(nm, 0.9)
        for nm, mark_lv in tk.optionals:
            key = (tk.name, nm)
            opt_weight_map[key] = tk.opt_weights.get(nm, 0.22 + 0.08 * int(mark_lv))

    def _donor_marginal_loss(key: tuple[str, str]) -> float:
        if key in target_must1_keys:
            return 0.0  # Lv.1+♥ above Lv.1 is a pure 0-loss donor
        if key in opt_weight_map:
            return opt_weight_map[key]
        return 0.05  # Off-preset non-forbidden junk card

    donors: list[tuple[float, tuple[str, str], int]] = []
    for key, lv in edited.items():
        if key in target_lv6_keys:
            continue
        if any(bad in key[1] for bad in team.forbidden):
            continue
        if lv > 1:
            donors.append((_donor_marginal_loss(key), key, min(6, lv) - 1))
    donors.sort(key=lambda row: (row[0], row[1]))
    total_surplus = sum(s for _, _, s in donors)

    recipients: list[tuple[float, tuple[str, str], int]] = []
    unopened_lv6 = 0
    unopened_must1 = 0
    raw_gap = 0
    for tk in team.trekkers:
        for nm in tk.lv6_cores:
            key = (tk.name, nm)
            lv = min(6, max(0, edited.get(key, 0)))
            raw_gap += 6 - lv
            if lv == 0:
                unopened_lv6 += 1
            elif lv < 6:
                recipients.append((-weight_map.get(key, 1.0), key, 6 - lv))
        for nm in tk.lv1_must_have:
            key = (tk.name, nm)
            lv = edited.get(key, 0)
            if lv <= 0:
                unopened_must1 += 1
                raw_gap += 1

    recipients.sort(key=lambda row: (row[0], row[1]))
    open_gap = sum(g for _, _, g in recipients)
    used_core = min(max_points, total_surplus, open_gap)

    rem_out = used_core
    for _, key, avail in donors:
        if rem_out <= 0:
            break
        take = min(rem_out, avail)
        edited[key] -= take
        rem_out -= take

    rem_in = used_core
    for _, key, need in recipients:
        if rem_in <= 0:
            break
        add = min(rem_in, need)
        edited[key] = min(6, edited.get(key, 0) + add)
        rem_in -= add

    # Stage B: Transfer leftover edit budget from strictly lower-value donors into unmaxed preset optionals
    rem_budget = max_points - used_core
    used_opt = 0
    while rem_budget > 0:
        cand_donors = [
            (_donor_marginal_loss(k), k)
            for k, lv in edited.items()
            if lv > 1 and k not in target_lv6_keys and not any(bad in k[1] for bad in team.forbidden)
        ]
        cand_recips = [
            (w, k)
            for k, w in opt_weight_map.items()
            if 1 <= edited.get(k, 0) < 6
        ]
        if not cand_donors or not cand_recips:
            break
        cand_donors.sort(key=lambda row: (row[0], row[1]))
        cand_recips.sort(key=lambda row: (-row[0], row[1]))
        d_loss, d_key = cand_donors[0]
        r_gain, r_key = cand_recips[0]
        if d_key == r_key or r_gain <= d_loss + 1e-6:
            break
        move = min(rem_budget, min(6, edited[d_key]) - 1, 6 - edited[r_key])
        if move <= 0:
            break
        edited[d_key] -= move
        edited[r_key] += move
        rem_budget -= move
        used_opt += move

    used = used_core + used_opt
    main_tk = team.trekkers[0]
    main_opened = sum(1 for nm in main_tk.lv6_cores if edited.get((main_tk.name, nm), 0) >= 1)
    main_maxed = sum(1 for nm in main_tk.lv6_cores if edited.get((main_tk.name, nm), 0) >= 6)
    team_unopened = unopened_lv6 + unopened_must1
    gap_edited = raw_gap - used_core

    meta = {
        "main_opened": main_opened,
        "main_maxed": main_maxed,
        "team_unopened": team_unopened,
        "team_gap_raw": raw_gap,
        "team_gap_edited": gap_edited,
        "pot_edit_core_used": used_core,
        "pot_edit_opt_used": used_opt,
        "core_grad_native": (team_unopened == 0 and raw_gap == 0),
        "core_grad_edited": (team_unopened == 0 and gap_edited == 0),
    }
    return edited, used, meta


def _mix_seed(base_seed: int, *parts: int) -> int:
    """Fast deterministic integer seed mixer (avoids SHA-512 string seeding overhead)."""
    h = (base_seed ^ 0x9E3779B97F4A7C15) & 0xFFFFFFFFFFFFFFFF
    for p in parts:
        h = ((h ^ (p + 0x9E3779B97F4A7C15)) * 0xBF58476D1CE4E5B9) & 0xFFFFFFFFFFFFFFFF
        h ^= h >> 30
    return h


def _tag_hash(tag: str) -> int:
    """Deterministic cross-process FNV-1a 64-bit hash for stage tags."""
    h = 0xCBF29CE484222325
    for b in tag.encode("utf-8"):
        h = ((h ^ b) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h


class Tower8WorldModel:
    """R4-aligned Tower 8 offline simulation environment coupled to ProductionPolicyAdapter."""

    def __init__(
        self,
        calibration_profile: dict[str, Any] | None = None,
        adapter: ProductionPolicyAdapter | None = None,
    ) -> None:
        self.profile = load_calibration_profile() if calibration_profile is None else _deep_merge(
            DEFAULT_CALIBRATION_PROFILE, calibration_profile
        )
        self.adapter = adapter if adapter is not None else ProductionPolicyAdapter()
        self._unpack_params()

    def _unpack_params(self) -> None:
        econ = self.profile["economy"]
        notes = self.profile["notes"]
        pots = self.profile["potentials"]
        shop = self.profile["shop"]
        ev = self.profile["events"]
        tm = self.profile["timing_seconds"]

        self.start_coins = int(econ.get("start_coins", 400))
        self.scratch_card_amount = int(econ.get("scratch_card_amount", 50))
        self.scratch_card_max = int(econ.get("scratch_card_max", 5))

        self.support_disc_starting_notes = int(notes.get("support_disc_starting_notes_default", 42))
        self.surprise_note_max = int(notes.get("surprise_note_max", 4))
        self.primary_drop_bias = float(notes.get("primary_drop_bias", 0.80))
        # NoteStateSpace v5/r3 uses 4/5 preferred Polya urn for both battle (B) and event_random (E).
        # Shop shelf note types default to uniform over active drop pool D (joint/runtime.py).
        self.shop_note_uniform = bool(notes.get("shop_note_uniform_drop_pool", True))
        self.event_notes_polya_r4 = bool(notes.get("use_r4_event_note_polya", True))

        self.global_plus3_cap = int(pots.get("global_plus3_cap", 10))
        self.enhance_plus2_total = int(pots.get("enhance_plus2_total", 5))
        kc = pots.get("kind_cap") or {}
        self.kind_caps = (
            int(kc.get("main", 6)),
            int(kc.get("assist1", 5)),
            int(kc.get("assist2", 5)),
        )
        self.pot_refresh_cost = int(pots.get("refresh_cost", 40))

        self.shop_slot_count = int(shop.get("slot_count", 8))
        self.global_shop_refresh_limit = int(shop.get("global_refresh_limit", 2))
        self.shop_refresh_cost_regular = int(shop.get("refresh_cost", 100))
        self.shop_refresh_cost_final = int(shop.get("final_refresh_cost", self.shop_refresh_cost_regular))
        ladder = shop.get("enhance_cost_ladder") or [0, *R4_ENHANCE_PRICES]
        # Separate run-wide free enhance (0c) and per-shop paid prices (60..740)
        self.free_enhance_enabled = bool(ladder and int(ladder[0]) == 0)
        paid = tuple(int(x) for x in ladder if int(x) > 0)
        self.enhance_paid_prices = paid if paid else R4_ENHANCE_PRICES
        self.note_pack_5_ratio = float(_extract_numeric(shop.get("note_pack_5_ratio", 0.7694), 0.7694))

        # Event 105: exact R4 3-tier pity [200/389, 140/389, 49/389] x [0.30, 0.65, 1.00] = 200/389,
        # honoring custom profile overrides with the n >= 15 empirical guard when supplied.
        tiers_raw = ev.get("event_105_tiers")
        if isinstance(tiers_raw, dict) and tiers_raw:
            self.event_105_tier_shares: list[float] = []
            self.event_105_tier_probs: list[float] = []
            self.event_105_tier_adv_pct: list[int] = []
            for tkey, def_share, def_prob in (
                ("30pct", float(R4_EVENT_105_TIER_SHARES[0]), 0.30),
                ("65pct", float(R4_EVENT_105_TIER_SHARES[1]), 0.65),
                ("100pct", float(R4_EVENT_105_TIER_SHARES[2]), 1.00),
            ):
                row = tiers_raw.get(tkey)
                if isinstance(row, dict):
                    self.event_105_tier_shares.append(max(0.001, float(row.get("tier_share", def_share))))
                    emp_r = row.get("empirical_win_rate")
                    emp_n = int(row.get("n", 0) or 0)
                    adv_p = float(row.get("advertised_prob", def_prob))
                    win_p = float(emp_r) if (isinstance(emp_r, (int, float)) and emp_n >= 15) else adv_p
                    self.event_105_tier_probs.append(max(0.0, min(1.0, win_p)))
                    self.event_105_tier_adv_pct.append(int(round(adv_p * 100)))
        else:
            self.event_105_tier_shares = [float(x) for x in R4_EVENT_105_TIER_SHARES]
            self.event_105_tier_probs = list(R4_EVENT_105_TIER_PROBS)
            self.event_105_tier_adv_pct = list(R4_EVENT_105_TIER_ADV_PCT)

        # R4 exact ordinary event weights (non-105)
        self.r4_event_pool: tuple[tuple[int, int], ...] = tuple(
            (eid, w) for eid, w in sorted(R4_EVENT_WEIGHTS.items()) if w > 0
        )

        self.timing = {
            "f2_650_abort_sec": float(_extract_numeric(tm.get("f2_650_abort_sec", 43.6), 43.6)),
            "f5_no650_abort_sec": float(_extract_numeric(tm.get("f5_no650_abort_sec", 50.4), 50.4)),
            "f12_abort_sec": float(_extract_numeric(tm.get("f12_abort_sec", 170.4), 170.4)),
            "full_clear_sec": float(_extract_numeric(tm.get("full_clear_sec", 431.2), 431.2)),
            "per_pot_refresh_sec": float(_extract_numeric(tm.get("per_pot_refresh_sec", 2.2), 2.2)),
            "per_shop_refresh_sec": float(_extract_numeric(tm.get("per_shop_refresh_sec", 3.0), 3.0)),
            "per_enhance_sec": float(_extract_numeric(tm.get("per_enhance_sec", 1.8), 1.8)),
        }

    def _polya_draw_note(
        self,
        rng: random.Random,
        active: tuple[str, ...],
        preferred: tuple[str, ...],
        complement: tuple[str, ...],
        urn_counts: dict[str, int],
    ) -> str:
        """NoteStateSpace v5/r3 exact 4/5 preferred + Polya urn (alpha=7) note draw."""
        if preferred and complement:
            pool = preferred if rng.randrange(5) < 4 else complement
        else:
            pool = active
        weights = [R4_NOTE_POLYA_ALPHA + urn_counts.get(m, 0) for m in pool]
        chosen = pool[_weighted_int(rng, weights)]
        urn_counts[chosen] = urn_counts.get(chosen, 0) + 1
        return chosen

    def _pick_shop_note_id(
        self,
        rng: random.Random,
        team: SimTeamSpec,
        preferred: tuple[str, ...],
        complement: tuple[str, ...],
    ) -> str:
        active = team.active_melody_pool
        if self.shop_note_uniform or not preferred or not complement:
            return active[rng.randrange(len(active))]
        if rng.randrange(5) < 4:
            weights = [max(1, team.core_note_freq.get(m, 1)) for m in preferred]
            return preferred[_weighted_int(rng, weights)]
        return complement[rng.randrange(len(complement))]

    def _remove_random_notes(self, rng: random.Random, note_counts: dict[str, int], count: int) -> None:
        for _ in range(max(0, int(count))):
            avail = [k for k, v in note_counts.items() if v > 0]
            if not avail:
                return
            weights = [note_counts[k] for k in avail]
            mid = avail[_weighted_int(rng, weights)]
            note_counts[mid] -= 1

    def _generate_shop_page(
        self,
        rng: random.Random,
        team: SimTeamSpec,
        preferred: tuple[str, ...],
        complement: tuple[str, ...],
        *,
        shop_ordinal: int,
        initial: bool,
    ) -> list[dict[str, Any]]:
        """R4 exact ``_shelf`` drink stock + discount rules + note packs on remaining slots."""
        ng, nm, discount_set, half_set = r4_shop_shelf_counts(shop_ordinal, rng, initial=initial)
        n_drinks = min(self.shop_slot_count, ng + nm)

        items: list[dict[str, Any]] = []
        for idx in range(self.shop_slot_count):
            if idx in half_set:
                disc_idx = 0
                disc = 0.5
            elif idx in discount_set:
                disc_idx = 1
                disc = 0.8
            else:
                disc_idx = 2
                disc = 1.0

            if idx < n_drinks:
                is_spec = idx >= ng
                items.append({
                    "grid_num": idx + 1,
                    "internal_name": "potential_drink",
                    "quantity": 1,
                    "price": R4_DRINK_PRICES[disc_idx],
                    "display_name": "潜能特饮",
                    "trekker_specified": is_spec,
                })
            else:
                mid = self._pick_shop_note_id(rng, team, preferred, complement)
                if rng.random() < self.note_pack_5_ratio:
                    qty, std_price = 5, 90
                else:
                    qty, std_price = 15, 400
                price = int(round(std_price * disc))
                items.append({
                    "grid_num": idx + 1,
                    "internal_name": mid,
                    "quantity": qty,
                    "price": price,
                    "display_name": MELODY_CN_MAP.get(mid, mid),
                    "trekker_specified": False,
                })
        return items

    def simulate_run(
        self,
        team: SimTeamSpec,
        seed: int,
        overrides: PolicyOverrides | None = None,
    ) -> SimRunResult:
        """Simulate one complete 1F–20F Tower 8 run deterministically for ``seed``."""
        with self.adapter.simulation_scope():
            return self._simulate_run_impl(team, seed, overrides=overrides)

    def _simulate_run_impl(
        self,
        team: SimTeamSpec,
        seed: int,
        overrides: PolicyOverrides | None = None,
    ) -> SimRunResult:
        ov = overrides if overrides is not None else PolicyOverrides()
        rng_init = random.Random(_mix_seed(seed, 1))

        active_pool = team.active_melody_pool
        preferred_notes = tuple(m for m in team.core_note_ids if m in active_pool)
        preferred_set = frozenset(preferred_notes)
        complement_notes = tuple(m for m in active_pool if m not in preferred_set)

        # Initialize support-disc supply notes (exact Phase-8 assist_notes when 59B assist_disc_ids present, else ~42)
        note_counts: dict[str, int] = {m: 0 for m in active_pool}
        base_start_sum = sum(team.starting_notes.values())
        if team.assist_disc_ids:
            scale_start = 1.0
        else:
            scale_start = (self.support_disc_starting_notes / base_start_sum) if base_start_sum > 0 else 1.0
        for mid, cnt in team.starting_notes.items():
            if cnt > 0:
                note_counts[mid] = min(99, note_counts.get(mid, 0) + int(round(cnt * scale_start)))

        # NoteStateSpace v5/r3 latent allocation & Polya urn counters
        _note_T, early_extra_floor, middle_extra_floor, late_extra_floors = r4_sample_note_allocation(rng_init)
        urn_B: dict[str, int] = {m: 0 for m in active_pool}
        urn_E: dict[str, int] = {m: 0 for m in active_pool}
        surprise_used = 0
        surprise_failures = 0
        boss_need_recovery = False

        def apply_battle_note_packages(rng_n: random.Random, packages: int) -> None:
            nonlocal surprise_used, surprise_failures
            for _ in range(packages):
                mid = self._polya_draw_note(rng_n, active_pool, preferred_notes, complement_notes, urn_B)
                amt = R4_BATTLE_NOTE_UNIT
                if surprise_used < self.surprise_note_max:
                    p_num = min(surprise_failures + 1, 5)
                    if rng_n.randrange(5) < p_num:
                        amt = 3 * R4_BATTLE_NOTE_UNIT  # 3 + 6 = 9
                        surprise_used += 1
                        surprise_failures = 0
                    else:
                        surprise_failures += 1
                note_counts[mid] = min(99, note_counts.get(mid, 0) + amt)

        def apply_event_random_notes(rng_n: random.Random, count: int) -> None:
            for _ in range(max(0, int(count))):
                if self.event_notes_polya_r4:
                    mid = self._polya_draw_note(rng_n, active_pool, preferred_notes, complement_notes, urn_E)
                else:
                    mid = active_pool[rng_n.randrange(len(active_pool))]
                note_counts[mid] = min(99, note_counts.get(mid, 0) + 1)

        # Opening 3-note package (GrowthNode 10102) enters battle stream B with surprise pity
        apply_battle_note_packages(rng_init, 1)

        self.adapter.start_run(team, ov, starting_notes=note_counts, ocr_seed=seed * 131 + 17)

        # Core R4 public/latent run state
        coins = self.start_coins
        scratch_g = 0
        scratch_f = 0
        extra_k = 0
        seen_events: set[int] = set()
        pot_P = False
        pot_Q = False
        plus3_used = 0
        enh_g = 0
        enh_f = 0
        free_enhance_avail = self.free_enhance_enabled
        global_shop_refreshes = self.global_shop_refresh_limit

        # Run diagnostics & invariants
        plus3_offered_after_cap = 0
        cap_violation_offers = 0
        padding_events = 0
        enh_serial = 0
        enh_plus2_procs = 0
        team_exp_draws = 0
        core_grants_done = 0
        total_pot_draws = 0
        pot_refreshes = 0
        shop_refreshes = 0
        drinks_bought = 0
        gamble_650_triggered = False
        gamble_650_won = False
        f12_passed: bool | None = None
        f5_coins: int | None = None
        f12_coins: int | None = None
        f19_coins: int | None = None
        f20_coins: int | None = None
        f12_core_notes: int | None = None

        pools = [list(tk.all_normals) for tk in team.trekkers]
        rare_pools = [
            [nm for nm in tk.all_normals if nm in tk.rare_normals]
            for tk in team.trekkers
        ]
        common_pools = [
            [nm for nm in tk.all_normals if nm not in tk.rare_normals]
            for tk in team.trekkers
        ]
        tk_names = [tk.name for tk in team.trekkers]
        caps = self.kind_caps

        # Deterministic pink core grant sequence for the 6 CORE route nodes (F1, F6, F8, F10, F13, F15)
        core_grant_order: list[tuple[int, int]] = [(0, 0), (1, 0), (2, 0), (0, 1), (1, 1), (2, 1)]

        def get_owned_by_slot() -> list[dict[str, int]]:
            out: list[dict[str, int]] = [{}, {}, {}]
            for p in self.adapter.pot_state.owned_potentials:
                if p.core or p.level <= 0:
                    continue
                si = p.trekker.index if (p.trekker and 0 <= p.trekker.index < 3) else (
                    tk_names.index(p.trekker.name) if (p.trekker and p.trekker.name in tk_names) else 0
                )
                out[si][p.name] = max(out[si].get(p.name, 0), min(6, int(p.level)))
            return out

        def run_potential_draw(
            tag: str,
            source: str,
            *,
            reserved_coin: int | None = None,
            role_mode: str = "any",     # "any" | "main" | "bound"
            bound_role_choices: tuple[int, ...] = (1, 2),
            rarity: str = "regular",    # "regular" (101) | "common" (103) | "rare" (104)
            last_consequence: str = "",
            team_level: int = -1,
        ) -> None:
            nonlocal coins, total_pot_draws, pot_refreshes, enh_serial, enh_plus2_procs
            nonlocal enh_g, enh_f, pot_P, pot_Q, plus3_used
            nonlocal plus3_offered_after_cap, cap_violation_offers, padding_events

            if reserved_coin is None:
                reserved_coin = 180 if source == "default" else 0

            is_enhance = (source == "enhance")
            tag_h = _tag_hash(tag)
            src_h = _tag_hash(source)

            boost_enh = False
            if is_enhance:
                rng_e = random.Random(_mix_seed(seed, 2, tag_h, enh_serial))
                p_num = 0 if enh_g >= self.enhance_plus2_total else min(3 * (enh_f + 1), 10)
                boost_enh = (p_num > 0) and (rng_e.randrange(10) < p_num)
                if boost_enh:
                    enh_g += 1
                    enh_f = 0
                    enh_plus2_procs += 1
                else:
                    enh_f = 0 if enh_g >= self.enhance_plus2_total else min(enh_f + 1, 3)
                enh_serial += 1

            max_ref = 0 if is_enhance else (
                ov.max_refresh_specified_drink if source == "specified_drink" else ov.max_refresh_general
            )
            initial_coin = coins
            parsed_cache: list[dict] | None = None

            # Bind role once per page for support_random events (rerolls stay on that bound assist)
            fixed_slot: int | None = None
            if role_mode == "main":
                fixed_slot = 0
            elif role_mode == "bound":
                rng_bind = random.Random(_mix_seed(seed, 7, tag_h, src_h))
                fixed_slot = bound_role_choices[rng_bind.randrange(len(bound_role_choices))]

            for roll in range(max_ref + 1):
                rng = random.Random(_mix_seed(seed, 3, tag_h, src_h, roll))
                lv_slots = get_owned_by_slot()

                offers: list[tuple[int, str, str, int, int, str]] = []
                if is_enhance:
                    avail = [
                        (si, nm, lv)
                        for si in range(3)
                        for nm, lv in sorted(lv_slots[si].items())
                        if 1 <= lv < 6
                    ]
                    if not avail:
                        return
                    chosen_triples = rng.sample(avail, min(3, len(avail)))
                    span = 2 if boost_enh else 1
                    for si, nm, lv in chosen_triples:
                        rar = "rare" if nm in team.trekkers[si].rare_normals else "common"
                        offers.append((si, tk_names[si], nm, lv, min(6, lv + span), rar))
                else:
                    # Select role using exact R4 role weights
                    if fixed_slot is not None:
                        slot = fixed_slot
                    else:
                        r_weights = []
                        for si in (0, 1, 2):
                            s_lv = lv_slots[si]
                            has_any = any(s_lv.get(nm, 0) < 6 for nm in pools[si])
                            r_weights.append(r4_role_weight(len(s_lv), si + 1) if has_any else 0)
                        if sum(r_weights) <= 0:
                            return
                        slot = _weighted_int(rng, r_weights)

                    s_lvs = lv_slots[slot]
                    c_owned = len(s_lvs)
                    old_r = [nm for nm in rare_pools[slot] if 1 <= s_lvs.get(nm, 0) < 6]
                    old_c = [nm for nm in common_pools[slot] if 1 <= s_lvs.get(nm, 0) < 6]
                    new_r = [nm for nm in rare_pools[slot] if nm not in s_lvs]
                    new_c = [nm for nm in common_pools[slot] if nm not in s_lvs]
                    u_elig = len(old_r) + len(old_c)
                    n_unowned = len(new_r) + len(new_c)
                    total_k = min(3, u_elig + n_unowned)
                    if total_k <= 0:
                        return

                    # R4 exact ordinary_old_probability(c, role)
                    q = ordinary_old_probability(c_owned, slot + 1)
                    qn, qd = q.numerator, q.denominator
                    old_n = min(u_elig, sum(1 for _ in range(total_k) if _bern(rng, qn, qd)))
                    new_n = min(n_unowned, total_k - old_n)
                    old_n = min(u_elig, total_k - new_n)

                    at_cap = c_owned >= caps[slot]
                    if at_cap:
                        if new_n > 0 and u_elig < 3:
                            padding_events += 1
                        elif u_elig >= 3 and new_n > 0:
                            cap_violation_offers += 1

                    # R4 exact _quality_count for new & old sub-pools
                    kr = r4_quality_count(new_n, len(new_r), len(new_c), rarity, rng)
                    ko = r4_quality_count(old_n, len(old_r), len(old_c), rarity, rng)

                    picked_new_r = rng.sample(new_r, kr) if kr > 0 else []
                    picked_new_c = rng.sample(new_c, new_n - kr) if (new_n - kr) > 0 else []
                    picked_old_r = rng.sample(old_r, ko) if ko > 0 else []
                    picked_old_c = rng.sample(old_c, old_n - ko) if (old_n - ko) > 0 else []

                    # R4 exact (P, Q, h) 2-bit Markov chain for new card grades (0->1 / 0->2 / 0->3)
                    for nm, rar in [(x, "rare") for x in picked_new_r] + [(x, "common") for x in picked_new_c]:
                        if not pot_P and rng.randrange(100) < 49:
                            grade = 1
                            pot_P = True
                        elif plus3_used >= self.global_plus3_cap:
                            grade = 2
                            pot_P = False
                            pot_Q = False
                        elif pot_Q:
                            grade = 3
                            pot_P = False
                            pot_Q = False
                        elif rng.randrange(3) == 0:
                            grade = 2
                            pot_P = False
                            pot_Q = True
                        else:
                            grade = 3
                            pot_P = False
                            pot_Q = False
                        if plus3_used >= self.global_plus3_cap and grade >= 3:
                            plus3_offered_after_cap += 1
                        offers.append((slot, tk_names[slot], nm, 0, grade, rar))
                    if plus3_used >= self.global_plus3_cap:
                        pot_Q = False

                    # R4 exact non-enhance upgrades: strictly +1 level
                    for nm, rar in [(x, "rare") for x in picked_old_r] + [(x, "common") for x in picked_old_c]:
                        ol = s_lvs[nm]
                        offers.append((slot, tk_names[slot], nm, ol, min(6, ol + 1), rar))

                pick_idx, status, parsed_cache = self.adapter.choose_potential_screen(
                    offers,
                    source=source,
                    coins=coins,
                    initial_coin=initial_coin,
                    refresh_count=roll,
                    refresh_cost=self.pot_refresh_cost,
                    reserved_coin=reserved_coin,
                    is_core=False,
                    last_consequence=last_consequence,
                    team_level=team_level,
                    parsed_cache=parsed_cache,
                )
                if pick_idx is None and status == "refresh":
                    coins -= self.pot_refresh_cost
                    pot_refreshes += 1
                    continue

                if pick_idx is not None and 0 <= pick_idx < len(offers):
                    _, _, _, ol, nl, _ = offers[pick_idx]
                    if not is_enhance and ol == 0 and nl >= 3:
                        plus3_used += 1
                        if plus3_used >= self.global_plus3_cap:
                            pot_Q = False
                    total_pot_draws += 1
                return

        non_elem_melodies = (
            "melody_of_pummel",
            "melody_of_luck",
            "melody_of_burst",
            "melody_of_stamina",
            "melody_of_focus",
            "melody_of_skill",
            "melody_of_ultimate",
        )

        def run_event(event_tag: str, floor_no: int) -> bool:
            """Execute R4 ``_event_draw`` + exact 28-event outcome kernels. Returns False if 650 lost & aborted."""
            nonlocal coins, gamble_650_triggered, gamble_650_won
            rng_ev = random.Random(_mix_seed(seed, 4, _tag_hash(event_tag)))

            # Exact R4 _event_draw: floor < 5 and 105 not seen -> 2/3 Event 105; else unseen weighted by R4_EVENT_WEIGHTS
            if floor_no < 5 and 105 not in seen_events and rng_ev.randrange(3) < 2:
                eid = 105
            else:
                elig = [
                    (e_id, w)
                    for e_id, w in self.r4_event_pool
                    if (e_id not in seen_events or e_id in R4_REPEATABLE_EVENTS)
                ]
                eid = elig[_weighted_int(rng_ev, [w for _, w in elig])][0]

            if eid not in R4_REPEATABLE_EVENTS:
                seen_events.add(eid)

            if eid == 105:
                tier_idx = rng_ev.choices(range(len(self.event_105_tier_shares)), weights=self.event_105_tier_shares)[0]
                tier_win_p = self.event_105_tier_probs[tier_idx]
                adv_pct = self.event_105_tier_adv_pct[tier_idx]
                choices_spec = [
                    ("赌650", f"{adv_pct}%概率获得650辉光币，{100 - adv_pct}%失去200辉光币"),
                    ("赌200", "50%概率获得200辉光币，50%失去100辉光币"),
                    ("拿30币", "获得30辉光币"),
                ]
                idx = self.adapter.choose_event_choice("赌辉光币", choices_spec, coins, note_counts)
                gamble_650_triggered = True
                coins_before = coins
                if idx == 0:
                    if rng_ev.random() < tier_win_p:
                        coins += 650
                    else:
                        coins = max(0, coins - 200)
                elif idx == 1:
                    if rng_ev.randrange(2) == 0:
                        coins += 200
                    else:
                        coins = max(0, coins - 100)
                else:
                    coins += 30
                won, should_abort, _ = self.adapter.evaluate_650(coins_before, coins)
                gamble_650_won = bool(won)
                return not should_abort

            if eid == 101:
                choices_spec = [
                    ("100币买普通潜能", "消耗100辉光币，获得1个普通潜能"),
                    ("120币买潜能", "消耗120辉光币，获得1个潜能"),
                    ("拿30币", "获得30辉光币"),
                ]
                idx = self.adapter.choose_event_choice("101", choices_spec, coins, note_counts)
                if idx == 0 and coins >= 100:
                    coins -= 100
                    run_potential_draw(f"{event_tag}_e101", "default", reserved_coin=180, last_consequence=choices_spec[0][1], rarity="common")
                elif idx == 1 and coins >= 120:
                    coins -= 120
                    run_potential_draw(f"{event_tag}_e101", "default", reserved_coin=180, last_consequence=choices_spec[1][1], rarity="regular")
                else:
                    coins += 30
                return True

            if eid == 102:
                choices_spec = [
                    ("援护潜能", "消耗120辉光币，获得1个援护潜能"),
                    ("主控潜能", "消耗160辉光币，获得1个主控潜能"),
                    ("稀有潜能", "消耗200辉光币，获得1个稀有潜能"),
                    ("拿30币", "获得30辉光币"),
                ]
                idx = self.adapter.choose_event_choice("102", choices_spec, coins, note_counts)
                if idx == 0 and coins >= 120:
                    coins -= 120
                    run_potential_draw(f"{event_tag}_e102", "default", reserved_coin=180, role_mode="bound", last_consequence=choices_spec[0][1], rarity="regular")
                elif idx == 1 and coins >= 160:
                    coins -= 160
                    run_potential_draw(f"{event_tag}_e102", "default", reserved_coin=180, role_mode="main", last_consequence=choices_spec[1][1], rarity="regular")
                elif idx == 2 and coins >= 200:
                    coins -= 200
                    run_potential_draw(f"{event_tag}_e102", "default", reserved_coin=180, last_consequence=choices_spec[2][1], rarity="rare")
                else:
                    coins += 30
                return True

            if eid == 103:
                choices_spec = [
                    ("5音符换150币", "消耗5个随机音符，获得150辉光币"),
                    ("拿30币", "获得30辉光币"),
                ]
                idx = self.adapter.choose_event_choice("103", choices_spec, coins, note_counts)
                if idx == 0 and sum(note_counts.values()) >= 5:
                    self._remove_random_notes(rng_ev, note_counts, 5)
                    coins += 150
                else:
                    coins += 30
                return True

            if eid == 104:
                choices_spec = [
                    ("200币买稀有", "消耗200辉光币，获得1个稀有潜能"),
                    ("10音符换稀有", "消耗10个随机音符，获得1个稀有潜能"),
                    ("拿30币", "获得30辉光币"),
                ]
                idx = self.adapter.choose_event_choice("104", choices_spec, coins, note_counts)
                if idx == 0 and coins >= 200:
                    coins -= 200
                    run_potential_draw(f"{event_tag}_e104", "default", reserved_coin=180, last_consequence=choices_spec[0][1], rarity="rare")
                elif idx == 1 and sum(note_counts.values()) >= 10:
                    self._remove_random_notes(rng_ev, note_counts, 10)
                    run_potential_draw(f"{event_tag}_e104", "default", reserved_coin=180, last_consequence=choices_spec[1][1], rarity="rare")
                else:
                    coins += 30
                return True

            if eid == 106:
                choices_spec = [
                    ("20血赌稀有", "消耗20%最大生命，50%概率获得1个稀有潜能"),
                    ("40血稳普通", "消耗40%最大生命，获得1个普通潜能"),
                    ("拿30币", "获得30辉光币"),
                ]
                idx = self.adapter.choose_event_choice("106", choices_spec, coins, note_counts)
                if idx == 0:
                    if rng_ev.randrange(2) == 0:
                        run_potential_draw(f"{event_tag}_e106", "default", reserved_coin=180, last_consequence="获得1个稀有潜能", rarity="rare")
                elif idx == 1:
                    run_potential_draw(f"{event_tag}_e106", "default", reserved_coin=180, last_consequence=choices_spec[1][1], rarity="common")
                else:
                    coins += 30
                return True

            if eid == 107:
                # 3 visible options: 2 sampled non-elemental +5 + 10708 (+5 random)
                m1, m2 = rng_ev.sample(non_elem_melodies, 2)
                choices_spec = [
                    ("音符1", f"获得5个{MELODY_CN_MAP[m1]}"),
                    ("音符2", f"获得5个{MELODY_CN_MAP[m2]}"),
                    ("随机音符", "获得5个随机音符"),
                ]
                idx = self.adapter.choose_event_choice("107", choices_spec, coins, note_counts)
                if idx == 0:
                    note_counts[m1] = min(99, note_counts.get(m1, 0) + 5)
                elif idx == 1:
                    note_counts[m2] = min(99, note_counts.get(m2, 0) + 5)
                else:
                    apply_event_random_notes(rng_ev, 5)
                return True

            if eid == 108:
                # event_rules.json: 4 visible options: 2 sampled non-elemental (-140c +10) + 10808 (-90c +10 rand) + 10809 (+30c)
                m1, m2 = rng_ev.sample(non_elem_melodies, 2)
                choices_spec = [
                    ("140买10指定1", f"消耗140辉光币，获得10个{MELODY_CN_MAP[m1]}"),
                    ("140买10指定2", f"消耗140辉光币，获得10个{MELODY_CN_MAP[m2]}"),
                    ("90买10随机", "消耗90辉光币，获得10个随机音符"),
                    ("拿30币", "获得30辉光币"),
                ]
                idx = self.adapter.choose_event_choice("108", choices_spec, coins, note_counts)
                if idx == 0 and coins >= 140:
                    coins -= 140
                    note_counts[m1] = min(99, note_counts.get(m1, 0) + 10)
                elif idx == 1 and coins >= 140:
                    coins -= 140
                    note_counts[m2] = min(99, note_counts.get(m2, 0) + 10)
                elif idx == 2 and coins >= 90:
                    coins -= 90
                    apply_event_random_notes(rng_ev, 10)
                else:
                    coins += 30
                return True

            if eid in (109, 110):
                buy_cost = 120 if eid == 109 else 160
                alt_coin = 100 if eid == 109 else 120
                gamble_rar = "common" if eid == 109 else "rare"
                buy_rar = "regular" if eid == 109 else "rare"
                choices_spec = [
                    ("花币买潜能", f"消耗{buy_cost}辉光币，获得1个{'潜能' if eid == 109 else '稀有潜能'}"),
                    ("免费赌潜能", f"50%获得{alt_coin}辉光币，50%概率获得1个潜能"),
                ]
                idx = self.adapter.choose_event_choice(f"e{eid}", choices_spec, coins, note_counts)
                if idx == 0 and coins >= buy_cost:
                    coins -= buy_cost
                    run_potential_draw(f"{event_tag}_e{eid}", "default", reserved_coin=180, last_consequence=choices_spec[0][1], rarity=buy_rar)
                else:
                    if rng_ev.randrange(2) == 0:
                        run_potential_draw(f"{event_tag}_e{eid}", "default", reserved_coin=180, last_consequence="获得1个潜能", rarity=gamble_rar)
                    else:
                        coins += alt_coin
                return True

            if eid in (111, 112, 113, 123):
                if eid == 113:
                    choices_spec = [
                        ("50血换稀有", "消耗50%最大生命，获得1个稀有潜能"),
                        ("30血换潜能", "消耗30%最大生命，获得1个潜能"),
                        ("恢复", "恢复20%最大生命"),
                    ]
                    idx = self.adapter.choose_event_choice("113", choices_spec, coins, note_counts)
                    if idx == 0:
                        run_potential_draw(f"{event_tag}_e113", "default", reserved_coin=180, last_consequence=choices_spec[0][1], rarity="rare")
                    elif idx == 1:
                        run_potential_draw(f"{event_tag}_e113", "default", reserved_coin=180, last_consequence=choices_spec[1][1], rarity="regular")
                    return True
                rar = "common" if eid == 111 else "regular"
                cons = "消耗20%最大生命，获得1个普通潜能" if eid == 111 else "消耗30%最大生命，获得1个潜能"
                heal_cons = "消耗50辉光币，恢复20%最大生命" if eid == 123 else "恢复20%最大生命"
                choices_spec = [("扣血换潜能", cons), ("恢复生命", heal_cons)]
                idx = self.adapter.choose_event_choice(f"e{eid}", choices_spec, coins, note_counts)
                if idx == 0:
                    run_potential_draw(f"{event_tag}_e{eid}", "default", reserved_coin=180, last_consequence=cons, rarity=rar)
                elif eid == 123 and coins >= 50:
                    coins -= 50
                return True

            if eid == 114:
                self.adapter.choose_event_choice("114", [("12点", "正确回答，获得10个随机音符")], coins, note_counts)
                apply_event_random_notes(rng_ev, 10)
                return True

            if eid in (115, 116):
                rar = "rare" if eid == 116 else "regular"
                cons = "正确回答，获得1个稀有潜能" if eid == 116 else "正确回答，获得1个潜能"
                self.adapter.choose_event_choice(f"e{eid}", [("12点", cons)], coins, note_counts)
                run_potential_draw(f"{event_tag}_e{eid}", "default", reserved_coin=180, last_consequence=cons, rarity=rar)
                return True

            if eid == 117:
                # R4 exact: (1/4 +100c, 1/4 -100c, 1/2 nothing) — CN text has NO 「潜能」
                choices_spec = [("随机变化", "辉光币或生命值发生随机变化！"), ("拿30币", "获得30辉光币")]
                idx = self.adapter.choose_event_choice("117", choices_spec, coins, note_counts)
                if idx == 0:
                    outcome = rng_ev.randrange(4)
                    if outcome == 0:
                        coins += 100
                    elif outcome == 1:
                        coins = max(0, coins - 100)
                else:
                    coins += 30
                return True

            if eid == 118:
                # R4 exact: (1/3 +100c, 1/3 -100c, 1/6 nothing, 1/6 regular pot) — CN text includes 「潜能」
                choices_spec = [("随机变化", "辉光币或生命值或潜能发生随机变化！"), ("拿30币", "获得30辉光币")]
                idx = self.adapter.choose_event_choice("118", choices_spec, coins, note_counts)
                if idx == 0:
                    outcome = rng_ev.randrange(6)
                    if outcome < 2:
                        coins += 100
                    elif outcome < 4:
                        coins = max(0, coins - 100)
                    elif outcome == 5:
                        run_potential_draw(f"{event_tag}_e118", "default", reserved_coin=180, last_consequence="获得1个潜能", rarity="regular")
                else:
                    coins += 30
                return True

            if eid == 119:
                # R4 exact: (1/3 +120c, 1/3 -120c, 1/3 rare pot) — CN text includes 「潜能」
                choices_spec = [("随机变化", "辉光币或潜能发生随机变化！"), ("拿30币", "获得30辉光币")]
                idx = self.adapter.choose_event_choice("119", choices_spec, coins, note_counts)
                if idx == 0:
                    outcome = rng_ev.randrange(3)
                    if outcome == 0:
                        coins += 120
                    elif outcome == 1:
                        coins = max(0, coins - 120)
                    else:
                        run_potential_draw(f"{event_tag}_e119", "default", reserved_coin=180, last_consequence="获得1个稀有潜能", rarity="rare")
                else:
                    coins += 30
                return True

            if eid == 120:
                choices_spec = [
                    ("免费赌音符", "50%概率恢复30%生命，50%概率获得5个随机音符"),
                    ("50币买音符", "消耗50辉光币，获得5个随机音符"),
                ]
                idx = self.adapter.choose_event_choice("120", choices_spec, coins, note_counts)
                if idx == 0:
                    if rng_ev.randrange(2) == 0:
                        apply_event_random_notes(rng_ev, 5)
                elif coins >= 50:
                    coins -= 50
                    apply_event_random_notes(rng_ev, 5)
                return True

            if eid in (121, 122):
                cost = 100 if eid == 121 else 180
                rar = "regular" if eid == 121 else "rare"
                choices_spec = [
                    ("买潜能", f"消耗{cost}辉光币，获得1个{'潜能' if eid == 121 else '稀有潜能'}"),
                    ("免费赌", "50%恢复30%生命，50%概率获得1个潜能"),
                ]
                idx = self.adapter.choose_event_choice(f"e{eid}", choices_spec, coins, note_counts)
                if idx == 0 and coins >= cost:
                    coins -= cost
                    run_potential_draw(f"{event_tag}_e{eid}", "default", reserved_coin=180, last_consequence=choices_spec[0][1], rarity=rar)
                else:
                    if rng_ev.randrange(2) == 0:
                        run_potential_draw(f"{event_tag}_e{eid}", "default", reserved_coin=180, last_consequence="获得1个潜能", rarity=rar)
                return True

            if eid in (126, 127, 128):
                rar = {126: "common", 127: "regular", 128: "rare"}[eid]
                cons_pot = f"获得1个援护{'稀有' if eid == 128 else ('普通' if eid == 126 else '')}潜能"
                alt_cons = {126: "恢复20%最大生命", 127: "获得5个随机音符", 128: "获得30辉光币"}[eid]
                choices_spec = [("援护潜能", cons_pot), ("其他", alt_cons)]
                idx = self.adapter.choose_event_choice(f"e{eid}", choices_spec, coins, note_counts)
                if idx == 0:
                    run_potential_draw(f"{event_tag}_e{eid}", "default", reserved_coin=180, role_mode="bound", last_consequence=cons_pot, rarity=rar)
                elif eid == 127:
                    apply_event_random_notes(rng_ev, 5)
                elif eid == 128:
                    coins += 30
                return True

            if eid == 125:
                choices_spec = [
                    ("赌稀有", "33%获得1个稀有潜能"),
                    ("赌普通", "33%获得1个普通潜能"),
                    ("拿30币", "获得30辉光币"),
                ]
                idx = self.adapter.choose_event_choice("125", choices_spec, coins, note_counts)
                if idx == 0:
                    if rng_ev.randrange(3) == 0:
                        run_potential_draw(f"{event_tag}_e125", "default", reserved_coin=180, last_consequence="获得1个稀有潜能", rarity="rare")
                elif idx == 1:
                    if rng_ev.randrange(3) == 0:
                        run_potential_draw(f"{event_tag}_e125", "default", reserved_coin=180, last_consequence="获得1个普通潜能", rarity="common")
                else:
                    coins += 30
                return True

            # Event 124: 1/3 regular pot vs +30c
            choices_spec = [("赌潜能", "33%获得1个潜能"), ("拿30币", "获得30辉光币")]
            idx = self.adapter.choose_event_choice(f"e{eid}", choices_spec, coins, note_counts)
            if idx == 0:
                if rng_ev.randrange(3) == 0:
                    run_potential_draw(f"{event_tag}_e{eid}", "default", reserved_coin=180, last_consequence="获得1个潜能", rarity="regular")
            else:
                coins += 30
            return True

        def run_shop(visit: int, shop_type: str) -> bool:
            """Execute shop visit (F5/F12/F19/F20). Returns False if aborted."""
            nonlocal coins, global_shop_refreshes, shop_refreshes, drinks_bought
            nonlocal free_enhance_avail
            nonlocal f5_coins, f12_coins, f19_coins, f20_coins, f12_core_notes, f12_passed

            if visit == 1:
                should_abort, _ = self.adapter.check_f5_no_650_abort()
                if should_abort:
                    return False
                f5_coins = coins
            elif visit == 2:
                f12_coins = coins
                f12_core_notes = sum(note_counts.get(m, 0) for m in team.core_note_ids)
                should_abort, _, _ = self.adapter.evaluate_12f_checkpoint(coins, note_counts)
                f12_passed = not should_abort
                if should_abort:
                    return False
            elif visit == 3:
                f19_coins = coins
            elif visit == 4:
                f20_coins = coins

            # Exact R4 enhance state: run-wide freeEnhance (0c once), paidIndex resets to 0 every shop
            paid_index = 0
            refresh_cost = self.shop_refresh_cost_final if shop_type == "final" else self.shop_refresh_cost_regular
            cur_page = 0

            def _get_enh_cost() -> int:
                if free_enhance_avail:
                    return 0
                return self.enhance_paid_prices[min(paid_index, len(self.enhance_paid_prices) - 1)]

            def _load_page(page_no: int) -> list[dict[str, Any]]:
                nonlocal cur_page
                cur_page = page_no
                rng_p = random.Random(_mix_seed(seed, 5, visit, page_no))
                return self._generate_shop_page(
                    rng_p,
                    team,
                    preferred_notes,
                    complement_notes,
                    shop_ordinal=visit,
                    initial=(page_no == 1),
                )

            def _on_buy(item: Any, reserve: int) -> bool:
                nonlocal coins, drinks_bought
                price = int(item.price)
                if coins < price:
                    return False
                coins -= price
                if item.internal_name == "potential_drink":
                    drinks_bought += 1
                    src = "specified_drink" if item.trekker_specified else "drink"
                    rmode = "main" if item.trekker_specified else "any"
                    run_potential_draw(
                        f"s{visit}p{cur_page}g{item.grid_num}",
                        src,
                        reserved_coin=reserve,
                        role_mode=rmode,
                    )
                else:
                    mid = item.internal_name
                    note_counts[mid] = min(99, note_counts.get(mid, 0) + int(item.quantity))
                return True

            def _on_refresh() -> bool:
                nonlocal coins, global_shop_refreshes, shop_refreshes
                if global_shop_refreshes <= 0 or coins < refresh_cost:
                    return False
                coins -= refresh_cost
                global_shop_refreshes -= 1
                shop_refreshes += 1
                return True

            def _on_enhance() -> bool:
                nonlocal coins, paid_index, free_enhance_avail
                cost = _get_enh_cost()
                if coins < cost:
                    return False
                if not any(not p.core and 1 <= p.level < 6 for p in self.adapter.pot_state.owned_potentials):
                    return False
                coins -= cost
                if free_enhance_avail:
                    free_enhance_avail = False
                elif paid_index < len(self.enhance_paid_prices) - 1:
                    paid_index += 1
                run_potential_draw(f"s{visit}e{enh_serial}", "enhance")
                return True

            self.adapter.run_shop_visit(
                visit=visit,
                shop_type=shop_type,
                get_coins=lambda: coins,
                get_enh_cost=_get_enh_cost,
                get_refresh_remaining=lambda: global_shop_refreshes,
                refresh_cost=refresh_cost,
                note_counts=note_counts,
                load_page_items=_load_page,
                on_buy_item=_on_buy,
                on_refresh=_on_refresh,
                on_enhance=_on_enhance,
            )
            return True

        def finalize(completed: bool, aborted_stage: str, abort_reason: str) -> SimRunResult:
            owned_map, pink_cnt = self.adapter.snapshot_owned_potentials()
            edited_map, pot_edit_used, pot_meta = solve_optimal_potential_edit(team, owned_map, max_points=5)

            reg_lvs_raw = sum(owned_map.values())
            reg_lvs_edit = sum(edited_map.values())
            raw_h_sum = self.adapter.compute_harmony_sum(note_counts)
            note_plan = self.adapter.plan_note_edit(note_counts)
            edited_notes = dict(note_counts)
            for mid, delta in note_plan.changes.items():
                edited_notes[mid] = min(99, max(0, edited_notes.get(mid, 0) + int(delta)))
            edited_h_sum = int(note_plan.levels)

            raw_score = compute_build_score(note_counts, raw_h_sum, reg_lvs_raw, pink_cnt)
            edited_score = compute_build_score(edited_notes, edited_h_sum, reg_lvs_edit, pink_cnt)
            raw_rank_lv, _ = lookup_build_rank(raw_score)
            edited_rank_lv, _ = lookup_build_rank(edited_score)

            raw_dps = compute_dps_proxy(team, owned_map, pink_cnt, note_counts, raw_h_sum, raw_score)
            edited_dps = compute_dps_proxy(team, edited_map, pink_cnt, edited_notes, edited_h_sum, edited_score)
            edited_ceil_dps = compute_ceiling_dps_index(team, edited_map, pink_cnt, edited_notes, edited_score)
            opt_keys = {(tk.name, nm) for tk in team.trekkers for nm, _ in tk.optionals}
            opt_lvs_edited = sum(min(6, max(0, int(edited_map.get(k, 0)))) for k in opt_keys)
            per_h_edited = compute_harmony_levels(team, edited_notes)
            hw_seq = team.harmony_weights if len(team.harmony_weights) == len(per_h_edited) else (1,) * len(per_h_edited)
            high_h_edited = sum(lv for lv, hw in zip(per_h_edited, hw_seq) if int(hw) >= 2)

            if aborted_stage == "f2_650":
                base_sec = self.timing["f2_650_abort_sec"]
                b_pot_ref, b_shop_ref, b_enh = 1.5, 0.0, 0.0
            elif aborted_stage == "f5_no650":
                base_sec = self.timing["f5_no650_abort_sec"]
                b_pot_ref, b_shop_ref, b_enh = 5.0, 0.0, 0.0
            elif aborted_stage == "f12_checkpoint":
                base_sec = self.timing["f12_abort_sec"]
                b_pot_ref, b_shop_ref, b_enh = 16.0, 0.0, 4.0
            else:
                base_sec = self.timing["full_clear_sec"]
                b_pot_ref, b_shop_ref, b_enh = 28.0, 2.0, 13.0

            delta_sec = (
                self.timing["per_pot_refresh_sec"] * (pot_refreshes - b_pot_ref)
                + self.timing["per_shop_refresh_sec"] * (shop_refreshes - b_shop_ref)
                + self.timing["per_enhance_sec"] * (enh_serial - b_enh)
            )
            elapsed_sec = max(base_sec * 0.65, base_sec + delta_sec)

            return SimRunResult(
                seed=seed,
                preset_code=team.code,
                completed=completed,
                aborted_stage=aborted_stage,
                abort_reason=abort_reason,
                gamble_650_triggered=gamble_650_triggered,
                gamble_650_won=gamble_650_won,
                f12_passed=f12_passed,
                f5_coins=f5_coins,
                f12_coins=f12_coins,
                f19_coins=f19_coins,
                f20_coins=f20_coins,
                coins_end=coins,
                f12_core_notes=f12_core_notes,
                final_notes_total=sum(note_counts.values()),
                final_core_notes=sum(note_counts.get(m, 0) for m in team.core_note_ids),
                team_exp_draws=team_exp_draws,
                total_pot_draws=total_pot_draws,
                pot_refreshes=pot_refreshes,
                shop_refreshes=shop_refreshes,
                drinks_bought=drinks_bought,
                total_enhances=enh_serial,
                enhance_plus2_procs=enh_plus2_procs,
                plus3_used=plus3_used,
                plus3_offered_after_cap=plus3_offered_after_cap,
                cap_violation_offers=cap_violation_offers,
                padding_events=padding_events,
                final_grabs=pink_cnt + reg_lvs_raw,
                pink_cores_owned=pink_cnt,
                regular_pot_levels=reg_lvs_raw,
                main_opened=pot_meta["main_opened"],
                main_maxed=pot_meta["main_maxed"],
                team_unopened=pot_meta["team_unopened"],
                team_gap_raw=pot_meta["team_gap_raw"],
                team_gap_edited=pot_meta["team_gap_edited"],
                pot_edit_points_used=pot_edit_used,
                core_grad_native=pot_meta["core_grad_native"],
                core_grad_edited=pot_meta["core_grad_edited"],
                raw_harmony_sum=raw_h_sum,
                edited_harmony_sum=edited_h_sum,
                note_edit_moved=int(note_plan.moved),
                raw_score=raw_score,
                edited_score=edited_score,
                raw_rank_lv=raw_rank_lv,
                edited_rank_lv=edited_rank_lv,
                lv25_7080=(edited_score >= LV25_CLIFF_SCORE),
                rainbow_9000=(edited_score >= RAINBOW_CLIFF_SCORE),
                raw_dps_proxy=raw_dps,
                edited_dps_proxy=edited_dps,
                elapsed_sec=round(elapsed_sec, 2),
                owned_levels={f"{tk}/{nm}": lv for (tk, nm), lv in sorted(owned_map.items())},
                final_note_counts=dict(note_counts),
                edited_owned_levels={f"{tk}/{nm}": lv for (tk, nm), lv in sorted(edited_map.items())},
                edited_note_counts=dict(edited_notes),
                optional_levels_edited=opt_lvs_edited,
                high_harmony_levels_edited=high_h_edited,
                edited_ceiling_dps=edited_ceil_dps,
            )

        # ---- Execute Exact 45-Step R4 Tower 8 Route ----
        for step_idx, (kind, floor_no, arg) in enumerate(R4_ROUTE, start=1):
            rng_step = random.Random(_mix_seed(seed, 6, step_idx))

            if kind == "BATTLE":
                extra_k = min(4, extra_k + 1)
                coins += arg

                # R4 exact scratch-card pity: pb = min(30*(fC+1), 100) / 101, max 5
                pb_num = 0 if scratch_g >= self.scratch_card_max else min(30 * (scratch_f + 1), 100)
                if pb_num > 0 and rng_step.randrange(101) < pb_num:
                    coins += self.scratch_card_amount
                    scratch_g += 1
                    scratch_f = 0
                else:
                    scratch_f = 0 if scratch_g >= self.scratch_card_max else min(3, scratch_f + 1)

                # NoteStateSpace v5/r3 exact battle note packages
                if floor_no in R4_BOSS_FLOORS:
                    if boss_need_recovery or rng_step.randrange(5) < 3:
                        n_pkgs = 5
                        boss_need_recovery = False
                    else:
                        n_pkgs = 2
                        boss_need_recovery = True
                else:
                    is_extra_pkg = (
                        floor_no == early_extra_floor
                        or floor_no == middle_extra_floor
                        or floor_no in late_extra_floors
                    )
                    n_pkgs = 1 + int(is_extra_pkg)
                apply_battle_note_packages(rng_step, n_pkgs)

            elif kind == "CORE":
                team_exp_draws += 1
                if core_grants_done < len(core_grant_order):
                    tk_idx, c_idx = core_grant_order[core_grants_done]
                    tk_obj = team.trekkers[tk_idx]
                    if c_idx < len(tk_obj.pink_cores):
                        self.adapter.grant_pink_core(tk_obj.slot, tk_obj.name, tk_obj.pink_cores[c_idx])
                    core_grants_done += 1

            elif kind == "DRAW":
                team_exp_draws += 1
                run_potential_draw(
                    f"f{floor_no}_lv{team_exp_draws}",
                    "default",
                    reserved_coin=180,
                    team_level=team_exp_draws + 1,
                )

            elif kind == "EXTRA":
                # R4 exact EXTRA pity: min(30 * k, 100) / 101; resets k = 0 on trigger
                pe_num = min(30 * extra_k, 100)
                if pe_num > 0 and rng_step.randrange(101) < pe_num:
                    extra_k = 0
                    if not run_event(f"f{floor_no}_extra", floor_no):
                        return finalize(False, "f2_650", self.adapter.u650_state.abort_reason)

            elif kind == "EVENT":
                if not run_event(f"f{floor_no}_room", floor_no):
                    return finalize(False, "f2_650", self.adapter.u650_state.abort_reason)

            elif kind == "SHOP":
                shop_type = "final" if arg == 4 else "regular"
                if not run_shop(arg, shop_type):
                    stage_tag = "f5_no650" if arg == 1 else "f12_checkpoint"
                    return finalize(False, stage_tag, self.adapter.u650_state.abort_reason)

        return finalize(True, "", "")
