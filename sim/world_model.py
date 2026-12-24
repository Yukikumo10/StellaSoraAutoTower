"""Tower 8 (Difficulty 8) Calibrated 20-Floor World Model & Optimal Edit Solver.

Implements the exact verified CN Tower 8 mechanics:
- 20-floor blueprint ``[6, 7, 7]`` with 1800 TeamExp -> exactly 19 TeamExp draws
- GrowthNode combat buffs (400 start coins, +3 extra notes, 50% scratch card max 5,
  30% post-combat event max 5, 20% surprise +6 notes max 4, Boss 50% +9 notes,
  80% primary note drop bias, matching-element resonance)
- Shop mechanics (8 slots, 4 at 80% discount with up to 2 upgrading at 70% to 50%,
  2 global shop refreshes per run, enhance ladder [0, 60, 120, 180, 260, 340, 540, 740])
- Server-side hidden invariants:
  * Global 10x ``0->3`` new-card hard cap
  * Enhance machine 5x ``+2`` random spread
  * 8/7/7 potential kind cap (2 pink + 6/5/5 regular) + 3-slot padding rule
  * 40c reroll with 56.2% trekker switch
- Post-clear optimal record edit solver: 5-pt cross-trekker ``臻藏之酿`` (min Lv.1,
  cannot unlock Lv.0) + 15-note ``万籁之音`` via real ``auto_tower_ex.harmony._plan_note_edit``.
- Deterministic stage-keyed RNG streams for bit-identical seeding and tight CRN pairing.
"""

from __future__ import annotations

import copy
import json
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .adapter import PolicyOverrides, ProductionPolicyAdapter
from .data_loader import (
    LV25_CLIFF_SCORE,
    RAINBOW_CLIFF_SCORE,
    SimTeamSpec,
    compute_build_score,
    compute_dps_proxy,
    lookup_build_rank,
)

# Exact 20-floor Tower 8 blueprint ([6, 7, 7]): (floor_no, stage, kind, base_coins, base_exp)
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

# Official StarTowerTeamExp thresholds: Lv.1->2 (50), Lv.2->3 (50), Lv.3->20 (17 * 100) = 1800 -> 19 draws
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
    "version": "1.0.0-builtin",
    "economy": {
        "start_coins": 400,
        "floor_coin_rewards": {"normal": 80, "elite": 320, "boss": 700},
        "scratch_card_prob": 0.50,
        "scratch_card_amount": 50,
        "scratch_card_max": 5,
        "extra_coin_per_stage_estimate": {"stage1": 50, "stage2": 180, "stage3": 150},
    },
    "notes": {
        "starting_extra_notes": 3,
        "support_disc_starting_notes_default": 42,
        "surprise_note_prob": 0.20,
        "surprise_note_amount": 6,
        "surprise_note_max": 4,
        "boss_bonus_note_prob": 0.50,
        "boss_bonus_note_amount": 9,
        "primary_drop_bias": 0.80,
        "event_random_notes_inherit_primary_bias": False,
        "stage_base_note_drops": {"normal": 3.7, "elite": 5.91, "boss": 8.5},
    },
    "potentials": {
        "global_plus3_cap": 10,
        "enhance_plus2_total": 5,
        "enhance_plus2_window": 13,
        "kind_cap": {"main": 6, "assist1": 5, "assist2": 5},
        "refresh_cost": 40,
        "refresh_trekker_switch_prob": 0.5736,
        "new_card_plus3_prob_before_cap": 0.5054,
        "new_card_plus2_prob_before_cap_cond": 0.336,
        "new_card_plus2_prob_after_cap": 0.6861,
        "upgrade_plus2_prob": 0.0088,
        "rare_vs_normal_draw_weight_ratio": 0.8154,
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
        "drinks_per_page_dist": {"2": 0.02, "3": 0.08, "4": 0.41, "5": 0.49},
        "spec_drink_ratio": 0.206,
        "note_pack_5_ratio": 0.769,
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
        "post_combat_eligible_room_types": ["normal", "elite"],
        "event_105_f2_prob": 0.6792,
        "event_105_pre_f5_postcombat_prob": 0.48,
        "event_105_win_prob": 0.4701,
        "event_105_tiers": {
            "30pct": {"advertised_prob": 0.30, "tier_share": 0.4812, "empirical_win_rate": 0.2812},
            "65pct": {"advertised_prob": 0.65, "tier_share": 0.3609, "empirical_win_rate": 0.50},
            "100pct": {"advertised_prob": 1.00, "tier_share": 0.1579, "empirical_win_rate": 1.00},
        },
        "event_weights": {
            "101": 7.5, "102": 8.5, "103": 47.5, "104": 7.5, "106": 3.5, "107": 34.5,
            "108": 15.5, "109": 9.5, "110": 4.5, "111": 2.5, "112": 9.5, "113": 0.5,
            "114": 13.5, "115": 9.5, "116": 2.5, "117": 44.5, "118": 9.5, "119": 1.5,
            "120": 16.5, "121": 7.5, "122": 1.5, "123": 7.5, "124": 6.5, "125": 2.5,
            "126": 11.5, "127": 30.5, "128": 5.5,
        },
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


def solve_optimal_potential_edit(
    team: SimTeamSpec,
    owned_levels: dict[tuple[str, str], int],
    max_points: int = 5,
) -> tuple[dict[tuple[str, str], int], int, dict[str, Any]]:
    """Optimal 5-point cross-trekker ``臻藏之酿`` solver (min Lv.1, cannot unlock Lv.0).

    Transfers surplus levels (``lv - 1``) from non-core donors (and surplus ``> 1`` on
    ``lv1_must_have``) into opened unmaxed ``lv6_cores`` (``1 <= lv < 6``) in descending
    DPS weight order.
    """
    edited = dict(owned_levels)

    target_lv6_keys: set[tuple[str, str]] = set()
    target_must1_keys: set[tuple[str, str]] = set()
    weight_map: dict[tuple[str, str], float] = {}
    for tk in team.trekkers:
        for nm in tk.lv6_cores:
            key = (tk.name, nm)
            target_lv6_keys.add(key)
            weight_map[key] = tk.dps_weights.get(nm, 1.0)
        for nm in tk.lv1_must_have:
            key = (tk.name, nm)
            target_must1_keys.add(key)
            weight_map[key] = tk.dps_weights.get(nm, 0.9)

    # Identify all legal donor surplus (every owned donor must stay >= Lv.1)
    donors: list[tuple[int, tuple[str, str], int]] = []
    opt_priority: dict[tuple[str, str], int] = {
        (tk.name, nm): lv for tk in team.trekkers for nm, lv in tk.optionals
    }
    for key, lv in edited.items():
        if key in target_lv6_keys:
            continue
        if any(bad in key[1] for bad in team.forbidden):
            continue
        if lv > 1:
            # Prefer draining lv1_must surplus (prio 0) and lowest-priority optionals first
            prio = 0 if key in target_must1_keys else opt_priority.get(key, 0)
            donors.append((prio, key, min(6, lv) - 1))
    donors.sort(key=lambda row: (row[0], row[1]))
    total_surplus = sum(s for _, _, s in donors)

    # Identify all opened unmaxed target Lv.6 cores (cannot unlock Lv.0!)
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
    used = min(max_points, total_surplus, open_gap)

    # Apply donor deductions
    rem_out = used
    for _, key, avail in donors:
        if rem_out <= 0:
            break
        take = min(rem_out, avail)
        edited[key] -= take
        rem_out -= take

    # Apply recipient upgrades
    rem_in = used
    for _, key, need in recipients:
        if rem_in <= 0:
            break
        add = min(rem_in, need)
        edited[key] = min(6, edited.get(key, 0) + add)
        rem_in -= add

    main_tk = team.trekkers[0]
    main_opened = sum(1 for nm in main_tk.lv6_cores if edited.get((main_tk.name, nm), 0) >= 1)
    main_maxed = sum(1 for nm in main_tk.lv6_cores if edited.get((main_tk.name, nm), 0) >= 6)
    team_unopened = unopened_lv6 + unopened_must1
    gap_edited = raw_gap - used

    meta = {
        "main_opened": main_opened,
        "main_maxed": main_maxed,
        "team_unopened": team_unopened,
        "team_gap_raw": raw_gap,
        "team_gap_edited": gap_edited,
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
    """Calibrated Tower 8 offline simulation environment coupled to ProductionPolicyAdapter."""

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
        fcr = econ.get("floor_coin_rewards") or {}
        self.floor_coin_rewards = {
            "normal": int(fcr.get("normal", 80)),
            "elite": int(fcr.get("elite", 320)),
            "boss": int(fcr.get("boss", 700)),
        }
        self.scratch_card_prob = float(econ.get("scratch_card_prob", 0.50))
        self.scratch_card_amount = int(econ.get("scratch_card_amount", 50))
        self.scratch_card_max = int(econ.get("scratch_card_max", 5))
        extra_raw = econ.get("extra_coin_per_stage_estimate", 0)
        if isinstance(extra_raw, dict):
            self.extra_coin_by_stage = {
                1: int(round(_extract_numeric(extra_raw.get("stage1", extra_raw.get("1", 50)), 50))),
                2: int(round(_extract_numeric(extra_raw.get("stage2", extra_raw.get("2", 180)), 180))),
                3: int(round(_extract_numeric(extra_raw.get("stage3", extra_raw.get("3", 150)), 150))),
            }
        else:
            val = int(round(_extract_numeric(extra_raw, 120)))
            self.extra_coin_by_stage = {1: val // 2, 2: val, 3: val}

        self.starting_extra_notes = int(notes.get("starting_extra_notes", 3))
        self.support_disc_starting_notes = int(notes.get("support_disc_starting_notes_default", 42))
        self.surprise_note_prob = float(notes.get("surprise_note_prob", 0.20))
        self.surprise_note_amount = int(notes.get("surprise_note_amount", 6))
        self.surprise_note_max = int(notes.get("surprise_note_max", 4))
        self.boss_bonus_note_prob = float(notes.get("boss_bonus_note_prob", 0.50))
        self.boss_bonus_note_amount = int(notes.get("boss_bonus_note_amount", 9))
        self.primary_drop_bias = float(notes.get("primary_drop_bias", 0.80))
        self.event_notes_primary_bias = bool(notes.get("event_random_notes_inherit_primary_bias", False))

        base_drops = notes.get("stage_base_note_drops") or {"normal": 5, "elite": 9, "boss": 14}
        if isinstance(base_drops, dict):
            if "normal" in base_drops or "elite" in base_drops or "boss" in base_drops:
                self.note_drop_by_floor_kind = {
                    "normal": float(_extract_numeric(base_drops.get("normal", 5), 5)),
                    "elite": float(_extract_numeric(base_drops.get("elite", 9), 9)),
                    "boss": float(_extract_numeric(base_drops.get("boss", 14), 14)),
                }
            else:
                # Stage-level totals -> convert evenly across combat floors in that stage
                s_avg = sum(_extract_numeric(v, 36) for v in base_drops.values()) / max(1, len(base_drops))
                scale = s_avg / 38.0
                self.note_drop_by_floor_kind = {
                    "normal": 5.0 * scale,
                    "elite": 9.0 * scale,
                    "boss": 14.0 * scale,
                }
        else:
            d_val = _extract_numeric(base_drops, 8.0)
            self.note_drop_by_floor_kind = {"normal": d_val * 0.6, "elite": d_val * 1.1, "boss": d_val * 1.6}

        self.global_plus3_cap = int(pots.get("global_plus3_cap", 10))
        self.enhance_plus2_total = int(pots.get("enhance_plus2_total", 5))
        self.enhance_plus2_window = max(self.enhance_plus2_total, int(pots.get("enhance_plus2_window", 13)))
        kc = pots.get("kind_cap") or {}
        self.kind_caps = (
            int(kc.get("main", 6)),
            int(kc.get("assist1", 5)),
            int(kc.get("assist2", 5)),
        )
        self.pot_refresh_cost = int(pots.get("refresh_cost", 40))
        self.refresh_switch_prob = float(pots.get("refresh_trekker_switch_prob", 0.562))
        self.plus3_prob_before_cap = float(pots.get("new_card_plus3_prob_before_cap", 0.5069))
        # Derive conditional P(0->2 | new card != 0->3, before cap) from empirical_span_details when present
        span_det = (pots.get("empirical_span_details") or {}).get("card_level_before_cap") or {}
        c1_emp = float(span_det.get("1", 0) or 0)
        c2_emp = float(span_det.get("2", 0) or 0)
        if (c1_emp + c2_emp) > 0:
            self.plus2_cond_before_cap = c2_emp / (c1_emp + c2_emp)
        else:
            self.plus2_cond_before_cap = float(pots.get("new_card_plus2_prob_before_cap_cond", 0.336))
        self.plus2_prob_after_cap = float(pots.get("new_card_plus2_prob_after_cap", 0.6861))
        self.upgrade_plus2_prob = float(pots.get("upgrade_plus2_prob", 0.0088))
        self.rare_draw_weight = max(0.05, _extract_numeric(pots.get("rare_vs_normal_draw_weight_ratio", 0.8154), 0.8154))
        haz = (pots.get("enhance_plus2_hazard_curve") or {}).get("by_enhance_index") or {}
        if isinstance(haz, dict) and haz:
            self.enhance_slot_weights = tuple(
                max(0.05, _extract_numeric(haz.get(str(i + 1), 0.40), 0.40))
                for i in range(self.enhance_plus2_window)
            )
        else:
            self.enhance_slot_weights = (1.0,) * self.enhance_plus2_window

        self.shop_slot_count = int(shop.get("slot_count", 8))
        self.global_shop_refresh_limit = int(shop.get("global_refresh_limit", 2))
        self.shop_refresh_cost_regular = int(shop.get("refresh_cost", 100))
        self.shop_refresh_cost_final = int(shop.get("final_refresh_cost", self.shop_refresh_cost_regular))
        self.discount_80_slots = min(self.shop_slot_count, int(shop.get("discount_80_slots", 4)))
        self.discount_50_upgrade_prob = float(shop.get("discount_50_upgrade_prob", 0.70))
        self.discount_50_max = int(shop.get("discount_50_max", 2))
        ladder = shop.get("enhance_cost_ladder") or [0, 60, 120, 180, 260, 340, 540, 740]
        self.enhance_ladder = tuple(int(x) for x in ladder)
        dpd = shop.get("drinks_per_page_dist")
        if isinstance(dpd, dict) and dpd:
            self.drinks_per_page_counts = tuple(int(k) for k in dpd.keys())
            self.drinks_per_page_weights = tuple(max(0.001, float(_extract_numeric(v, 0.1))) for v in dpd.values())
        else:
            self.drinks_per_page_counts = (2, 3, 4, 5)
            self.drinks_per_page_weights = (0.02, 0.08, 0.41, 0.49)
        stw = shop.get("slot_type_weights") or {}
        w_dg = float(_extract_numeric(stw.get("drink_general", 0.433), 0.433))
        w_ds = float(_extract_numeric(stw.get("drink_main_spec", 0.112), 0.112))
        w_n5 = float(_extract_numeric(stw.get("note_pack_5", stw.get("note_pack", 0.350)), 0.350))
        w_n15 = float(_extract_numeric(stw.get("note_pack_15", 0.105), 0.105))
        default_spec_ratio = w_ds / max(1e-6, w_dg + w_ds)
        default_n5_ratio = w_n5 / max(1e-6, w_n5 + w_n15)
        self.spec_drink_ratio = float(_extract_numeric(shop.get("spec_drink_ratio", default_spec_ratio), default_spec_ratio))
        self.note_pack_5_ratio = float(_extract_numeric(shop.get("note_pack_5_ratio", default_n5_ratio), default_n5_ratio))
        self.shop_slot_types = ("drink_general", "drink_main_spec", "note_pack_5", "note_pack_15")
        self.shop_slot_weights = (max(0.01, w_dg), max(0.01, w_ds), max(0.01, w_n5), max(0.01, w_n15))

        self.post_combat_event_prob = float(ev.get("post_combat_event_prob", 0.30))
        self.post_combat_event_max = int(ev.get("post_combat_event_max", 5))
        elig_types = ev.get("post_combat_eligible_room_types") or ["normal", "elite"]
        self.post_combat_eligible_types = frozenset(str(x).lower() for x in elig_types)
        self.event_105_f2_prob = float(_extract_numeric(ev.get("event_105_f2_prob", 0.6792), 0.6792))
        self.event_105_pre_f5_post_prob = float(_extract_numeric(ev.get("event_105_pre_f5_postcombat_prob", 0.48), 0.48))
        self.event_105_win_prob = float(_extract_numeric(ev.get("event_105_win_prob", 0.4701), 0.4701))
        tiers_raw = ev.get("event_105_tiers")
        if isinstance(tiers_raw, dict) and tiers_raw:
            self.event_105_tier_shares: list[float] = []
            self.event_105_tier_probs: list[float] = []
            self.event_105_tier_adv_pct: list[int] = []
            for tkey in ("30pct", "65pct", "100pct"):
                row = tiers_raw.get(tkey)
                if isinstance(row, dict):
                    self.event_105_tier_shares.append(max(0.001, float(row.get("tier_share", 0.33))))
                    # Use empirical win rate if sample size >= 15, else advertised prob
                    emp_r = row.get("empirical_win_rate")
                    emp_n = int(row.get("n", 0) or 0)
                    adv_p = float(row.get("advertised_prob", 0.5))
                    win_p = float(emp_r) if (isinstance(emp_r, (int, float)) and emp_n >= 15) else adv_p
                    self.event_105_tier_probs.append(max(0.0, min(1.0, win_p)))
                    self.event_105_tier_adv_pct.append(int(round(adv_p * 100)))
        else:
            self.event_105_tier_shares = [0.5141, 0.3599, 0.1260]
            self.event_105_tier_probs = [0.30, 0.65, 1.00]
            self.event_105_tier_adv_pct = [30, 65, 100]

        raw_ew = ev.get("event_weights") or DEFAULT_CALIBRATION_PROFILE["events"]["event_weights"]
        self.event_ids = [int(k) for k in raw_ew.keys() if str(k).isdigit() and int(k) != 105]
        self.event_weights = [max(0.01, float(_extract_numeric(raw_ew[str(eid)], 1.0))) for eid in self.event_ids]
        if not self.event_ids:
            self.event_ids = [101, 102, 103, 107, 108, 109, 111, 120]
            self.event_weights = [1.0] * len(self.event_ids)
        raw_post_ew = ev.get("post_stage1_event_weights") or raw_ew
        self.post_stage1_event_ids = [int(k) for k in raw_post_ew.keys() if str(k).isdigit() and int(k) != 105]
        self.post_stage1_event_weights = [
            max(0.01, float(_extract_numeric(raw_post_ew[str(eid)], 1.0))) for eid in self.post_stage1_event_ids
        ]
        if not self.post_stage1_event_ids:
            self.post_stage1_event_ids = list(self.event_ids)
            self.post_stage1_event_weights = list(self.event_weights)

        self.timing = {
            "f2_650_abort_sec": float(_extract_numeric(tm.get("f2_650_abort_sec", 48.0), 48.0)),
            "f5_no650_abort_sec": float(_extract_numeric(tm.get("f5_no650_abort_sec", 78.0), 78.0)),
            "f12_abort_sec": float(_extract_numeric(tm.get("f12_abort_sec", 175.0), 175.0)),
            "full_clear_sec": float(_extract_numeric(tm.get("full_clear_sec", 360.0), 360.0)),
            "per_pot_refresh_sec": float(_extract_numeric(tm.get("per_pot_refresh_sec", 2.2), 2.2)),
            "per_shop_refresh_sec": float(_extract_numeric(tm.get("per_shop_refresh_sec", 3.0), 3.0)),
            "per_enhance_sec": float(_extract_numeric(tm.get("per_enhance_sec", 1.8), 1.8)),
        }

    def _pick_note_id(self, rng: random.Random, team: SimTeamSpec, *, use_primary_bias: bool = True) -> str:
        active = team.active_melody_pool
        if not use_primary_bias:
            return rng.choice(active)
        core_list = [m for m in team.core_note_ids if m in active]
        non_core = [m for m in active if m not in core_list]
        if core_list and (not non_core or rng.random() < self.primary_drop_bias):
            weights = [max(1, team.core_note_freq.get(m, 1)) for m in core_list]
            return rng.choices(core_list, weights=weights)[0]
        return rng.choice(non_core if non_core else active)

    def _add_random_notes(
        self,
        rng: random.Random,
        team: SimTeamSpec,
        note_counts: dict[str, int],
        count: int,
        *,
        use_primary_bias: bool = True,
    ) -> None:
        for _ in range(max(0, int(count))):
            mid = self._pick_note_id(rng, team, use_primary_bias=use_primary_bias)
            note_counts[mid] = min(99, note_counts.get(mid, 0) + 1)

    def _remove_random_notes(self, rng: random.Random, note_counts: dict[str, int], count: int) -> None:
        for _ in range(max(0, int(count))):
            avail = [k for k, v in note_counts.items() if v > 0]
            if not avail:
                return
            weights = [note_counts[k] for k in avail]
            mid = rng.choices(avail, weights=weights)[0]
            note_counts[mid] -= 1

    def _generate_shop_page(self, rng: random.Random, team: SimTeamSpec) -> list[dict[str, Any]]:
        n_slots = self.shop_slot_count
        # Choose exactly 4 slots at 80% discount; up to 2 of those upgrade to 50% at 70% each
        disc80_indices = set(rng.sample(range(n_slots), min(self.discount_80_slots, n_slots)))
        disc50_candidates = rng.sample(sorted(disc80_indices), min(self.discount_50_max, len(disc80_indices)))
        disc50_indices = {idx for idx in disc50_candidates if rng.random() < self.discount_50_upgrade_prob}

        # Empirically calibrated drink-vs-note slot split (avg ~4.36 drinks + 3.64 notes on 8-slot page)
        n_drinks = min(n_slots, rng.choices(self.drinks_per_page_counts, weights=self.drinks_per_page_weights)[0])
        slot_kinds = ["drink"] * n_drinks + ["note"] * (n_slots - n_drinks)
        rng.shuffle(slot_kinds)

        items: list[dict[str, Any]] = []
        for idx, kind in enumerate(slot_kinds):
            if idx in disc50_indices:
                disc = 0.5
            elif idx in disc80_indices:
                disc = 0.8
            else:
                disc = 1.0

            if kind == "drink":
                is_spec = rng.random() < self.spec_drink_ratio
                price = int(round(200 * disc))
                items.append({
                    "grid_num": idx + 1,
                    "internal_name": "potential_drink",
                    "quantity": 1,
                    "price": price,
                    "display_name": "潜能特饮",
                    "trekker_specified": is_spec,
                })
            else:
                mid = self._pick_note_id(rng, team)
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

        # Initialize note inventory (Phase-8 support disc starting notes scaled to profile default + GrowthNode 10102 +3)
        note_counts: dict[str, int] = {m: 0 for m in team.active_melody_pool}
        base_start_sum = sum(team.starting_notes.values())
        scale_start = (self.support_disc_starting_notes / base_start_sum) if base_start_sum > 0 else 1.0
        for mid, cnt in team.starting_notes.items():
            note_counts[mid] = min(99, note_counts.get(mid, 0) + int(round(cnt * scale_start)))
        self._add_random_notes(rng_init, team, note_counts, self.starting_extra_notes)

        self.adapter.start_run(team, ov, starting_notes=note_counts, ocr_seed=seed * 131 + 17)

        # Grant initial 3 pink cores (1 per trekker); 2nd pink core per trekker granted on F1/F4/F6
        for tk in team.trekkers:
            if tk.pink_cores:
                self.adapter.grant_pink_core(tk.slot, tk.name, tk.pink_cores[0])

        coins = self.start_coins
        team_exp = 0
        team_lv_idx = 0  # index into TEAM_EXP_THRESHOLDS (0..18 -> 19 draws)

        # World-level resource & invariant counters
        scratch_procs = 0
        surprise_note_procs = 0
        post_combat_events = 0
        global_shop_refreshes = self.global_shop_refresh_limit
        plus3_used = 0
        plus3_offered_after_cap = 0
        cap_violation_offers = 0
        padding_events = 0

        # Pre-sample exact 5 random +2 enhance indices across enhance_plus2_window (weighted by calibrated hazard curve)
        rng_enh = random.Random(_mix_seed(seed, 2))
        enh_pool = list(range(self.enhance_plus2_window))
        enh_w = list(self.enhance_slot_weights)
        plus2_slots: set[int] = set()
        for _ in range(min(self.enhance_plus2_total, len(enh_pool))):
            pick_i = rng_enh.choices(range(len(enh_pool)), weights=enh_w)[0]
            plus2_slots.add(enh_pool.pop(pick_i))
            enh_w.pop(pick_i)
        enh_serial = 0
        enh_plus2_procs = 0

        # Run diagnostics
        team_exp_draws = 0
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
        tk_names = [tk.name for tk in team.trekkers]
        caps = self.kind_caps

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

        def choose_next_slot(
            rng: random.Random,
            lv_slots: list[dict[str, int]],
            prev_slot: int | None,
            forced_slots: tuple[int, ...] | None,
        ) -> int | None:
            if forced_slots is not None:
                avail_forced = [
                    s for s in forced_slots
                    if any(lv_slots[s].get(nm, 0) < 6 for nm in pools[s])
                ]
                if not avail_forced:
                    return None
                if len(avail_forced) == 1:
                    return avail_forced[0]
                if prev_slot is not None and prev_slot in avail_forced:
                    others = [s for s in avail_forced if s != prev_slot]
                    if others and rng.random() < self.refresh_switch_prob:
                        return rng.choice(others)
                    return prev_slot
                return rng.choice(avail_forced)

            # Non-directed draw: 8/7/7 kind-cap redirection
            elig = [s for s in range(3) if any(lv_slots[s].get(nm, 0) < 6 for nm in pools[s])]
            if not elig:
                return None
            uncapped = [s for s in elig if len(lv_slots[s]) < caps[s]]
            capped = [s for s in elig if len(lv_slots[s]) >= caps[s]]

            if uncapped:
                # Empirically: singly capped = 0.0%, two capped = ~10% residual on capped
                w_cap = 0.05 if len(capped) == 2 else 0.0
                weights_map = {s: (1.0 if s in uncapped else w_cap) for s in elig}
            else:
                weights_map = {s: 1.0 for s in elig}

            if prev_slot is not None and prev_slot in elig and weights_map.get(prev_slot, 0.0) > 0.0:
                others = [s for s in elig if s != prev_slot and weights_map.get(s, 0.0) > 0.0]
                if others:
                    if rng.random() < self.refresh_switch_prob:
                        ow = [weights_map[s] for s in others]
                        return rng.choices(others, weights=ow)[0]
                    return prev_slot

            active_elig = [s for s in elig if weights_map[s] > 0.0] or elig
            return rng.choices(active_elig, weights=[max(0.01, weights_map[s]) for s in active_elig])[0]

        def run_potential_draw(
            tag: str,
            source: str,
            *,
            reserved_coin: int | None = None,
            forced_slots: tuple[int, ...] | None = None,
            last_consequence: str = "",
            team_level: int = -1,
            pool_filter: str = "any",  # "any" (101) | "normal" (103) | "rare" (104)
        ) -> None:
            nonlocal coins, total_pot_draws, pot_refreshes, enh_serial, enh_plus2_procs
            nonlocal plus3_used, plus3_offered_after_cap, cap_violation_offers, padding_events

            if reserved_coin is None:
                # Match production 星塔_节点_选择潜能_agent (reserved_coin=180 on both TeamExp & Events)
                reserved_coin = 180 if source == "default" else 0

            is_enhance = (source == "enhance")
            boost_enh = False
            if is_enhance:
                boost_enh = enh_serial in plus2_slots
                enh_serial += 1
                if boost_enh:
                    enh_plus2_procs += 1

            max_ref = 0 if is_enhance else (
                ov.max_refresh_specified_drink if source == "specified_drink" else ov.max_refresh_general
            )
            initial_coin = coins
            prev_slot: int | None = None
            parsed_cache: list[dict] | None = None

            tag_h = _tag_hash(tag)
            src_h = _tag_hash(source)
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
                    slot = choose_next_slot(rng, lv_slots, prev_slot, forced_slots)
                    if slot is None:
                        return
                    prev_slot = slot
                    full_pool = pools[slot]
                    rare_set = team.trekkers[slot].rare_normals
                    if pool_filter == "rare":
                        pool = [nm for nm in full_pool if nm in rare_set] or full_pool
                    elif pool_filter == "normal":
                        pool = [nm for nm in full_pool if nm not in rare_set] or full_pool
                    else:
                        pool = full_pool
                    s_lvs = lv_slots[slot]
                    owned_upg = [nm for nm in pool if 1 <= s_lvs.get(nm, 0) < 6]
                    unowned = [nm for nm in pool if nm not in s_lvs]
                    at_cap = len(s_lvs) >= caps[slot]

                    def _sample_unowned(cands: list[str], k: int) -> list[str]:
                        if k <= 0 or not cands:
                            return []
                        if k >= len(cands):
                            return list(cands)
                        if abs(self.rare_draw_weight - 1.0) < 1e-6 or pool_filter != "any":
                            return rng.sample(cands, k)
                        rem = list(cands)
                        rem_w = [self.rare_draw_weight if nm in rare_set else 1.0 for nm in rem]
                        picked: list[str] = []
                        for _ in range(k):
                            pi = rng.choices(range(len(rem)), weights=rem_w)[0]
                            picked.append(rem.pop(pi))
                            rem_w.pop(pi)
                        return picked

                    if at_cap:
                        take_owned = rng.sample(owned_upg, min(3, len(owned_upg)))
                        pad_need = max(0, 3 - len(take_owned))
                        if pad_need > 0 and unowned:
                            take_pad = _sample_unowned(unowned, min(pad_need, len(unowned)))
                            padding_events += 1
                        else:
                            take_pad = []
                        chosen_names = take_owned + take_pad
                        if len(owned_upg) >= 3 and any(nm not in s_lvs for nm in chosen_names):
                            cap_violation_offers += 1
                    else:
                        k_owned = len(s_lvs)
                        max_old = min(len(owned_upg), 3)
                        if k_owned == 0 or max_old == 0:
                            n_old = 0
                        elif k_owned == 1:
                            n_old = rng.choices(range(max_old + 1), weights=[55, 45][: max_old + 1])[0]
                        else:
                            w_old = [20, 40, 30, 10][: max_old + 1]
                            n_old = rng.choices(range(max_old + 1), weights=w_old)[0]
                        n_new = min(3 - n_old, len(unowned))
                        n_old = min(len(owned_upg), 3 - n_new)
                        chosen_names = rng.sample(owned_upg, n_old) + _sample_unowned(unowned, n_new)

                    if not chosen_names:
                        return

                    for nm in chosen_names:
                        old_lv = s_lvs.get(nm, 0)
                        rar = "rare" if nm in rare_set else "common"
                        if old_lv == 0:
                            if plus3_used < self.global_plus3_cap:
                                if rng.random() < self.plus3_prob_before_cap:
                                    sp = 3
                                else:
                                    sp = 2 if rng.random() < self.plus2_cond_before_cap else 1
                            else:
                                # Strict 10x +3 hard cap: 0.0% chance of 0->3 after cap!
                                sp = 2 if rng.random() < self.plus2_prob_after_cap else 1
                                if sp >= 3:
                                    plus3_offered_after_cap += 1
                            offers.append((slot, tk_names[slot], nm, 0, sp, rar))
                        else:
                            sp = 2 if rng.random() < self.upgrade_plus2_prob else 1
                            offers.append((slot, tk_names[slot], nm, old_lv, min(6, old_lv + sp), rar))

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

        def run_event(event_tag: str, stage_no: int, forced_event_id: int | None = None) -> bool:
            """Execute one of the 28 Tier-A CN events (101..128). Returns False if 650 lost & aborted."""
            nonlocal coins, gamble_650_triggered, gamble_650_won
            rng_ev = random.Random(_mix_seed(seed, 4, _tag_hash(event_tag)))

            if forced_event_id is not None:
                eid = forced_event_id
            elif stage_no >= 2:
                eid = rng_ev.choices(self.post_stage1_event_ids, weights=self.post_stage1_event_weights)[0]
            else:
                eid = rng_ev.choices(self.event_ids, weights=self.event_weights)[0]

            ev_bias = self.event_notes_primary_bias

            if eid == 105:
                # 3-tier Event 105 pity distribution (30% / 65% / 100%)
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
                    if rng_ev.random() < 0.50:
                        coins += 200
                    else:
                        coins = max(0, coins - 100)
                else:
                    coins += 30
                won, should_abort, _ = self.adapter.evaluate_650(coins_before, coins)
                gamble_650_won = bool(won)
                return not should_abort

            if eid == 101:
                # Tier A: 10101 (-100c Normal 103) / 10102 (-120c Any 101) / 10103 (+30c)
                choices_spec = [
                    ("100币买普通潜能", "消耗100辉光币，获得1个普通潜能"),
                    ("120币买潜能", "消耗120辉光币，获得1个潜能"),
                    ("拿30币", "获得30辉光币"),
                ]
                idx = self.adapter.choose_event_choice("101", choices_spec, coins, note_counts)
                if idx == 0 and coins >= 100:
                    coins -= 100
                    run_potential_draw(f"{event_tag}_e101", "default", reserved_coin=180, last_consequence=choices_spec[0][1], pool_filter="normal")
                elif idx == 1 and coins >= 120:
                    coins -= 120
                    run_potential_draw(f"{event_tag}_e101", "default", reserved_coin=180, last_consequence=choices_spec[1][1], pool_filter="any")
                else:
                    coins += 30
                return True

            if eid == 102:
                # Tier A: 10201 (-120c Assist) / 10202 (-160c Main) / 10203 (-200c Rare) / 10204 (+30c)
                choices_spec = [
                    ("援护潜能", "消耗120辉光币，获得1个援护潜能"),
                    ("主控潜能", "消耗160辉光币，获得1个主控潜能"),
                    ("稀有潜能", "消耗200辉光币，获得1个稀有潜能"),
                    ("拿30币", "获得30辉光币"),
                ]
                idx = self.adapter.choose_event_choice("102", choices_spec, coins, note_counts)
                if idx == 0 and coins >= 120:
                    coins -= 120
                    run_potential_draw(f"{event_tag}_e102", "default", reserved_coin=180, forced_slots=(1, 2), last_consequence=choices_spec[0][1])
                elif idx == 1 and coins >= 160:
                    coins -= 160
                    run_potential_draw(f"{event_tag}_e102", "default", reserved_coin=180, forced_slots=(0,), last_consequence=choices_spec[1][1])
                elif idx == 2 and coins >= 200:
                    coins -= 200
                    run_potential_draw(f"{event_tag}_e102", "default", reserved_coin=180, last_consequence=choices_spec[2][1], pool_filter="rare")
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
                    run_potential_draw(f"{event_tag}_e104", "default", reserved_coin=180, last_consequence=choices_spec[0][1], pool_filter="rare")
                elif idx == 1 and sum(note_counts.values()) >= 10:
                    self._remove_random_notes(rng_ev, note_counts, 10)
                    run_potential_draw(f"{event_tag}_e104", "default", reserved_coin=180, last_consequence=choices_spec[1][1], pool_filter="rare")
                else:
                    coins += 30
                return True

            if eid == 106:
                # Tier A: 10601 (-20%HP -> 50% Rare 104) / 10602 (-40%HP -> 100% Normal 103) / 10603 (+30c)
                choices_spec = [
                    ("20血赌稀有", "消耗20%最大生命，50%概率获得1个稀有潜能"),
                    ("40血稳普通", "消耗40%最大生命，获得1个普通潜能"),
                    ("拿30币", "获得30辉光币"),
                ]
                idx = self.adapter.choose_event_choice("106", choices_spec, coins, note_counts)
                if idx == 0:
                    if rng_ev.random() < 0.50:
                        run_potential_draw(f"{event_tag}_e106", "default", reserved_coin=180, last_consequence="获得1个稀有潜能", pool_filter="rare")
                elif idx == 1:
                    run_potential_draw(f"{event_tag}_e106", "default", reserved_coin=180, last_consequence=choices_spec[1][1], pool_filter="normal")
                else:
                    coins += 30
                return True

            if eid == 107:
                # Tier A: 10701..10707 strictly non-elemental notes (90011..90017), +5 qty; 10708 +5 rand notes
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
                    self._add_random_notes(rng_ev, team, note_counts, 5, use_primary_bias=ev_bias)
                return True

            if eid == 108:
                # Tier A: 10801..10807 strictly non-elemental notes (-140c -> +10); 10808 (-90c -> +10 rand); 10809 (+30c)
                m_spec = rng_ev.choice(non_elem_melodies)
                choices_spec = [
                    ("140买10指定", f"消耗140辉光币，获得10个{MELODY_CN_MAP[m_spec]}"),
                    ("90买10随机", "消耗90辉光币，获得10个随机音符"),
                    ("拿30币", "获得30辉光币"),
                ]
                idx = self.adapter.choose_event_choice("108", choices_spec, coins, note_counts)
                if idx == 0 and coins >= 140:
                    coins -= 140
                    note_counts[m_spec] = min(99, note_counts.get(m_spec, 0) + 10)
                elif idx == 1 and coins >= 90:
                    coins -= 90
                    self._add_random_notes(rng_ev, team, note_counts, 10, use_primary_bias=ev_bias)
                else:
                    coins += 30
                return True

            if eid in (109, 110):
                # Tier A: 10901 (50% +100c / 50% Normal 103) vs -120c Any; 11001 (50% +120c / 50% Rare 104) vs -160c Rare
                buy_cost = 120 if eid == 109 else 160
                alt_coin = 100 if eid == 109 else 120
                p_filt = "normal" if eid == 109 else "rare"
                choices_spec = [
                    ("花币买潜能", f"消耗{buy_cost}辉光币，获得1个{'普通' if eid == 109 else '稀有'}潜能"),
                    ("免费赌潜能", f"50%获得{alt_coin}辉光币，50%概率获得1个潜能"),
                ]
                idx = self.adapter.choose_event_choice(f"e{eid}", choices_spec, coins, note_counts)
                if idx == 0 and coins >= buy_cost:
                    coins -= buy_cost
                    run_potential_draw(f"{event_tag}_e{eid}", "default", reserved_coin=180, last_consequence=choices_spec[0][1], pool_filter=("any" if eid == 109 else "rare"))
                else:
                    if rng_ev.random() < 0.50:
                        run_potential_draw(f"{event_tag}_e{eid}", "default", reserved_coin=180, last_consequence="获得1个潜能", pool_filter=p_filt)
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
                        run_potential_draw(f"{event_tag}_e113", "default", reserved_coin=180, last_consequence=choices_spec[0][1], pool_filter="rare")
                    elif idx == 1:
                        run_potential_draw(f"{event_tag}_e113", "default", reserved_coin=180, last_consequence=choices_spec[1][1], pool_filter="any")
                    return True
                p_filt = "normal" if eid == 111 else "any"
                cons = "消耗20%最大生命，获得1个普通潜能" if eid == 111 else "消耗30%最大生命，获得1个潜能"
                choices_spec = [("扣血换潜能", cons), ("恢复生命", "恢复20%最大生命")]
                idx = self.adapter.choose_event_choice(f"e{eid}", choices_spec, coins, note_counts)
                if idx == 0:
                    run_potential_draw(f"{event_tag}_e{eid}", "default", reserved_coin=180, last_consequence=cons, pool_filter=p_filt)
                return True

            if eid == 114:
                # Tier A quiz: correct answer grants +10 random notes
                choices_spec = [("12点", "正确回答，获得10个随机音符")]
                self.adapter.choose_event_choice("114", choices_spec, coins, note_counts)
                self._add_random_notes(rng_ev, team, note_counts, 10, use_primary_bias=ev_bias)
                return True

            if eid in (115, 116):
                # Tier A quiz: 115 -> Any (101), 116 -> Rare (104)
                p_filt = "rare" if eid == 116 else "any"
                cons = "正确回答，获得1个稀有潜能" if eid == 116 else "正确回答，获得1个潜能"
                self.adapter.choose_event_choice(f"e{eid}", [("12点", cons)], coins, note_counts)
                run_potential_draw(f"{event_tag}_e{eid}", "default", reserved_coin=180, last_consequence=cons, pool_filter=p_filt)
                return True

            if eid == 117:
                # Tier A: 4 equal outcomes (+100c, -100c, +30%HP, -30%HP) — 0% potential!
                choices_spec = [("随机变化", "发生随机变化"), ("拿30币", "获得30辉光币")]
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
                # Tier A: 5 equal outcomes (+100c, -100c, +30%HP, -30%HP, Any pot 101) — 20% potential!
                choices_spec = [("随机变化", "发生随机变化"), ("拿30币", "获得30辉光币")]
                idx = self.adapter.choose_event_choice("118", choices_spec, coins, note_counts)
                if idx == 0:
                    outcome = rng_ev.randrange(5)
                    if outcome == 0:
                        coins += 100
                    elif outcome == 1:
                        coins = max(0, coins - 100)
                    elif outcome == 4:
                        run_potential_draw(f"{event_tag}_e118", "default", reserved_coin=180, last_consequence="获得1个潜能", pool_filter="any")
                else:
                    coins += 30
                return True

            if eid == 119:
                # Tier A: 3 equal outcomes (+120c, -120c, Rare pot 104)
                choices_spec = [("随机变化", "发生随机变化"), ("拿30币", "获得30辉光币")]
                idx = self.adapter.choose_event_choice("119", choices_spec, coins, note_counts)
                if idx == 0:
                    outcome = rng_ev.randrange(3)
                    if outcome == 0:
                        coins += 120
                    elif outcome == 1:
                        coins = max(0, coins - 120)
                    else:
                        run_potential_draw(f"{event_tag}_e119", "default", reserved_coin=180, last_consequence="获得1个稀有潜能", pool_filter="rare")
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
                    if rng_ev.random() < 0.50:
                        self._add_random_notes(rng_ev, team, note_counts, 5, use_primary_bias=ev_bias)
                elif coins >= 50:
                    coins -= 50
                    self._add_random_notes(rng_ev, team, note_counts, 5, use_primary_bias=ev_bias)
                return True

            if eid in (121, 122):
                cost = 100 if eid == 121 else 180
                p_filt = "any" if eid == 121 else "rare"
                choices_spec = [
                    ("买潜能", f"消耗{cost}辉光币，获得1个{'潜能' if eid == 121 else '稀有潜能'}"),
                    ("免费赌", "50%恢复30%生命，50%概率获得1个潜能"),
                ]
                idx = self.adapter.choose_event_choice(f"e{eid}", choices_spec, coins, note_counts)
                if idx == 0 and coins >= cost:
                    coins -= cost
                    run_potential_draw(f"{event_tag}_e{eid}", "default", reserved_coin=180, last_consequence=choices_spec[0][1], pool_filter=p_filt)
                else:
                    if rng_ev.random() < 0.50:
                        run_potential_draw(f"{event_tag}_e{eid}", "default", reserved_coin=180, last_consequence="获得1个潜能", pool_filter=p_filt)
                return True

            if eid in (126, 127, 128):
                # Tier A: Free Assist potential (126 Normal 103, 127 Any 101 vs +5 notes, 128 Rare 104 vs +30c)
                p_filt = {126: "normal", 127: "any", 128: "rare"}[eid]
                cons_pot = f"获得1个援护{'稀有' if eid == 128 else ('普通' if eid == 126 else '')}潜能"
                alt_cons = {126: "恢复20%最大生命", 127: "获得5个随机音符", 128: "获得30辉光币"}[eid]
                choices_spec = [("援护潜能", cons_pot), ("其他", alt_cons)]
                idx = self.adapter.choose_event_choice(f"e{eid}", choices_spec, coins, note_counts)
                if idx == 0:
                    run_potential_draw(f"{event_tag}_e{eid}", "default", reserved_coin=180, forced_slots=(1, 2), last_consequence=cons_pot, pool_filter=p_filt)
                elif eid == 127:
                    self._add_random_notes(rng_ev, team, note_counts, 5, use_primary_bias=ev_bias)
                elif eid == 128:
                    coins += 30
                return True

            # Events 124 / 125: 33% potential gamble vs 30c
            if eid == 125:
                choices_spec = [
                    ("赌稀有", "33%获得1个稀有潜能"),
                    ("赌普通", "33%获得1个普通潜能"),
                    ("拿30币", "获得30辉光币"),
                ]
                idx = self.adapter.choose_event_choice("125", choices_spec, coins, note_counts)
                if idx == 0:
                    if rng_ev.random() < (1.0 / 3.0):
                        run_potential_draw(f"{event_tag}_e125", "default", reserved_coin=180, last_consequence="获得1个稀有潜能", pool_filter="rare")
                elif idx == 1:
                    if rng_ev.random() < (1.0 / 3.0):
                        run_potential_draw(f"{event_tag}_e125", "default", reserved_coin=180, last_consequence="获得1个普通潜能", pool_filter="normal")
                else:
                    coins += 30
                return True

            choices_spec = [("赌潜能", "33%获得1个潜能"), ("拿30币", "获得30辉光币")]
            idx = self.adapter.choose_event_choice(f"e{eid}", choices_spec, coins, note_counts)
            if idx == 0:
                if rng_ev.random() < (1.0 / 3.0):
                    run_potential_draw(f"{event_tag}_e{eid}", "default", reserved_coin=180, last_consequence="获得1个潜能", pool_filter="any")
            else:
                coins += 30
            return True

        def run_shop(visit: int, shop_type: str) -> bool:
            """Execute shop visit (F5/F12/F19/F20). Returns False if aborted."""
            nonlocal coins, global_shop_refreshes, shop_refreshes, drinks_bought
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

            # Enhance cost ladder: F5 starts at 0 (free first enhance via 10801),
            # F12/F19/F20 start at 60 along [0, 60, 120, 180, 260, 340, 540, 740]
            ladder_idx = 0 if (visit == 1 and self.enhance_ladder and self.enhance_ladder[0] == 0) else (
                1 if len(self.enhance_ladder) > 1 else 0
            )
            refresh_cost = self.shop_refresh_cost_final if shop_type == "final" else self.shop_refresh_cost_regular
            cur_page = 0

            def _get_enh_cost() -> int:
                return self.enhance_ladder[min(ladder_idx, len(self.enhance_ladder) - 1)]

            def _load_page(page_no: int) -> list[dict[str, Any]]:
                nonlocal cur_page
                cur_page = page_no
                rng_p = random.Random(_mix_seed(seed, 5, visit, page_no))
                return self._generate_shop_page(rng_p, team)

            def _on_buy(item: Any, reserve: int) -> bool:
                nonlocal coins, drinks_bought
                price = int(item.price)
                if coins < price:
                    return False
                coins -= price
                if item.internal_name == "potential_drink":
                    drinks_bought += 1
                    src = "specified_drink" if item.trekker_specified else "drink"
                    forced = (0,) if item.trekker_specified else None
                    run_potential_draw(
                        f"s{visit}p{cur_page}g{item.grid_num}",
                        src,
                        reserved_coin=reserve,
                        forced_slots=forced,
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
                nonlocal coins, ladder_idx
                cost = _get_enh_cost()
                if coins < cost:
                    return False
                if not any(not p.core and 1 <= p.level < 6 for p in self.adapter.pot_state.owned_potentials):
                    return False
                coins -= cost
                if ladder_idx < len(self.enhance_ladder) - 1:
                    ladder_idx += 1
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

            # Calibrated stage durations already include typical refreshes/enhances;
            # adjust only by the delta relative to baseline activity to avoid double-counting.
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
            )

        # ---- Execute 20-Floor Tower 8 Sequence ----
        shop_visit_no = 0
        # Unlock 2nd pink core per trekker on early combat floors (F1, F4, F6) -> 6 pink cores by F6
        second_pink_floors = {1: 0, 4: 1, 6: 2}
        # Track stage extra coin distribution across combat floors
        stage_combat_counts = {1: 4, 2: 5, 3: 5}

        for floor_no, stage, kind, _base_c, base_exp in TOWER8_FLOORS:
            rng_fl = random.Random(_mix_seed(seed, 6, floor_no))

            if kind in ("normal", "elite", "boss"):
                # Grant 2nd pink core on F1/F4/F6
                if floor_no in second_pink_floors:
                    tk_s = team.trekkers[second_pink_floors[floor_no]]
                    if len(tk_s.pink_cores) >= 2:
                        self.adapter.grant_pink_core(tk_s.slot, tk_s.name, tk_s.pink_cores[1])

                # Base floor coin reward + calibrated extra stage variance
                floor_coins = self.floor_coin_rewards[kind]
                stage_extra = self.extra_coin_by_stage.get(stage, 0)
                if stage_extra > 0:
                    mean_share = stage_extra / stage_combat_counts[stage]
                    floor_coins += int(round(mean_share * rng_fl.uniform(0.6, 1.4)))
                coins += floor_coins

                # GrowthNode 10802 刮刮乐Ⅲ: 50% +50 coins, max 5 per run
                if scratch_procs < self.scratch_card_max and rng_fl.random() < self.scratch_card_prob:
                    coins += self.scratch_card_amount
                    scratch_procs += 1

                # Combat base note drops (fractional mean handled stochastically)
                drop_mean = self.note_drop_by_floor_kind.get(kind, 6.0)
                n_drop = int(drop_mean) + (1 if rng_fl.random() < (drop_mean - int(drop_mean)) else 0)
                self._add_random_notes(rng_fl, team, note_counts, n_drop)

                # GrowthNode 30501 惊喜音符Ⅲ: 20% +6 notes, max 4 per run
                if surprise_note_procs < self.surprise_note_max and rng_fl.random() < self.surprise_note_prob:
                    self._add_random_notes(rng_fl, team, note_counts, self.surprise_note_amount)
                    surprise_note_procs += 1

                # GrowthNode 30701 幸运音符Ⅲ: Boss 50% +9 notes
                if kind == "boss" and rng_fl.random() < self.boss_bonus_note_prob:
                    self._add_random_notes(rng_fl, team, note_counts, self.boss_bonus_note_amount)

                # TeamExp -> exact 19 level-up potential draws
                team_exp += base_exp
                while team_lv_idx < len(TEAM_EXP_THRESHOLDS) and team_exp >= TEAM_EXP_THRESHOLDS[team_lv_idx]:
                    team_exp -= TEAM_EXP_THRESHOLDS[team_lv_idx]
                    team_lv_idx += 1
                    team_exp_draws += 1
                    run_potential_draw(
                        f"f{floor_no}_lv{team_lv_idx}",
                        "default",
                        reserved_coin=180,
                        team_level=team_lv_idx + 1,
                    )

                # GrowthNode 20503 命运的选择Ⅱ: 30% post-combat event on calibrated eligible rooms (default Normal+Elite = 11 rooms -> ~6.2 total events)
                if (
                    kind in self.post_combat_eligible_types
                    and post_combat_events < self.post_combat_event_max
                    and rng_fl.random() < self.post_combat_event_prob
                ):
                    post_combat_events += 1
                    # Stage-1 front-loading: F1/F3/F4 post-combat event can roll Event 105 if not seen yet (0% post-F5)
                    force_105 = (
                        stage == 1
                        and not gamble_650_triggered
                        and rng_fl.random() < self.event_105_pre_f5_post_prob
                    )
                    if not run_event(f"f{floor_no}_post", stage, forced_event_id=105 if force_105 else None):
                        return finalize(False, "f2_650", self.adapter.u650_state.abort_reason)

                # F20 Final Shop & Post-Clear Enhance (Visit 4, final)
                if floor_no == 20:
                    shop_visit_no = 4
                    run_shop(4, "final")

            elif kind == "event":
                force_105 = (floor_no == 2) and (not gamble_650_triggered) and (rng_fl.random() < self.event_105_f2_prob)
                if not run_event(f"f{floor_no}_room", stage, forced_event_id=105 if force_105 else None):
                    return finalize(False, "f2_650", self.adapter.u650_state.abort_reason)

            elif kind == "shop":
                shop_visit_no += 1
                if not run_shop(shop_visit_no, "regular"):
                    stage_tag = "f5_no650" if shop_visit_no == 1 else "f12_checkpoint"
                    return finalize(False, stage_tag, self.adapter.u650_state.abort_reason)

        return finalize(True, "", "")
