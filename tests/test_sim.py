"""Comprehensive verification suite for the Tower 8 Offline Simulation Engine."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

import pytest

from sim.adapter import PolicyOverrides, ProductionPolicyAdapter, bootstrap_auto_tower_ex
from sim.benchmark import (
    SCORE_HIST_BINS,
    evaluate_calibration_fit,
    format_benchmark_report,
    run_benchmark,
    run_crn_ablation,
)
from sim.data_loader import (
    BENCHMARK_PRESETS,
    LV25_CLIFF_SCORE,
    RAINBOW_CLIFF_SCORE,
    compute_build_score,
    compute_dps_proxy,
    encode_share_code,
    load_team_from_share_code,
    lookup_build_rank,
)
from sim.world_model import (
    DEFAULT_CALIBRATION_PROFILE,
    R4_DRINK_PRICES,
    R4_ENHANCE_PRICES,
    R4_EVENT_105_TIER_PROBS,
    R4_EVENT_105_TIER_SHARES,
    R4_EVENT_105_WIN_PROB,
    R4_EVENT_WEIGHTS,
    R4_INITIAL_POOL_LENGTHS,
    R4_REPEATABLE_EVENTS,
    R4_ROUTE,
    Tower8WorldModel,
    load_calibration_profile,
    ordinary_old_probability,
    r4_enhance_prob,
    r4_extra_event_prob,
    r4_quality_count,
    r4_role_weight,
    r4_sample_note_allocation,
    r4_scratch_prob,
    r4_shop_shelf_counts,
    solve_optimal_potential_edit,
)


def test_share_code_decoding_all_four_benchmark_presets():
    assert set(BENCHMARK_PRESETS.keys()) == {"light_721", "water_553", "dark_5note", "balanced_444"}

    t_light = load_team_from_share_code("light_721")
    assert t_light.element == "光"
    assert t_light.shape == (7, 2, 1)
    assert t_light.is_hypercarry_full is True
    assert len(t_light.main_disc_ids) == 3
    assert len(t_light.harmonies_spec) == 6
    assert len(t_light.priority_list) >= 8

    t_water = load_team_from_share_code("water_553")
    assert t_water.element == "水"
    assert t_water.shape == (5, 5, 3)
    assert t_water.is_hypercarry_full is False
    assert "拼刃横扫" in t_water.forbidden
    assert len(t_water.harmonies_spec) == 6
    assert len(t_water.core_note_ids) == 4

    t_dark = load_team_from_share_code("dark_5note")
    assert t_dark.element == "暗"
    assert t_dark.shape == (5, 4, 4)
    assert t_dark.has_lv6_tier_split is True
    assert len(t_dark.harmonies_spec) == 6
    assert len(t_dark.core_note_ids) == 5

    t_bal = load_team_from_share_code("balanced_444")
    assert t_bal.element == "火"
    assert t_bal.shape == (4, 4, 4)
    assert t_bal.has_lv6_tier_split is True
    assert t_bal.main_disc_ids == (214070, 214029, 214053)
    assert len(t_bal.harmonies_spec) == 6


def test_59b_lv1_must_have_and_build_rank_cliffs():
    code = encode_share_code(
        [114, 121, 126],
        [
            ([0, 1], [6, 6, 6, 6, 1, 0, 0, 0, 0, 0, 0, 0]),
            ([0, 1], [6, 6, 6, 6, 2, 0, 0, 0, 0, 0, 0, 0]),
            ([0, 1], [6, 6, 6, 6, 1, 0, 0, 0, 0, 0, 0, 0]),
        ],
        main_disc_ids=[214070, 214029, 214053],
        heart_marks=[[0, 1, 4], [], [4]],  # index 4 on main & assist2 are Lv.1+♥
    )
    team = load_team_from_share_code(code)
    assert len(team.trekkers[0].lv1_must_have) == 1
    assert len(team.trekkers[2].lv1_must_have) == 1
    assert team.total_lv1_must_targets == 2
    assert team.has_lv6_tier_split is True

    # Verify exact StarTowerBuildRank formula & Lv.25 / Lv.31 cliffs
    sc = compute_build_score({"melody_of_ignis": 105, "melody_of_pummel": 50}, harmony_lv_sum=18, regular_pot_lvs=70, core_count=6)
    # 105 caps at 99 -> (99 + 50)*15 + 18*120 + 70*60 + 6*180 = 2235 + 2160 + 4200 + 1080 = 9675
    assert sc == 9675
    assert lookup_build_rank(LV25_CLIFF_SCORE - 1) == (24, 1502)
    assert lookup_build_rank(LV25_CLIFF_SCORE) == (25, 2466)
    assert lookup_build_rank(RAINBOW_CLIFF_SCORE - 1) == (30, 2541)
    assert lookup_build_rank(RAINBOW_CLIFF_SCORE) == (31, 3136)

    # Rainbow cliff gives real DPS jump (~+4.5%)
    dps_30 = compute_dps_proxy(team, {}, 6, {"melody_of_ignis": 60}, 18, 8999)
    dps_31 = compute_dps_proxy(team, {}, 6, {"melody_of_ignis": 60}, 18, 9000)
    assert dps_31 > dps_30 * 1.04


def test_deterministic_seeding_bit_identical():
    team = load_team_from_share_code("water_553")
    world = Tower8WorldModel(calibration_profile=DEFAULT_CALIBRATION_PROFILE)
    ov = PolicyOverrides(enable_650_abort=False, enable_12f_abort=True)

    r1 = world.simulate_run(team, seed=20261225, overrides=ov)
    r2 = world.simulate_run(team, seed=20261225, overrides=ov)
    r3 = world.simulate_run(team, seed=20261226, overrides=ov)

    assert r1 == r2
    assert r1 != r3


def test_server_side_invariants_plus3_cap_kind_cap_enhance_and_19_exp_draws():
    # Disable early aborts so every run executes full 1F-20F to stress-test all invariants
    ov = PolicyOverrides(enable_650_abort=False, enable_12f_abort=False)
    world = Tower8WorldModel(calibration_profile=DEFAULT_CALIBRATION_PROFILE)

    # 1) Light 7/2/1 hypercarry exercises 8/7/7 kind cap AND 3-slot padding rule!
    t_light = load_team_from_share_code("light_721")
    light_runs = [world.simulate_run(t_light, seed=1000 + i, overrides=ov) for i in range(60)]
    assert all(r.completed for r in light_runs)
    assert all(r.team_exp_draws == 19 for r in light_runs)
    assert all(r.plus3_used <= 10 for r in light_runs)
    assert all(r.plus3_offered_after_cap == 0 for r in light_runs)
    assert all(r.cap_violation_offers == 0 for r in light_runs)
    assert all(r.enhance_plus2_procs <= 5 for r in light_runs)
    # Under R4 exact (g, f) enhance pity (3/10->6/10->9/10->10/10), >=13 enhances
    # hits 5/5 in ~93% of runs and 4/5 in ~7% (matching real 25/28 5/5 + 3/28 4/5)
    full_enh_runs = [r for r in light_runs if r.total_enhances >= 13]
    assert full_enh_runs, "Expected completed runs to reach >= 13 enhances"
    assert all(4 <= r.enhance_plus2_procs <= 5 for r in full_enh_runs)
    assert any(r.enhance_plus2_procs == 5 for r in full_enh_runs)
    assert (sum(r.enhance_plus2_procs for r in full_enh_runs) / len(full_enh_runs)) >= 4.7
    # Hypercarry 7/2/1 must actually trigger 3-slot padding events and open all 7 main cores in some runs
    assert sum(r.padding_events for r in light_runs) > 0
    assert any(r.main_opened == 7 for r in light_runs)

    # 2) Water 5/5/3 stresses 10x +3 cap (13 cores -> high +3 usage)
    t_water = load_team_from_share_code("water_553")
    water_runs = [world.simulate_run(t_water, seed=2000 + i, overrides=ov) for i in range(60)]
    assert all(r.team_exp_draws == 19 for r in water_runs)
    assert all(r.plus3_used <= 10 for r in water_runs)
    assert all(r.plus3_offered_after_cap == 0 for r in water_runs)
    assert all(r.cap_violation_offers == 0 for r in water_runs)
    assert all(r.enhance_plus2_procs <= 5 for r in water_runs)
    assert any(r.plus3_used == 10 for r in water_runs), "Expected some 13-core runs to reach the 10x +3 cap"


def test_optimal_potential_edit_solver_rules():
    team = load_team_from_share_code("water_553")
    m = team.trekkers[0]
    a2 = team.trekkers[2]
    opt_name = a2.optionals[0][0]

    # 1 unopened main core (Lv.0 -> CANNOT unlock!), 2 opened unmaxed cores (Lv.4, Lv.3 -> need 5), 1 donor Lv.6 (yields 5)
    owned = {
        (m.name, m.lv6_cores[0]): 6,
        (m.name, m.lv6_cores[1]): 6,
        (m.name, m.lv6_cores[2]): 4,  # needs 2
        (m.name, m.lv6_cores[3]): 3,  # needs 3
        # lv6_cores[4] is Lv.0 (unopened!)
        (a2.name, opt_name): 6,       # donor: max 5 transferable (stays >= Lv.1)
    }
    edited, used, meta = solve_optimal_potential_edit(team, owned, max_points=5)
    assert used == 5
    assert edited[(a2.name, opt_name)] == 1  # min Lv.1 respected
    assert edited.get((m.name, m.lv6_cores[4]), 0) == 0  # Lv.0 NEVER unlocked
    assert edited[(m.name, m.lv6_cores[2])] == 6
    assert edited[(m.name, m.lv6_cores[3])] == 6
    assert sum(edited.values()) == sum(owned.values())
    assert meta["core_grad_edited"] is False  # still has unopened Lv.0 core


def test_production_adapter_calls_real_auto_tower_ex():
    bootstrap_auto_tower_ex()
    import custom.climb_tower.auto_tower_ex.ceiling_core as cc_mod
    import custom.climb_tower.auto_tower_ex.harmony as h_mod
    import custom.climb_tower.auto_tower_ex.potential as p_mod
    import custom.climb_tower.auto_tower_ex.progress as prog_mod
    import custom.climb_tower.auto_tower_ex.shop_strategy as ss_mod

    # 1) Default enable_ceiling_core=True routes through clean-room CeilingCore engines
    cc_calls = {"pot_choose": 0, "shop_sel": 0, "f12_eval": 0, "note_edit": 0}
    orig_cc_pot = cc_mod.PotentialEngine.choose_on_screen
    orig_cc_shop = cc_mod.EconomyEngine.select_best_shop_item
    orig_cc_f12 = cc_mod.Pruner.evaluate_12f
    orig_cc_edit = cc_mod.EconomyEngine.plan_ceiling_note_edit

    def spy_cc_pot(self, *a, **kw):
        cc_calls["pot_choose"] += 1
        return orig_cc_pot(self, *a, **kw)

    def spy_cc_shop(self, *a, **kw):
        cc_calls["shop_sel"] += 1
        return orig_cc_shop(self, *a, **kw)

    def spy_cc_f12(self, *a, **kw):
        cc_calls["f12_eval"] += 1
        return orig_cc_f12(self, *a, **kw)

    @classmethod
    def spy_cc_edit(cls, *a, **kw):
        cc_calls["note_edit"] += 1
        return orig_cc_edit(*a, **kw)

    team = load_team_from_share_code("balanced_444")
    world = Tower8WorldModel(calibration_profile=DEFAULT_CALIBRATION_PROFILE)
    ov_cc = PolicyOverrides(enable_650_abort=False, enable_12f_abort=True, f12_strictness=0.5)

    with (
        patch.object(cc_mod.PotentialEngine, "choose_on_screen", spy_cc_pot),
        patch.object(cc_mod.EconomyEngine, "select_best_shop_item", spy_cc_shop),
        patch.object(cc_mod.Pruner, "evaluate_12f", spy_cc_f12),
        patch.object(cc_mod.EconomyEngine, "plan_ceiling_note_edit", spy_cc_edit),
    ):
        res_cc = world.simulate_run(team, seed=777, overrides=ov_cc)

    assert res_cc.completed is True
    assert cc_calls["pot_choose"] >= 25
    assert cc_calls["shop_sel"] >= 4
    assert cc_calls["f12_eval"] == 1
    assert cc_calls["note_edit"] >= 1

    # 2) Legacy fallback (enable_ceiling_core=False) preserves legacy modules cleanly
    calls = {"pot_choose": 0, "melody_sel": 0, "f12_eval": 0, "note_edit": 0}

    orig_choose = p_mod._PotentialDecision.choose
    orig_mel = ss_mod._universal650_select_melody_item
    orig_f12 = prog_mod._evaluate_12f_checkpoint_universal
    orig_edit = h_mod._plan_note_edit

    def spy_choose(self):
        calls["pot_choose"] += 1
        return orig_choose(self)

    def spy_mel(*a, **kw):
        calls["melody_sel"] += 1
        return orig_mel(*a, **kw)

    def spy_f12(*a, **kw):
        calls["f12_eval"] += 1
        return orig_f12(*a, **kw)

    def spy_edit(*a, **kw):
        calls["note_edit"] += 1
        return orig_edit(*a, **kw)

    ov = PolicyOverrides(
        enable_ceiling_core=False,
        max_refresh_general=5,
        max_refresh_specified_drink=3,
        enable_650_abort=False,
        enable_12f_abort=True,
        f12_strictness=0.5,
    )

    with (
        patch.object(p_mod._PotentialDecision, "choose", spy_choose),
        patch.object(ss_mod, "_universal650_select_melody_item", spy_mel),
        patch.object(ss_mod.UNIVERSAL650_MELODY_STRATEGY, "filterer", spy_mel),
        patch.object(prog_mod, "_evaluate_12f_checkpoint_universal", spy_f12),
        patch.object(h_mod, "_plan_note_edit", spy_edit),
    ):
        res = world.simulate_run(team, seed=777, overrides=ov)

    assert res.completed is True
    assert calls["pot_choose"] >= 25
    assert calls["melody_sel"] >= 3
    assert calls["f12_eval"] == 1
    assert calls["note_edit"] >= 1


def test_crn_ablation_pairing_variance_reduction_and_progress_cb():
    ticks: list[tuple[int, int]] = []
    ab = run_crn_ablation(
        "light_721",
        baseline_overrides=PolicyOverrides(
            enable_ceiling_core=False,
            max_refresh_general=5,
            max_refresh_specified_drink=3,
            enable_650_abort=False,
            enable_12f_abort=False,
            enable_harmony_floor=True,
        ),
        candidate_overrides=PolicyOverrides(
            enable_ceiling_core=True,
            enable_650_abort=False,
            enable_12f_abort=False,
        ),
        n_runs=80,
        seed=101,
        progress_cb=lambda cur, tot: ticks.append((cur, tot)),
    )
    assert len(ticks) >= 4
    assert ticks[-1] == (160, 160)
    assert ab.baseline.completed_runs == 80
    assert ab.candidate.completed_runs == 80
    # CRN pairing must significantly reduce variance compared to unpaired runs
    score_delta = ab.paired_deltas["edited_score_both_completed"]
    assert score_delta.variance_reduction_ratio >= 1.5, f"Expected CRN variance reduction >= 1.5x, got {score_delta}"

    # Verify PolicyOverrides ocr_miss_rate degrades or alters runs cleanly without crashing
    res_noisy = run_benchmark(
        "balanced_444",
        overrides=PolicyOverrides(enable_650_abort=False, enable_12f_abort=False, ocr_miss_rate=0.10),
        n_runs=20,
        seed=55,
    )
    assert res_noisy.completed_runs == 20


def test_benchmark_schema_calibration_fit_and_speed():
    t0 = time.perf_counter()
    res = run_benchmark(
        "light_721",
        overrides=PolicyOverrides(enable_650_abort=True, enable_12f_abort=True),
        n_runs=200,
        seed=42,
    )
    elapsed = time.perf_counter() - t0
    # Speed check: 200 runs should easily stay well under 2.5s (target: 2,000 runs <= 12s)
    assert elapsed < 3.0, f"200 runs took {elapsed:.2f}s (too slow for 2000 runs <= 12s target)"

    d = res.to_dict()
    for key in (
        "ceiling_dps_p90",
        "ceiling_dps_p95",
        "ceiling_dps_p99",
        "ceiling_dps_max",
        "expected_best_1h",
        "expected_best_2h",
        "expected_best_4h",
        "edited_score_mean",
        "score_histogram",
        "metrics",
        "invariant_checks",
    ):
        assert key in d
    assert res.expected_best_1h <= res.expected_best_2h <= res.expected_best_4h <= res.ceiling_dps_max + 1e-6
    assert list(d["score_histogram"].keys()) == [lbl for lbl, _, _ in SCORE_HIST_BINS]

    # Calibration fit evaluator against synthetic empirical targets matching simulated settlement medians
    synth_profile = dict(DEFAULT_CALIBRATION_PROFILE)
    synth_profile["empirical_targets"] = {
        "f5_coins": {"p50": res.metrics["f5_coins"]["p50"], "n": 25},
        "f12_coins": {"p50": res.metrics["f12_coins"]["p50"], "n": 20},
        "final_score": {"p50": res.metrics["raw_score"]["p50"], "n": 18},
        "gamble_650_win_rate": {"rate": res.gamble_650_win_rate, "n": 40},
        "rainbow_9000_rate": {"rate": res.raw_rainbow_9000_rate, "n": 18},
    }
    fit = evaluate_calibration_fit(res, synth_profile)
    assert fit.compared_count == 5
    assert fit.pass_count == 5
    assert fit.fail_count == 0
    txt = format_benchmark_report(res, fit)
    assert "Sim-vs-Real Calibration Fit" in txt


def test_calibration_profile_integration_and_rare_pool_split():
    profile = load_calibration_profile()
    assert profile["shop"]["refresh_cost"] == 100
    assert profile["potentials"]["global_plus3_cap"] == 10
    assert profile["potentials"]["enhance_plus2_total"] == 5

    # Every trekker across all 4 benchmark presets must have exact 3 Rare + 9 Normal = 12 regular potentials
    for key in BENCHMARK_PRESETS:
        team = load_team_from_share_code(key)
        for tk in team.trekkers:
            assert len(tk.all_normals) == 12
            assert len(tk.rare_normals) == 3
            assert tk.rare_normals.issubset(set(tk.all_normals[:9]))

    # If real calibration_profile.json is present, verify R4 WorldModel Sim-vs-Real fit on Water 5/5/3
    # against the historical legacy policy that generated those 28 empirical logs, and verify CeilingCore improves output
    if profile.get("empirical_targets"):
        res_w = run_benchmark(
            "water_553",
            overrides=PolicyOverrides(enable_ceiling_core=False, max_refresh_general=5, max_refresh_specified_drink=3),
            n_runs=250,
            seed=42,
            calibration_profile=profile,
        )
        fit = evaluate_calibration_fit(res_w, profile)
        assert fit.compared_count >= 10
        assert fit.fail_count == 0, f"Expected 0 FAIL metrics on Water 5/5/3 after R4 alignment, got: {fit}"
        assert fit.pass_count >= 9, f"Expected >=9 PASS metrics on Water 5/5/3, got: {fit}"
        assert fit.mean_abs_rel_err_pct is not None and fit.mean_abs_rel_err_pct <= 5.5

        res_cc = run_benchmark("water_553", n_runs=250, seed=42, calibration_profile=profile)
        assert res_cc.edited_score_mean > res_w.edited_score_mean


def test_r4_exact_state_space_kernels():
    import random
    from fractions import Fraction

    # 1) Exact R4_ROUTE composition: 14 BATTLE, 6 CORE + 13 DRAW = 19 TeamExp, 3 EVENT, 5 EXTRA, 4 SHOP
    kinds = [k for k, _, _ in R4_ROUTE]
    assert len(R4_ROUTE) == 45
    assert kinds.count("BATTLE") == 14
    assert kinds.count("CORE") == 6
    assert kinds.count("DRAW") == 13
    assert kinds.count("CORE") + kinds.count("DRAW") == 19
    assert kinds.count("EVENT") == 3
    assert kinds.count("EXTRA") == 5
    assert kinds.count("SHOP") == 4
    assert sum(arg for k, _, arg in R4_ROUTE if k == "BATTLE") == 4180
    assert R4_INITIAL_POOL_LENGTHS == (3, 9, 3, 9, 3, 9)
    assert R4_ENHANCE_PRICES == (60, 120, 180, 260, 340, 540, 740)
    assert R4_DRINK_PRICES == (100, 160, 200)

    # 2) Exact R4 EVENT_DATA weights & Event 105 stationary 200/389 identity
    assert sum(R4_EVENT_WEIGHTS.values()) == 382
    assert R4_EVENT_WEIGHTS[105] == 0
    assert R4_EVENT_WEIGHTS[103] == 60
    assert R4_EVENT_WEIGHTS[117] == 60
    assert R4_EVENT_WEIGHTS[107] == 40
    assert R4_EVENT_WEIGHTS[127] == 40
    assert R4_EVENT_WEIGHTS[108] == 20
    assert R4_REPEATABLE_EVENTS == frozenset((121,))
    assert R4_EVENT_105_WIN_PROB == Fraction(200, 389)
    exact_105 = sum(
        sh * Fraction(int(round(p * 100)), 100)
        for sh, p in zip(R4_EVENT_105_TIER_SHARES, R4_EVENT_105_TIER_PROBS)
    )
    assert exact_105 == Fraction(200, 389)

    # 3) Exact ordinary_old_probability & role weights
    assert [ordinary_old_probability(c, 1) for c in range(8)] == [
        Fraction(0), Fraction(0), Fraction(1, 2), Fraction(1, 2),
        Fraction(3, 4), Fraction(3, 4), Fraction(1), Fraction(1),
    ]
    assert [ordinary_old_probability(c, 2) for c in range(7)] == [
        Fraction(0), Fraction(0), Fraction(1, 2), Fraction(1, 2),
        Fraction(3, 4), Fraction(1), Fraction(1),
    ]
    assert [r4_role_weight(c, 1) for c in range(8)] == [400, 400, 400, 320, 200, 80, 4, 4]
    assert [r4_role_weight(c, 2) for c in range(7)] == [300, 300, 240, 150, 60, 3, 3]

    # 4) Exact enhance, scratch, and EXTRA pity kernels
    assert [r4_enhance_prob(0, f) for f in range(5)] == [
        Fraction(3, 10), Fraction(6, 10), Fraction(9, 10), Fraction(1), Fraction(1),
    ]
    assert r4_enhance_prob(5, 0) == Fraction(0)
    assert [r4_scratch_prob(0, f) for f in range(4)] == [
        Fraction(30, 101), Fraction(60, 101), Fraction(90, 101), Fraction(100, 101),
    ]
    assert r4_scratch_prob(5, 0) == Fraction(0)
    assert [r4_extra_event_prob(k) for k in range(5)] == [
        Fraction(0), Fraction(30, 101), Fraction(60, 101), Fraction(90, 101), Fraction(100, 101),
    ]

    # 5) Exact quality count (1/5 rare on regular, clamped cleanly to nr/nc)
    rng = random.Random(2026)
    assert r4_quality_count(3, 1, 9, "rare", rng) == 1
    assert r4_quality_count(3, 3, 1, "common", rng) == 2
    rare_sum = sum(r4_quality_count(3, 3, 9, "regular", rng) for _ in range(4000))
    assert 0.185 <= (rare_sum / 12000.0) <= 0.215

    # 6) Exact R4 _shelf: F5 spec bump (~36.7%) vs F12/F19/F20 (~13.8%), 4 discounted, ~78% double half-off
    f5_drinks, f5_spec, f5_two_half = [], [], 0
    f12_drinks, f12_spec = [], []
    for _ in range(4000):
        ng, nm, dset, hset = r4_shop_shelf_counts(1, rng, initial=True)
        assert len(dset) == 4 and hset.issubset(dset) and len(hset) <= 2
        f5_drinks.append(ng + nm)
        f5_spec.append(nm)
        if len(hset) == 2:
            f5_two_half += 1
        ng2, nm2, dset2, hset2 = r4_shop_shelf_counts(2, rng, initial=True)
        assert len(dset2) == 4 and hset2.issubset(dset2) and len(hset2) <= 2
        f12_drinks.append(ng2 + nm2)
        f12_spec.append(nm2)
    assert 4.25 <= sum(f5_drinks) / len(f5_drinks) <= 4.45
    assert 0.34 <= sum(f5_spec) / sum(f5_drinks) <= 0.395
    assert 0.12 <= sum(f12_spec) / sum(f12_drinks) <= 0.16
    assert 0.75 <= f5_two_half / 4000.0 <= 0.81

    # 7) Exact NoteStateSpace v5/r3 bonus budget & allocation support
    seen_T = set()
    for _ in range(500):
        t_val, ef, mf, lf = r4_sample_note_allocation(rng)
        seen_T.add(t_val)
        assert len(lf) == 2 and lf.issubset({14, 15, 17, 18})
        if t_val == 2:
            assert ef is None and mf is None
        elif t_val == 3:
            assert ef is None and mf in {7, 8, 10, 11}
        else:
            assert ef in {1, 3, 4} and mf in {7, 8, 10, 11}
    assert seen_T == {2, 3, 4}


def test_zero_privacy_leaks_in_sim_modules():
    import os

    root = Path(__file__).resolve().parents[1]
    owned = [
        root / "sim" / "data_loader.py",
        root / "sim" / "world_model.py",
        root / "sim" / "adapter.py",
        root / "sim" / "benchmark.py",
        root / "files" / "agent" / "custom" / "climb_tower" / "auto_tower_ex" / "ceiling_core.py",
        root / "tests" / "test_sim.py",
    ]
    user_token = os.environ.get("USERNAME", "")
    forbidden_tokens = [tok for tok in (user_token, "MaaStellaSora-win", "C:\\Users\\", "C:/Users/") if tok]
    for fpath in owned:
        text = fpath.read_text(encoding="utf-8")
        for tok in forbidden_tokens:
            if fpath.name == "test_sim.py" and tok in ("MaaStellaSora-win", "C:\\Users\\", "C:/Users/"):
                continue
            assert tok not in text, f"Found forbidden personal path/token {tok!r} in {fpath}"


def test_bug1_no_inprocess_logger_or_checkpoint_corruption():
    import logging
    from runtime.state_bridge import StateBridge

    bootstrap_auto_tower_ex()
    import custom.climb_tower.auto_tower_ex as ate
    from custom.climb_tower.auto_tower_ex.state import Universal650State

    bridge = StateBridge()
    bridge.attach_logger()
    try:
        custom_lg = logging.getLogger("custom")
        u650_lg = ate.get_u650_logger()
        orig_custom_level = custom_lg.level
        orig_u650_level = u650_lg.level
        orig_save_desc = Universal650State.__dict__["save_checkpoint"]
        orig_clear_desc = Universal650State.__dict__["clear_checkpoint"]
        orig_trace_desc = Universal650State.__dict__["trace_add"]

        u650_lg.info("probe_before_adapter")
        assert any("probe_before_adapter" in row["message"] for row in bridge.get_recent_logs(20))

        # Loading a preset & instantiating ProductionPolicyAdapter must NEVER mute loggers or clobber checkpoints
        _ = load_team_from_share_code("light_721")
        adapter = ProductionPolicyAdapter()
        assert custom_lg.level == orig_custom_level
        assert u650_lg.level == orig_u650_level
        assert Universal650State.__dict__["save_checkpoint"] is orig_save_desc
        assert Universal650State.__dict__["clear_checkpoint"] is orig_clear_desc
        assert Universal650State.__dict__["trace_add"] is orig_trace_desc

        u650_lg.info("probe_after_adapter_init")
        assert any("probe_after_adapter_init" in row["message"] for row in bridge.get_recent_logs(20))

        # Running a benchmark must silence logs ONLY inside the sim scope and restore everything on exit
        res = run_benchmark(
            "light_721",
            PolicyOverrides(enable_650_abort=False, enable_12f_abort=False),
            n_runs=4,
            seed=7,
        )
        assert res.completed_runs == 4
        assert custom_lg.level == orig_custom_level
        assert u650_lg.level == orig_u650_level
        assert Universal650State.__dict__["save_checkpoint"] is orig_save_desc
        assert Universal650State.__dict__["clear_checkpoint"] is orig_clear_desc
        assert Universal650State.__dict__["trace_add"] is orig_trace_desc

        u650_lg.info("probe_after_benchmark")
        assert any("probe_after_benchmark" in row["message"] for row in bridge.get_recent_logs(20))

        # Exception safety: guard must restore even if body raises
        with pytest.raises(RuntimeError, match="boom"):
            with adapter.simulation_scope():
                assert custom_lg.level > logging.CRITICAL
                raise RuntimeError("boom")
        assert custom_lg.level == orig_custom_level
        assert Universal650State.__dict__["save_checkpoint"] is orig_save_desc
    finally:
        bridge.detach_logger()


def test_bug2_no_stale_caches_on_forbidden_lang_or_id_reuse():
    bootstrap_auto_tower_ex()
    import custom.climb_tower.auto_tower_ex.progress as prog_mod
    from custom.climb_tower.auto_tower_ex.state import Universal650State
    from custom.climb_tower.climb_tower_potential.context import Trekker
    from custom.climb_tower.climb_tower_potential.handler_json import AssistantPriorityHandler
    from custom.climb_tower.climb_tower_potential.state import OwnedPotential, OwnedPotentials, State

    adapter = ProductionPolicyAdapter()

    # (a) Same ShareCode with forbidden=("拼刃横扫",) then forbidden=() must NOT return stale _potential_edit_inventory
    t_forb = load_team_from_share_code("water_553")
    assert "拼刃横扫" in t_forb.forbidden
    t_clear = load_team_from_share_code("water_553", forbidden=())
    assert t_clear.forbidden == frozenset()

    with adapter.simulation_scope():
        adapter.start_run(t_forb, PolicyOverrides(), dict(t_forb.starting_notes), ocr_seed=1)
        main_tk_name = t_forb.trekkers[0].name  # 艾蕾 owns 拼刃横扫
        assert "拼刃横扫" in t_forb.trekkers[0].all_normals
        tk_main = Trekker(index=0, image=None, name=main_tk_name, is_main=True)
        State.owned_potentials.potentials.append(
            OwnedPotential(name="拼刃横扫", level=3, recommended_level=0, trekker=tk_main, rarity="common")
        )
        inv1 = prog_mod._potential_edit_inventory()
        assert (main_tk_name, "拼刃横扫") not in inv1.surplus

        # Mutate forbidden_names directly without resetting State -> cache MUST miss and return surplus=2
        Universal650State.forbidden_names = set()
        inv2 = prog_mod._potential_edit_inventory()
        assert inv2.surplus.get((main_tk_name, "拼刃横扫")) == 2

        # (b) Same ShareCode across languages (cn vs en) must NOT return stale _potential_identity
        t_en = load_team_from_share_code("light_721", lang="en")
        t_cn = load_team_from_share_code("light_721", lang="cn")
        adapter.start_run(t_cn, PolicyOverrides(), dict(t_cn.starting_notes), ocr_seed=2)
        en_card = t_en.trekkers[0].all_normals[0]
        res_cn = prog_mod._potential_identity(en_card, "", False)
        adapter.start_run(t_en, PolicyOverrides(), dict(t_en.starting_notes), ocr_seed=3)
        res_en = prog_mod._potential_identity(en_card, "", False)
        assert res_en[0] == t_en.trekkers[0].name
        assert res_en[1] == en_card
        if t_en.trekkers[0].name != t_cn.trekkers[0].name:
            assert res_cn != res_en

    # (c) Python id() address reuse AND in-place list mutation must NEVER cause stale _parse_priority_raw_list hits
    owned = OwnedPotentials()
    for _ in range(32):
        list_a = [{"trekker": "T1", "potential": ["CardAlpha"], "priority": 1}]
        parsed_a = AssistantPriorityHandler._parse_priority_raw_list(list_a, owned)
        assert parsed_a[0]["names"] == ["CardAlpha"]
        del list_a
        list_b = [{"trekker": "T2", "potential": ["CardBeta"], "priority": 2}]
        parsed_b = AssistantPriorityHandler._parse_priority_raw_list(list_b, owned)
        assert parsed_b[0]["names"] == ["CardBeta"]
        assert parsed_b[0]["trekker"] == "T2"
        # In-place mutation must also invalidate cache immediately
        list_b[0]["potential"] = ["CardGamma"]
        parsed_c = AssistantPriorityHandler._parse_priority_raw_list(list_b, owned)
        assert parsed_c[0]["names"] == ["CardGamma"]


def test_bug3_multiprocessing_preserves_forbidden_and_lang_bit_identical():
    ov = PolicyOverrides(enable_650_abort=False, enable_12f_abort=False)
    profile = load_calibration_profile()
    r_single = run_benchmark("water_553", ov, n_runs=80, seed=42, calibration_profile=profile, workers=1)
    r_multi = run_benchmark("water_553", ov, n_runs=80, seed=42, calibration_profile=profile, workers=2)

    assert len(r_single.runs) == len(r_multi.runs) == 80
    for a, b in zip(r_single.runs, r_multi.runs):
        assert a == b, f"Mismatch between workers=1 and workers=2 on seed={a.seed}"
        assert not any("拼刃横扫" in k for k in b.owned_levels), f"Forbidden card leaked in workers=2 on seed={b.seed}"

    # Verify explicit forbidden=() override is also preserved identically across workers=1 vs workers=2
    r_clear_1 = run_benchmark("water_553", ov, n_runs=64, seed=100, forbidden=(), calibration_profile=profile, workers=1)
    r_clear_2 = run_benchmark("water_553", ov, n_runs=64, seed=100, forbidden=(), calibration_profile=profile, workers=2)
    assert r_clear_1.runs == r_clear_2.runs

    # Verify run_crn_ablation accepts and forwards forbidden & lang kwargs
    ab = run_crn_ablation(
        "water_553",
        baseline_overrides=ov,
        candidate_overrides=ov.with_updates(enable_harmony_floor=False),
        n_runs=64,
        seed=42,
        forbidden=("拼刃横扫",),
        lang="cn",
        calibration_profile=profile,
        workers=2,
    )
    assert ab.baseline.completed_runs == 64
    assert ab.candidate.completed_runs == 64


def test_fidelity_timing_event_reserve_and_e105_sample_guard():
    import copy

    # 1) Event 105 n >= 15 sample-size guard
    prof = copy.deepcopy(DEFAULT_CALIBRATION_PROFILE)
    prof["events"]["event_105_tiers"] = {
        "30pct": {"advertised_prob": 0.30, "tier_share": 0.50, "n": 5, "empirical_win_rate": 0.99},
        "65pct": {"advertised_prob": 0.65, "tier_share": 0.35, "n": 20, "empirical_win_rate": 0.50},
        "100pct": {"advertised_prob": 1.00, "tier_share": 0.15, "n": 20, "empirical_win_rate": 1.00},
    }
    w = Tower8WorldModel(calibration_profile=prof)
    assert w.event_105_tier_probs == [0.30, 0.50, 1.00]

    # 2) Event potential draws must pass reserved_coin=180 just like TeamExp draws
    seen_default_reserves: list[int] = []
    w2 = Tower8WorldModel(calibration_profile=DEFAULT_CALIBRATION_PROFILE)
    orig_choose = w2.adapter.choose_potential_screen

    def spy_choose(*args, **kwargs):
        if kwargs.get("source") == "default":
            seen_default_reserves.append(int(kwargs.get("reserved_coin", -1)))
        return orig_choose(*args, **kwargs)

    team = load_team_from_share_code("water_553")
    with patch.object(w2.adapter, "choose_potential_screen", side_effect=spy_choose):
        res = w2.simulate_run(team, seed=42, overrides=PolicyOverrides(enable_650_abort=False, enable_12f_abort=False))
    assert res.completed
    # 13 fixed TeamExp DRAW nodes + event potential draws / refreshes, every one carrying reserved_coin=180
    assert len(seen_default_reserves) >= 14
    assert all(rc == 180 for rc in seen_default_reserves)

    # 3) Full-clear elapsed_sec must not double-count refresh/enhance time on top of calibrated full_clear_sec
    real_prof = load_calibration_profile()
    res_w = run_benchmark("water_553", n_runs=120, seed=42, calibration_profile=real_prof)
    comp_secs = [r.elapsed_sec for r in res_w.runs if r.completed]
    assert comp_secs
    mean_clear_sec = sum(comp_secs) / len(comp_secs)
    base_clear = float(
        real_prof["timing_seconds"]["full_clear_sec"]["mean"]
        if isinstance(real_prof["timing_seconds"]["full_clear_sec"], dict)
        else real_prof["timing_seconds"]["full_clear_sec"]
    )
    assert abs(mean_clear_sec - base_clear) <= 45.0, (
        f"Mean full-clear elapsed_sec={mean_clear_sec:.1f}s drifted too far from calibrated {base_clear:.1f}s"
    )


def test_whitelist_role_cap_sealing_guards_and_priority():
    bootstrap_auto_tower_ex()
    from custom.climb_tower.climb_tower_potential.context import Trekker
    from custom.climb_tower.climb_tower_potential.state import OwnedPotential

    wide_light_code = "AAAAogAAAHMAAABrzbADZYbJmCkcSWxSZCJJ"
    team = load_team_from_share_code(wide_light_code, forbidden=("光涟扩散",))
    adapter = ProductionPolicyAdapter()
    adapter.start_run(
        team,
        PolicyOverrides(enable_ceiling_core=False, max_refresh_general=5, max_refresh_specified_drink=3, enable_whitelist_sealing=True),
        starting_notes=dict(team.starting_notes),
        ocr_seed=0,
    )
    st = adapter.u650_state
    State = adapter.pot_state
    st.shop_visits = 2

    # Main (尘沙) has 6/7 Lv.6 cores (missing 启明之星); Assist1 (火垂) has 2/2 Lv.6 cores opened (Lv.3)
    main_tk = team.trekkers[0]
    hc_tk = team.trekkers[1]
    tl_tk = team.trekkers[2]
    for nm in main_tk.lv6_cores[:6]:
        State.owned_potentials.potentials.append(OwnedPotential(nm, 4, 6, Trekker(0, None, main_tk.name, True), "common"))
    for nm in hc_tk.lv6_cores:
        State.owned_potentials.potentials.append(OwnedPotential(nm, 3, 6, Trekker(1, None, hc_tk.name, False), "common"))
    State.owned_potentials.potentials.append(OwnedPotential(tl_tk.lv6_cores[0], 3, 6, Trekker(2, None, tl_tk.name, False), "rare"))

    # A) Unmarked card (重剑迅影) and forbidden card (光涟扩散) MUST be ignored; whitelisted opt (绝光庇护) picked!
    pick, rsn, _ = adapter.choose_potential_screen(
        [
            (1, hc_tk.name, "重剑迅影", 0, 2, "rare"),
            (1, hc_tk.name, "光涟扩散", 0, 2, "common"),
            (1, hc_tk.name, "绝光庇护", 0, 2, "common"),
        ],
        source="default", coins=1000, initial_coin=1000, refresh_count=0, refresh_cost=40, reserved_coin=180,
    )
    assert rsn == "picked" and pick == 2

    # Remove 绝光庇护 from owned for clean subsequent checks
    State.owned_potentials.potentials = [p for p in State.owned_potentials.potentials if p.name != "绝光庇护"]

    # B) Protect 0->3 while Lv.6 cores remain unopened and +3 quota < 10
    st.new_plus3_count = 5
    pick, rsn, _ = adapter.choose_potential_screen(
        [
            (1, hc_tk.name, "重剑迅影", 0, 2, "rare"),
            (1, hc_tk.name, "归刃散华", 0, 3, "common"),
        ],
        source="default", coins=1000, initial_coin=1000, refresh_count=0, refresh_cost=40, reserved_coin=180,
    )
    assert pick is None and rsn == "refresh"

    # Once +3 quota is exhausted (10/10), whitelisted 0->3 is allowed for sealing
    st.new_plus3_count = 10
    pick, rsn, _ = adapter.choose_potential_screen(
        [
            (1, hc_tk.name, "重剑迅影", 0, 2, "rare"),
            (1, hc_tk.name, "归刃散华", 0, 3, "common"),
        ],
        source="default", coins=1000, initial_coin=1000, refresh_count=0, refresh_cost=40, reserved_coin=180,
    )
    assert rsn == "picked" and pick == 1
    State.owned_potentials.potentials = [p for p in State.owned_potentials.potentials if p.name != "归刃散华"]
    st.new_plus3_count = 0

    # C) Higher optional rank beats lower rank; same rank prefers 0->2 over 0->1
    pick, rsn, _ = adapter.choose_potential_screen(
        [
            (1, hc_tk.name, "光流蓄锋", 0, 2, "common"),  # opt Lv.1
            (1, hc_tk.name, "归刃散华", 0, 1, "common"),  # opt Lv.3
        ],
        source="default", coins=1000, initial_coin=1000, refresh_count=0, refresh_cost=40, reserved_coin=180,
    )
    assert rsn == "picked" and pick == 1
    State.owned_potentials.potentials = [p for p in State.owned_potentials.potentials if p.name != "归刃散华"]

    pick, rsn, _ = adapter.choose_potential_screen(
        [
            (1, hc_tk.name, "余辉留温", 0, 1, "common"),  # opt Lv.1, 0->1
            (1, hc_tk.name, "光流蓄锋", 0, 2, "common"),  # opt Lv.1, 0->2
        ],
        source="default", coins=1000, initial_coin=1000, refresh_count=0, refresh_cost=40, reserved_coin=180,
    )
    assert rsn == "picked" and pick == 1
    State.owned_potentials.potentials = [p for p in State.owned_potentials.potentials if p.name != "光流蓄锋"]

    # D) Once ALL team cores are opened, sealing MUST turn OFF to avoid enhance-pool dilution
    State.owned_potentials.potentials.append(
        OwnedPotential(main_tk.lv6_cores[6], 3, 6, Trekker(0, None, main_tk.name, True), "common")
    )
    pick, rsn, _ = adapter.choose_potential_screen(
        [
            (1, hc_tk.name, "光流蓄锋", 0, 2, "common"),
            (1, hc_tk.name, "绝光庇护", 0, 2, "common"),
        ],
        source="default", coins=1000, initial_coin=1000, refresh_count=0, refresh_cost=40, reserved_coin=180,
    )
    assert pick is None and rsn == "refresh"


def test_event_ev_upgrades_e117_e127_e102_all_languages():
    import json
    import re

    # 1) All 5 regional event JSONs skip E117 (no Potential keyword) and gamble E118/E119 (with Potential)
    cfg_dir = Path(__file__).resolve().parents[1] / "files" / "agent" / "agent_config"
    samples = {
        "cn": ("辉光币或生命值发生随机变化！", "辉光币或生命值或潜能发生随机变化！", "获得30辉光币"),
        "tw": ("輝光幣或生命值隨機發生變化！", "輝光幣或生命值或潛能隨機發生變化！", "獲得30輝光幣"),
        "en": ("Coins or HP randomly changes!", "Coins or Potential randomly changes!", "Obtain 30 Coins"),
        "jp": ("コインまたはHPがランダムで変動する！", "コインまたは素質がランダムで変動する！", "コインを30枚獲得する"),
        "kr": ("코인 또는 HP 랜덤 변화!", "코인 또는 잠재력 랜덤 변화!", "30 코인 획득"),
    }
    for lang, (e117_txt, e118_txt, coin30_txt) in samples.items():
        rules = json.loads((cfg_dir / f"ascension_event_universal650_{lang}.json").read_text(encoding="utf-8"))
        # Rule 4d must NOT match E117, MUST match E118
        r4d = next(r for r in rules if "4d" in r.get("description", ""))
        assert not any(re.search(p, e117_txt) for p in r4d["consequences"]), f"{lang} 4d falsely matched E117"
        assert any(re.search(p, e118_txt) for p in r4d["consequences"]), f"{lang} 4d missed E118"
        # Rule 2 must have custom u650_pick_free_potential
        r2 = next(r for r in rules if "2 " in r.get("description", "") or "2 無料" in r.get("description", "") or "2 免费" in r.get("description", "") or "2 免費" in r.get("description", "") or "2 무료" in r.get("description", ""))
        assert r2.get("custom") == "u650_pick_free_potential"
        # Fallback rule 9 must match +30c
        r9 = rules[-1]
        assert any(re.search(p, coin30_txt) for p in r9["consequences"]), f"{lang} fallback missed +30c"

    # 2) Live ProductionPolicyAdapter verification for E117, E127, and E102
    bootstrap_auto_tower_ex()
    from custom.climb_tower.climb_tower_potential.context import Trekker
    from custom.climb_tower.climb_tower_potential.state import OwnedPotential

    team = load_team_from_share_code("balanced_444")
    adapter = ProductionPolicyAdapter()
    adapter.start_run(
        team,
        PolicyOverrides(enable_ceiling_core=False, max_refresh_general=5, max_refresh_specified_drink=3),
        starting_notes=dict(team.starting_notes),
        ocr_seed=0,
    )
    State = adapter.pot_state

    # Legacy mode: E117 picks +30c (idx 1); E118 picks gamble (idx 0)
    assert adapter.choose_event_choice("117", [("赌", "辉光币或生命值发生随机变化！"), ("拿30", "获得30辉光币")], 800, dict(team.starting_notes)) == 1
    assert adapter.choose_event_choice("118", [("赌", "辉光币或生命值或潜能发生随机变化！"), ("拿30", "获得30辉光币")], 800, dict(team.starting_notes)) == 0

    # E127: while supports unfinished -> takes free support potential (idx 0)
    m_tk, a1_tk, a2_tk = team.trekkers
    State.owned_potentials.potentials.append(OwnedPotential(m_tk.lv6_cores[0], 3, 6, Trekker(0, None, m_tk.name, True), "common"))
    assert adapter.choose_event_choice("e127", [("援护", "获得1个援护潜能"), ("音符", "获得5个随机音符")], 800, dict(team.starting_notes)) == 0

    # Once both supports are maxed (gap == 0), E127 switches to 5 free notes (idx 1),
    # and E102 switches to 160c main (idx 1) when coins>=160 or +30c (idx 3) when coins<160!
    for nm in a1_tk.lv6_cores:
        State.owned_potentials.potentials.append(OwnedPotential(nm, 6, 6, Trekker(1, None, a1_tk.name, False), "common"))
    for nm in a2_tk.lv6_cores:
        State.owned_potentials.potentials.append(OwnedPotential(nm, 6, 6, Trekker(2, None, a2_tk.name, False), "common"))
    assert adapter.choose_event_choice("e127", [("援护", "获得1个援护潜能"), ("音符", "获得5个随机音符")], 800, dict(team.starting_notes)) == 1
    e102_choices = [
        ("援护", "消耗120辉光币，获得1个援护潜能"),
        ("主控", "消耗160辉光币，获得1个主控潜能"),
        ("稀有", "消耗200辉光币，获得1个稀有潜能"),
        ("拿30", "获得30辉光币"),
    ]
    assert adapter.choose_event_choice("102", e102_choices, 500, dict(team.starting_notes)) == 1
    assert adapter.choose_event_choice("102", e102_choices, 140, dict(team.starting_notes)) == 3

    # 3) Default CeilingCore (enable_ceiling_core=True): upper-tail E117 gambles for +100c ceiling,
    #    E121 buys guaranteed 100c potential, and E127 takes support potential until BOTH cores & optionals are maxed!
    adapter.start_run(team, PolicyOverrides(enable_ceiling_core=True), starting_notes=dict(team.starting_notes), ocr_seed=0)
    assert adapter.choose_event_choice("117", [("赌", "辉光币或生命值发生随机变化！"), ("拿30", "获得30辉光币")], 800, dict(team.starting_notes)) == 0
    assert adapter.choose_event_choice("121", [("买", "消耗100辉光币，获得1个潜能"), ("赌", "50%恢复30%生命，50%概率获得1个潜能")], 800, dict(team.starting_notes)) == 0


def test_9000_cliff_note_cap_guard():
    bootstrap_auto_tower_ex()
    from custom.climb_tower.auto_tower_ex.shop_strategy import _should_cap_surplus_notes_for_9k
    from custom.climb_tower.climb_tower_potential.context import Trekker
    from custom.climb_tower.climb_tower_potential.state import OwnedPotential
    from custom.climb_tower.climb_tower_shop.context import ShopContext

    team = load_team_from_share_code("water_553")
    adapter = ProductionPolicyAdapter()
    adapter.start_run(team, PolicyOverrides(enable_9k_note_cap=True), starting_notes=dict(team.starting_notes), ocr_seed=0)
    st = adapter.u650_state
    State = adapter.pot_state
    st.shop_visits = 4

    # High note counts (projected >= 9180) + unfinished cores -> MUST cap surplus notes!
    rich_notes = {m: 40 for m in team.core_note_ids}
    adapter.sync_notes(rich_notes, verified=True)
    for si, tk in enumerate(team.trekkers):
        for nm in tk.lv6_cores:
            State.owned_potentials.potentials.append(OwnedPotential(nm, 5, 6, Trekker(si, None, tk.name, si == 0), "common"))
    sd = ShopContext(adapter._shop_params)
    sd.melodies.update_from_count_dict(rich_notes)
    prog = adapter.core_progress()
    assert _should_cap_surplus_notes_for_9k(sd, prog, set(team.core_note_ids)) is True

    # Low note counts (projected < 9180) -> MUST NOT cap!
    poor_notes = {m: 5 for m in team.core_note_ids}
    adapter.sync_notes(poor_notes, verified=True)
    sd.melodies.update_from_count_dict(poor_notes)
    assert _should_cap_surplus_notes_for_9k(sd, prog, set(team.core_note_ids)) is False

    # Once cores are fully graduated (all Lv.6), MUST NOT cap even with high notes!
    adapter.sync_notes(rich_notes, verified=True)
    sd.melodies.update_from_count_dict(rich_notes)
    for p in State.owned_potentials.potentials:
        p.level = 6
    prog_grad = adapter.core_progress()
    assert _should_cap_surplus_notes_for_9k(sd, prog_grad, set(team.core_note_ids)) is False


def test_balanced_12f_checkpoint_budget_progress_and_guards():
    bootstrap_auto_tower_ex()
    from custom.climb_tower.auto_tower_ex.progress import _evaluate_12f_checkpoint_universal
    from custom.climb_tower.climb_tower_potential.context import Trekker
    from custom.climb_tower.climb_tower_potential.state import OwnedPotential

    team = load_team_from_share_code("balanced_444", forbidden=("拼刃横扫",))
    adapter = ProductionPolicyAdapter()
    adapter.start_run(
        team,
        PolicyOverrides(enable_ceiling_core=False, enable_12f_abort=True, god_roll_mode=True),
        starting_notes=dict(team.starting_notes),
        ocr_seed=0,
    )
    st = adapter.u650_state
    State = adapter.pot_state
    # 12 cores -> max_core_pts = 72, min_budget_progress = 72 * 0.34 = 24.48

    # 1) Strong potential progress (27 lv) + lower coins (1800, spent at F5!) + modest notes (70) -> MUST PASS!
    #    eff_prog=27, coin_adj=(1800-2100)/150=-2.0, note_pen=(75-70)/20=0.25 => budget=24.75 >= 24.48
    st.note_counts = {m: 0 for m in team.core_note_ids}
    st.note_counts[team.core_note_ids[0]] = 70
    State.owned_potentials.potentials = [
        OwnedPotential(team.trekkers[0].lv6_cores[i], 3, 6, Trekker(0, None, team.trekkers[0].name, True), "common")
        for i in range(4)
    ] + [
        OwnedPotential(team.trekkers[1].lv6_cores[i], 3, 6, Trekker(1, None, team.trekkers[1].name, False), "common")
        for i in range(4)
    ] + [
        OwnedPotential(team.trekkers[2].lv6_cores[0], 3, 6, Trekker(2, None, team.trekkers[2].name, False), "common")
    ]
    abort, reason, metrics = _evaluate_12f_checkpoint_universal(1800, bag_notes_verified=True)
    assert abort is False, f"Strong-progress F5-invested run should pass, got: {reason}"
    assert metrics["budget_progress"] == pytest.approx(24.75, abs=0.05)

    # When bag_notes_verified=False (e.g. 27B discless), note penalty is skipped cleanly -> budget = 25.0
    abort_nv, _, metrics_nv = _evaluate_12f_checkpoint_universal(1800, bag_notes_verified=False)
    assert abort_nv is False
    assert metrics_nv["budget_progress"] == pytest.approx(25.0, abs=0.05)

    # 2) Weak potential progress (18 lv) + mediocre coins (2100) -> budget=18.0 < 24.48 -> MUST ABORT!
    State.owned_potentials.potentials = [
        OwnedPotential(team.trekkers[0].lv6_cores[i], 3, 6, Trekker(0, None, team.trekkers[0].name, True), "common")
        for i in range(3)
    ] + [
        OwnedPotential(team.trekkers[1].lv6_cores[i], 3, 6, Trekker(1, None, team.trekkers[1].name, False), "common")
        for i in range(3)
    ]
    st.note_counts = {m: 25 for m in team.core_note_ids}  # sum = 100 (zero note penalty)
    abort2, reason2, metrics2 = _evaluate_12f_checkpoint_universal(2100, bag_notes_verified=True)
    assert abort2 is True
    assert "综合进度偏低" in reason2
    assert metrics2["budget_progress"] == pytest.approx(18.0, abs=0.05)

    # 3) Same weak progress (18 lv) if potentials_reliable is False -> MUST NOT false-kill!
    st.potentials_reliable = False
    abort3, _, _ = _evaluate_12f_checkpoint_universal(2100, bag_notes_verified=True)
    assert abort3 is False
    st.potentials_reliable = True

    # 4) Forbidden trap card ALWAYS aborts even if potential progress & coins are huge!
    State.owned_potentials.potentials = [
        OwnedPotential(nm, 6, 6, Trekker(si, None, tk.name, si == 0), "common")
        for si, tk in enumerate(team.trekkers)
        for nm in tk.lv6_cores
    ] + [
        OwnedPotential("拼刃横扫", 1, 0, Trekker(0, None, team.trekkers[0].name, True), "common")
    ]
    abort4, reason4, _ = _evaluate_12f_checkpoint_universal(2600, bag_notes_verified=True)
    assert abort4 is True
    assert "误抓禁抓陷阱卡" in reason4


def test_owned_plus2_donor_beats_plus1_core_all_floors_and_lv1_must():
    bootstrap_auto_tower_ex()
    from custom.climb_tower.climb_tower_potential.context import Trekker
    from custom.climb_tower.climb_tower_potential.state import OwnedPotential

    # Fire 4/4/4 preset with Lv.1+♥ must-have (优势火力) on 猫眼 and optional (渡火轮回) on 紫槿
    fire_code = "AAAAcgAAAHkAAAB+MAbA7ADNsAMAAMwGGAGBtwAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAADFG44glEA="
    team = load_team_from_share_code(fire_code, lang="cn")
    adapter = ProductionPolicyAdapter()
    adapter.start_run(team, PolicyOverrides(), starting_notes=dict(team.starting_notes), ocr_seed=0)
    st = adapter.u650_state
    State = adapter.pot_state

    main_tk, a1_tk, a2_tk = team.trekkers
    assert "优势火力" in main_tk.lv1_must_have
    opt_name = a2_tk.optionals[0][0]
    core_a = main_tk.lv6_cores[0]
    core_b = a1_tk.lv6_cores[0]

    def reset_owned(core_a_lv: int = 5, must_lv: int = 2, opt_lv: int = 2) -> None:
        pots = [
            OwnedPotential(core_a, core_a_lv, 6, Trekker(0, None, main_tk.name, True), "common"),
            OwnedPotential(core_b, 3, 6, Trekker(1, None, a1_tk.name, False), "common"),
        ]
        if must_lv > 0:
            pots.append(OwnedPotential("优势火力", must_lv, 1, Trekker(0, None, main_tk.name, True), "common"))
        if opt_lv > 0:
            pots.append(OwnedPotential(opt_name, opt_lv, 1, Trekker(2, None, a2_tk.name, False), "common"))
        State.owned_potentials.potentials = pots

    st.shop_visits = 2  # Early floor (F12 shop, visits=2, NOT late 19F/20F)

    # 1) Early floor enhance: owned optional +2 (2->4, gain=2) MUST beat owned core +1 (5->6)
    reset_owned(core_a_lv=5, must_lv=2, opt_lv=2)
    idx1, reason1, _ = adapter.choose_potential_screen(
        [
            (0, main_tk.name, core_a, 5, 6, "common"),
            (2, a2_tk.name, opt_name, 2, 4, "common"),
        ],
        source="enhance",
        coins=1800,
        initial_coin=1800,
        refresh_count=0,
        refresh_cost=-1,
        reserved_coin=0,
    )
    assert reason1 == "picked" and idx1 == 1

    # 2) Early floor enhance: owned Lv.1+♥ must-have +2 (优势火力 2->4, gain=2) MUST beat owned core +1 (5->6)
    reset_owned(core_a_lv=5, must_lv=2, opt_lv=2)
    idx2, reason2, _ = adapter.choose_potential_screen(
        [
            (0, main_tk.name, core_a, 5, 6, "common"),
            (0, main_tk.name, "优势火力", 2, 4, "common"),
        ],
        source="enhance",
        coins=1800,
        initial_coin=1800,
        refresh_count=0,
        refresh_cost=-1,
        reserved_coin=0,
    )
    assert reason2 == "picked" and idx2 == 1

    # 3) Guard: unowned optional 0->2 (only +1 transferable net gain) MUST NOT beat owned core +1!
    reset_owned(core_a_lv=3, must_lv=1, opt_lv=0)
    idx3, reason3, _ = adapter.choose_potential_screen(
        [
            (0, main_tk.name, core_a, 3, 4, "common"),
            (2, a2_tk.name, opt_name, 0, 2, "common"),
        ],
        source="default",
        coins=1800,
        initial_coin=1800,
        refresh_count=1,
        refresh_cost=120,
        reserved_coin=1800,
    )
    assert reason3 == "picked" and idx3 == 0

    # 4) Guard: when donor cap is already full (surplus >= 5), owned +2 donor yields gain=0 -> MUST pick core +1!
    reset_owned(core_a_lv=5, must_lv=5, opt_lv=3)  # surplus = 4 + 2 = 6 >= 5
    idx4, reason4, _ = adapter.choose_potential_screen(
        [
            (0, main_tk.name, core_a, 5, 6, "common"),
            (2, a2_tk.name, opt_name, 3, 5, "common"),
        ],
        source="enhance",
        coins=1800,
        initial_coin=1800,
        refresh_count=0,
        refresh_cost=-1,
        reserved_coin=0,
    )
    assert reason4 == "picked" and idx4 == 0


def test_heart_lv6_same_tier_tiebreak_without_cross_span_override():
    bootstrap_auto_tower_ex()
    from custom.climb_tower.climb_tower_potential.context import Trekker
    from custom.climb_tower.climb_tower_potential.state import OwnedPotential

    team = load_team_from_share_code("dark_5note")
    assert team.has_lv6_tier_split is True
    main_tk = team.trekkers[0]
    assert main_tk.lv6_t0 and main_tk.lv6_t1
    t0_name = main_tk.lv6_t0[0]
    t1_name = main_tk.lv6_t1[0]

    # 1) All Lv.6 rules use flat base priorities (no 4 / 7 / 8 tier-split penalty)
    prios = {r.get("priority") for r in team.priority_list if r.get("priority") is not None}
    assert 4 not in prios and 7 not in prios and 8 not in prios

    adapter = ProductionPolicyAdapter()
    adapter.start_run(team, PolicyOverrides(), starting_notes=dict(team.starting_notes), ocr_seed=0)
    st = adapter.u650_state
    State = adapter.pot_state

    # 2) Opening cross-span: unmarked T1 0->3 MUST beat heart-marked T0 0->2!
    State.owned_potentials.potentials = []
    idx_open_cross, r1, _ = adapter.choose_potential_screen(
        [
            (0, main_tk.name, t0_name, 0, 2, "common"),
            (0, main_tk.name, t1_name, 0, 3, "common"),
        ],
        source="default",
        coins=1000,
        initial_coin=1000,
        refresh_count=0,
        refresh_cost=40,
        reserved_coin=0,
    )
    assert r1 == "picked" and idx_open_cross == 1

    # 3) Opening same-span tie-break: heart-marked T0 0->3 MUST beat unmarked T1 0->3!
    State.owned_potentials.potentials = []
    idx_open_tie, r2, _ = adapter.choose_potential_screen(
        [
            (0, main_tk.name, t1_name, 0, 3, "common"),
            (0, main_tk.name, t0_name, 0, 3, "common"),
        ],
        source="default",
        coins=1000,
        initial_coin=1000,
        refresh_count=0,
        refresh_cost=40,
        reserved_coin=0,
    )
    assert r2 == "picked" and idx_open_tie == 1

    # 4) Upgrading cross-span: unmarked T1 +2 (2->4) MUST beat heart-marked T0 +1 (2->3)!
    State.owned_potentials.potentials = [
        OwnedPotential(t0_name, 2, 6, Trekker(0, None, main_tk.name, True), "common"),
        OwnedPotential(t1_name, 2, 6, Trekker(0, None, main_tk.name, True), "common"),
    ]
    idx_upg_cross, r3, _ = adapter.choose_potential_screen(
        [
            (0, main_tk.name, t0_name, 2, 3, "common"),
            (0, main_tk.name, t1_name, 2, 4, "common"),
        ],
        source="default",
        coins=1000,
        initial_coin=1000,
        refresh_count=0,
        refresh_cost=40,
        reserved_coin=0,
    )
    assert r3 == "picked" and idx_upg_cross == 1

    # 5) Upgrading & enhance same-span tie-break: heart-marked T0 +2 MUST beat unmarked T1 +2!
    for src in ("default", "enhance"):
        State.owned_potentials.potentials = [
            OwnedPotential(t0_name, 2, 6, Trekker(0, None, main_tk.name, True), "common"),
            OwnedPotential(t1_name, 2, 6, Trekker(0, None, main_tk.name, True), "common"),
        ]
        idx_tie, r_tie, _ = adapter.choose_potential_screen(
            [
                (0, main_tk.name, t1_name, 2, 4, "common"),
                (0, main_tk.name, t0_name, 2, 4, "common"),
            ],
            source=src,
            coins=1000,
            initial_coin=1000,
            refresh_count=0,
            refresh_cost=-1 if src == "enhance" else 40,
            reserved_coin=0,
        )
        assert r_tie == "picked" and idx_tie == 1

    # 6) +3 quota guard: unmarked T1 0->3 MUST NOT be blocked even when remaining +3 <= unopened T0!
    State.owned_potentials.potentials = []
    st.new_plus3_count = 9  # only 1 +3 quota left while multiple T0 cores remain unopened
    idx_p3, r_p3, _ = adapter.choose_potential_screen(
        [
            (0, main_tk.name, t1_name, 0, 3, "common"),
        ],
        source="default",
        coins=1000,
        initial_coin=1000,
        refresh_count=0,
        refresh_cost=40,
        reserved_coin=0,
    )
    assert r_p3 == "picked" and idx_p3 == 0


def test_lv1_must_have_plus3_allowed_when_donor_gain_full_and_guarded():
    bootstrap_auto_tower_ex()
    from custom.climb_tower.climb_tower_potential.context import Trekker
    from custom.climb_tower.climb_tower_potential.state import OwnedPotential

    fire_code = "AAAAcgAAAHkAAAB+MAbA7ADNsAMAAMwGGAGBtwAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAADFG44glEA="
    team = load_team_from_share_code(fire_code, lang="cn")
    adapter = ProductionPolicyAdapter()
    adapter.start_run(
        team,
        PolicyOverrides(enable_ceiling_core=False, max_refresh_general=5, max_refresh_specified_drink=3),
        starting_notes=dict(team.starting_notes),
        ocr_seed=0,
    )
    st = adapter.u650_state
    State = adapter.pot_state

    main_tk, a1_tk, a2_tk = team.trekkers
    assert "优势火力" in main_tk.lv1_must_have
    core_m = main_tk.lv6_cores[0]
    core_a = a1_tk.lv6_cores[0]
    opt_name = a2_tk.optionals[0][0]

    # 1) Normal state with opened core gap >= 2 and spare donor room -> Lv.1+♥ 0->3 MUST be picked (NOT refreshed)!
    State.owned_potentials.potentials = [
        OwnedPotential(core_m, 3, 6, Trekker(0, None, main_tk.name, True), "common"),
    ]
    idx1, r1, _ = adapter.choose_potential_screen(
        [
            (0, main_tk.name, "优势火力", 0, 3, "common"),
            (0, main_tk.name, core_m, 3, 4, "common"),
        ],
        source="default",
        coins=1200,
        initial_coin=1200,
        refresh_count=0,
        refresh_cost=40,
        reserved_coin=0,
    )
    assert r1 == "picked" and idx1 == 0

    # 2) Same-screen Lv.6 0->2 STILL beats Lv.1+♥ 0->3!
    State.owned_potentials.potentials = [
        OwnedPotential(core_m, 3, 6, Trekker(0, None, main_tk.name, True), "common"),
    ]
    idx2, r2, _ = adapter.choose_potential_screen(
        [
            (0, main_tk.name, "优势火力", 0, 3, "common"),
            (1, a1_tk.name, core_a, 0, 2, "common"),
        ],
        source="default",
        coins=1200,
        initial_coin=1200,
        refresh_count=0,
        refresh_cost=40,
        reserved_coin=0,
    )
    assert r2 == "picked" and idx2 == 1

    # 3) Guard: when 5-pt donor cap has < 2 room left (surplus=4 -> donor_gain=1 < 2), Lv.1+♥ 0->3 MUST be blocked/refreshed!
    State.owned_potentials.potentials = [
        OwnedPotential(core_m, 3, 6, Trekker(0, None, main_tk.name, True), "common"),
        OwnedPotential(opt_name, 5, 1, Trekker(2, None, a2_tk.name, False), "common"),  # +4 surplus
    ]
    idx3, r3, _ = adapter.choose_potential_screen(
        [
            (0, main_tk.name, "优势火力", 0, 3, "common"),
        ],
        source="default",
        coins=1200,
        initial_coin=1200,
        refresh_count=0,
        refresh_cost=40,
        reserved_coin=0,
    )
    assert idx3 is None and r3 == "refresh"

    # 4) Guard: in hypercarry_full_mode while main still misses a core, Lv.1+♥ 0->3 stays blocked!
    State.owned_potentials.potentials = [
        OwnedPotential(core_m, 3, 6, Trekker(0, None, main_tk.name, True), "common"),
    ]
    st.hypercarry_full_mode = True
    try:
        idx4, r4, _ = adapter.choose_potential_screen(
            [
                (0, main_tk.name, "优势火力", 0, 3, "common"),
            ],
            source="default",
            coins=1200,
            initial_coin=1200,
            refresh_count=0,
            refresh_cost=40,
            reserved_coin=0,
        )
        assert idx4 is None and r4 == "refresh"
    finally:
        st.hypercarry_full_mode = False


def test_visible_plus3_cliff_guard_blocks_1_slot_buffer_and_allows_2_slot_buffer():
    bootstrap_auto_tower_ex()
    from custom.climb_tower.climb_tower_potential.context import Trekker
    from custom.climb_tower.climb_tower_potential.state import OwnedPotential

    fire_code = "AAAAcgAAAHkAAAB+MAbA7ADNsAMAAMwGGAGBtwADRDYAA0QNAANEAwAAAAAAAAAAAAAAAADFG44glEA="
    team = load_team_from_share_code(fire_code, lang="cn")
    adapter = ProductionPolicyAdapter()
    adapter.start_run(
        team,
        PolicyOverrides(enable_ceiling_core=False, max_refresh_general=5, max_refresh_specified_drink=3),
        starting_notes=dict(team.starting_notes),
        ocr_seed=0,
    )
    st = adapter.u650_state
    State = adapter.pot_state

    _, _, a2_tk = team.trekkers
    # Support role (5 regular slots) with 4 Lv.6 cores: open 3 cores + 1 missing -> free_slots=2, free-missing=1 (<2!)
    assert len(a2_tk.lv6_cores) == 4 and a2_tk.optionals
    opt_a2 = a2_tk.optionals[0][0]
    State.owned_potentials.potentials = [
        OwnedPotential(a2_tk.lv6_cores[0], 3, 6, Trekker(2, None, a2_tk.name, False), "common"),
        OwnedPotential(a2_tk.lv6_cores[1], 3, 6, Trekker(2, None, a2_tk.name, False), "common"),
        OwnedPotential(a2_tk.lv6_cores[2], 3, 6, Trekker(2, None, a2_tk.name, False), "common"),
    ]
    idx_blk, r_blk, _ = adapter.choose_potential_screen(
        [(2, a2_tk.name, opt_a2, 0, 3, "common")],
        source="default",
        coins=1200,
        initial_coin=1200,
        refresh_count=0,
        refresh_cost=40,
        reserved_coin=0,
    )
    assert idx_blk is None and r_blk == "refresh"
    assert "替补+3防卡池断崖" in st.plus3_rejection_reasons

    # Once all 4 cores on that role are opened (missing=0, free_slots=1), new optional 0->3 IS safe and picked!
    st.plus3_rejection_reasons.clear()
    State.owned_potentials.potentials.append(
        OwnedPotential(a2_tk.lv6_cores[3], 2, 6, Trekker(2, None, a2_tk.name, False), "common")
    )
    idx_ok, r_ok, _ = adapter.choose_potential_screen(
        [(2, a2_tk.name, opt_a2, 0, 3, "common")],
        source="default",
        coins=1200,
        initial_coin=1200,
        refresh_count=0,
        refresh_cost=40,
        reserved_coin=0,
    )
    assert r_ok == "picked" and idx_ok == 0

    # Role with >=2 free buffer after reserving missing cores (wind_534 assist1: 3 cores, 1 opened + 2 missing -> free=4, 4-2=2>=2) -> allowed!
    wind_code = "AAAApgAAAIkAAAB7zbAjAAbDiAMMAKGGwYwAtwADRDgAA0P/AANEKwADRDkAA0PyAAND9QDF6hQoWIA="
    team_w = load_team_from_share_code(wind_code, lang="cn")
    adapter.start_run(
        team_w,
        PolicyOverrides(enable_ceiling_core=False, max_refresh_general=5, max_refresh_specified_drink=3),
        starting_notes=dict(team_w.starting_notes),
        ocr_seed=0,
    )
    a1_w = team_w.trekkers[1]
    assert len(a1_w.lv6_cores) == 3 and a1_w.optionals
    State.owned_potentials.potentials = [
        OwnedPotential(a1_w.lv6_cores[0], 3, 6, Trekker(1, None, a1_w.name, False), "common"),
    ]
    idx_buf, r_buf, _ = adapter.choose_potential_screen(
        [(1, a1_w.name, a1_w.optionals[0][0], 0, 3, "common")],
        source="default",
        coins=1200,
        initial_coin=1200,
        refresh_count=0,
        refresh_cost=40,
        reserved_coin=0,
    )
    assert r_buf == "picked" and idx_buf == 0


def test_hf_low_core_9k_bypass_only_applies_to_tier1_below_9180():
    bootstrap_auto_tower_ex()
    import types
    import custom.climb_tower.auto_tower_ex.shop_strategy as ss_mod

    # 1) Low-core 10-core team (light_721, base_note_tier=1): F19/F20P1 below 9180 bypasses harmony_floor
    team_l = load_team_from_share_code("light_721", lang="cn")
    adapter = ProductionPolicyAdapter()
    adapter.start_run(team_l, PolicyOverrides(enable_harmony_floor=True), starting_notes=dict(team_l.starting_notes), ocr_seed=0)
    st = adapter.u650_state
    assert st.base_note_tier == 1
    st.shop_visits = 3
    st.bag_notes_verified = True
    st.verified_note_ids = set(st.core_note_ids)
    low_mel = {mid: types.SimpleNamespace(count=20) for mid in st.core_note_ids}
    data_f19 = types.SimpleNamespace(shop_type="regular", should_refresh=False, melodies=low_mel)
    assert ss_mod._should_bypass_harmony_floor_for_low_core_9k(data_f19, set(st.core_note_ids)) is True

    # Once notes are abundant (proj >= 9180), harmony_floor stays active!
    high_mel = {mid: types.SimpleNamespace(count=65) for mid in st.core_note_ids}
    data_high = types.SimpleNamespace(shop_type="regular", should_refresh=False, melodies=high_mel)
    assert ss_mod._should_bypass_harmony_floor_for_low_core_9k(data_high, set(st.core_note_ids)) is False

    # 2) 12-core team (balanced_444, base_note_tier=2): NEVER bypasses harmony_floor even with low notes
    team_b = load_team_from_share_code("balanced_444", lang="cn")
    adapter.start_run(team_b, PolicyOverrides(enable_harmony_floor=True), starting_notes=dict(team_b.starting_notes), ocr_seed=0)
    assert st.base_note_tier == 2
    st.shop_visits = 3
    st.bag_notes_verified = True
    st.verified_note_ids = set(st.core_note_ids)
    low_mel_b = {mid: types.SimpleNamespace(count=20) for mid in st.core_note_ids}
    data_b = types.SimpleNamespace(shop_type="regular", should_refresh=False, melodies=low_mel_b)
    assert ss_mod._should_bypass_harmony_floor_for_low_core_9k(data_b, set(st.core_note_ids)) is False


def test_universal_disc_atk_weights_and_9k_safe_gacha_harmony_priority():
    bootstrap_auto_tower_ex()
    import types
    import custom.climb_tower.auto_tower_ex.harmony as hm
    import custom.climb_tower.auto_tower_ex.shop_strategy as ss_mod
    from custom.climb_tower.auto_tower_ex.discs import _disc_atk_to_harmony_weight

    assert _disc_atk_to_harmony_weight(981) == 3
    assert _disc_atk_to_harmony_weight(932) == 2
    assert _disc_atk_to_harmony_weight(883) == 1
    assert _disc_atk_to_harmony_weight(654) == 0
    assert _disc_atk_to_harmony_weight(0) == 1

    # Verify live catalog loads exact [3,3,3,3,1,1] for Fire (2x981 + 1x883 一发破的)
    fire_code = "AAAAcgAAAHkAAAB+MAbA7ADNsAMAAMwGGAGBtwADRDYAA0QNAANEAwAAAAAAAAAAAAAAAADFG44glEA="
    team_f = load_team_from_share_code(fire_code, lang="cn")
    adapter = ProductionPolicyAdapter()
    adapter.start_run(team_f, PolicyOverrides(), starting_notes=dict(team_f.starting_notes), ocr_seed=0)
    assert adapter.u650_state.harmony_weights == [3, 3, 3, 3, 1, 1]

    # Synthetic 3-harmony test: H0 (981, w=3) needs ignis; H1 & H2 (883, w=1) need ult
    spec = [
        ("LimH", [(1, {"melody_of_ignis": 10}), (2, {"melody_of_ignis": 25})]),
        ("FreeH1", [(1, {"melody_of_ultimate": 10}), (2, {"melody_of_ultimate": 20})]),
        ("FreeH2", [(1, {"melody_of_ultimate": 10}), (2, {"melody_of_ultimate": 20})]),
    ]
    weights = [3, 1, 1]
    # Stock: ignis=10 (Lv.1, needs +15 for Lv.2), ult=10 (Lv.1+Lv.1, needs +10 for Lv.2+Lv.2 -> +2 total levels!), stamina=15
    counts = {"melody_of_ignis": 10, "melody_of_ultimate": 10, "melody_of_stamina": 15}

    # Case A: Below 9000 unless we grab +2 free levels (base=8400 -> 4 lvs=8880<9000, 5 lvs=9000>=9000) -> MUST secure 9000!
    plan_rb = hm._plan_note_edit(counts, spec, harmony_weights=weights, base_score_no_h=8400)
    assert plan_rb.levels == 5 and plan_rb.changes.get("melody_of_ultimate", 0) == 10

    # Case B: Already >= 9000 with 4 levels (base=8520 -> 4 lvs=9000>=9000) -> upgrades 981 LimH to Lv.2 instead of FreeH1/H2!
    plan_lim = hm._plan_note_edit(counts, spec, harmony_weights=weights, base_score_no_h=8520)
    assert plan_lim.levels == 4 and plan_lim.changes.get("melody_of_ignis", 0) == 15

    # Case C: F20P2 _select_final_notes skips buying pure 883 Lv.1->2 pack once 9000 is already locked,
    # while still buying 981 Lv.1->2 pack!
    st = adapter.u650_state
    st.harmonies_spec = spec
    st.harmony_weights = weights
    st.effective_note_tier = 2
    st.shop_tier_locked_on_page = True
    # Graduated reg = 12*6 + 1 = 73 -> 73*60 + 1080 = 5460; spread notes <=99 each so base_score_no_h >= 9000!
    f20_counts_low = {"melody_of_ignis": 10, "melody_of_ultimate": 10, "melody_of_stamina": 99}
    f20_counts_high = {
        "melody_of_ignis": 10,
        "melody_of_ultimate": 10,
        "melody_of_stamina": 99,
        "melody_of_pummel": 99,
        "melody_of_luck": 50,
    }
    free_item = types.SimpleNamespace(internal_name="melody_of_ultimate", display_name="绝招之音", quantity=10, price=180, grid_num=1)
    lim_item = types.SimpleNamespace(internal_name="melody_of_ignis", display_name="火之音", quantity=15, price=200, grid_num=2)
    # Below 9000: free pack IS bought to help reach Rainbow 9000
    assert ss_mod._select_final_notes([free_item], f20_counts_low, budget=500) is free_item
    # Already >= 9000: pure 883 Lv.1->2 pack is skipped; 981 Lv.1->2 pack IS bought!
    assert ss_mod._select_final_notes([free_item], f20_counts_high, budget=500) is None
    picked = ss_mod._select_final_notes([free_item, lim_item], f20_counts_high, budget=500)
    assert picked is lim_item


def test_settlement_panel_score_rank_cross_check_fixes_leading_digit_ocr_error():
    bootstrap_auto_tower_ex()
    from custom.climb_tower.auto_tower_ex.settlement import _validate_and_correct_panel_score

    # Live reported 8->3 misreads
    fixed1, msg1 = _validate_and_correct_panel_score(3685, 30)
    assert fixed1 == 8685 and "3685 -> 8685" in msg1

    fixed2, msg2 = _validate_and_correct_panel_score(3640, 29)
    assert fixed2 == 8640 and "3640 -> 8640" in msg2

    # 9->3 misread on Rainbow Lv.31
    fixed3, msg3 = _validate_and_correct_panel_score(3120, 31)
    assert fixed3 == 9120 and "3120 -> 9120" in msg3

    # Dropped leading '1' on 10k+ Rainbow Lv.35 (10450 -> 0450 -> 450)
    fixed4, msg4 = _validate_and_correct_panel_score(450, 35)
    assert fixed4 == 10450 and "450 -> 10450" in msg4

    # Already valid score must remain untouched
    ok_score, ok_msg = _validate_and_correct_panel_score(9150, 31)
    assert ok_score == 9150 and ok_msg == ""

    # Tiny noise (<100) must not be fabricated
    low_score, low_msg = _validate_and_correct_panel_score(42, 30)
    assert low_score == 42 and low_msg == ""


def test_exact_rare_indices_assist_starting_notes_and_post_core_optional_edit():
    # 1) Dark 59B with 3 real Ult-DMG assist discs (甜言蜜果 214014 + 空白的序章 214009 + 夏日午后的雨 214011)
    code = encode_share_code(
        [157, 145, 142],  # 花铃 / 乙叶 / 珂赛特
        [
            ([0, 1], [6, 6, 6, 0, 0, 0, 0, 0, 6, 0, 4, 0]),  # 4 Lv.6 + 1 mark-4 optional
            ([0, 1], [6, 6, 1, 0, 0, 0, 6, 6, 0, 0, 0, 0]),  # 4 Lv.6 + 1 Lv.1+♥ must-have (idx 2)
            ([0, 1], [6, 6, 0, 0, 0, 6, 0, 0, 6, 0, 6, 0]),
        ],
        main_disc_ids=[214057, 214045, 214058],
        assist_disc_ids=[214014, 214009, 214011],
        heart_marks=[[], [2], []],
    )
    team = load_team_from_share_code(code)
    assert team.has_explicit_assist_discs is True
    assert team.starting_notes == {
        "melody_of_pummel": 14,
        "melody_of_skill": 7,
        "melody_of_stamina": 21,
    }
    assert team.starting_notes.get("melody_of_umbra", 0) == 0
    assert team.starting_notes.get("melody_of_ultimate", 0) == 0
    assert team.harmony_weights == (3, 3, 3, 3, 1, 1)

    # Verify non-[0,3,6] CN rare normal pools are loaded accurately from catalog
    t_bal = load_team_from_share_code("balanced_444")
    cat_eye = t_bal.trekkers[0]
    assert cat_eye.name == "猫眼"
    assert cat_eye.rare_normals == frozenset(cat_eye.all_normals[i] for i in (1, 6, 7))

    # 2) Stage-B 5-pt potential edit: once all Lv.6 cores are maxed, 0-loss Lv.1+♥ surplus & off-preset junk
    #    transfer cleanly into unmaxed preset optionals without ever dropping donors below Lv.1!
    m_tk, a1_tk, a2_tk = team.trekkers
    opt_nm = m_tk.optionals[0][0]
    must1_nm = a1_tk.lv1_must_have[0]
    junk_nm = next(
        nm for nm in a2_tk.all_normals
        if nm not in a2_tk.lv6_cores and nm not in a2_tk.lv1_must_have and nm not in dict(a2_tk.optionals)
    )
    owned = {}
    for tk in team.trekkers:
        for nm in tk.lv6_cores:
            owned[(tk.name, nm)] = 6
    owned[(a1_tk.name, must1_nm)] = 4  # 0-loss donor: 3 surplus pts
    owned[(a2_tk.name, junk_nm)] = 3   # junk donor: 2 surplus pts
    owned[(m_tk.name, opt_nm)] = 1     # high-value main optional: needs 5 pts -> Lv.6

    edited, used, meta = solve_optimal_potential_edit(team, owned, max_points=5)
    assert used == 5
    assert meta["core_grad_edited"] is True
    assert meta["pot_edit_core_used"] == 0
    assert meta["pot_edit_opt_used"] == 5
    assert edited[(a1_tk.name, must1_nm)] == 1
    assert edited[(a2_tk.name, junk_nm)] == 1
    assert edited[(m_tk.name, opt_nm)] == 6
    assert sum(edited.values()) == sum(owned.values())


def test_ceiling_core_pity_trackers_knapsack_4star_discs_and_5lang_events():
    import types

    bootstrap_auto_tower_ex()
    from custom.climb_tower.auto_tower_ex.ceiling_core import (
        EconomyEngine,
        Pruner,
        build_ledger_from_runtime_state,
        update_enhance_streak_from_screen,
        update_observed_pity_from_screen,
    )
    from custom.climb_tower.auto_tower_ex.events import u650_ceiling_choose_event
    from custom.climb_tower.climb_tower_event.models import Choice, EventInfo
    from custom.climb_tower.climb_tower_potential.context import Trekker
    from custom.climb_tower.climb_tower_potential.state import OwnedPotential

    # 1) R4 (obs_P, obs_Q) pity belief transitions & +3 cap clearing
    p_lv1 = [types.SimpleNamespace(old_level=0, new_level=1)]
    p_lv2 = [types.SimpleNamespace(old_level=0, new_level=2)]
    p_lv3 = [types.SimpleNamespace(old_level=0, new_level=3)]
    assert update_observed_pity_from_screen(p_lv1, is_core=False, is_enhance=False, plus3_used=4, prev_p=False, prev_q=False) == (True, False)
    assert update_observed_pity_from_screen(p_lv2, is_core=False, is_enhance=False, plus3_used=4, prev_p=True, prev_q=False) == (False, True)
    assert update_observed_pity_from_screen(p_lv3, is_core=False, is_enhance=False, plus3_used=4, prev_p=False, prev_q=True) == (False, False)
    assert update_observed_pity_from_screen(p_lv2, is_core=False, is_enhance=False, plus3_used=10, prev_p=False, prev_q=False) == (False, False)

    # 2) Non-truncated enhance_streak_f: all old_level>=5 must NOT inflate streak_f
    all_lv5 = [types.SimpleNamespace(old_level=5, new_level=6) for _ in range(3)]
    low_lv = [types.SimpleNamespace(old_level=3, new_level=4)]
    proc_2 = [types.SimpleNamespace(old_level=3, new_level=5)]
    assert update_enhance_streak_from_screen(all_lv5, prev_plus2_used=2, prev_streak_f=1) == (2, 1)
    assert update_enhance_streak_from_screen(low_lv, prev_plus2_used=2, prev_streak_f=1) == (2, 2)
    assert update_enhance_streak_from_screen(proc_2, prev_plus2_used=2, prev_streak_f=2) == (3, 0)

    # 3) 4-star main discs (3 harmonies total >= 3) properly verify bag notes
    team = load_team_from_share_code("balanced_444")
    adapter = ProductionPolicyAdapter()
    adapter.start_run(team, PolicyOverrides(enable_ceiling_core=True), starting_notes=dict(team.starting_notes), ocr_seed=0)
    st = adapter.u650_state
    st.harmonies_spec = list(team.harmonies_spec[:3])
    st.harmony_weights = [0, 0, 0]
    adapter.sync_notes(dict(team.starting_notes), verified=True)
    assert st.bag_notes_verified is True

    # 4) F20 final-page 0-1 subset knapsack: 200c drink beats greedy 72c note when coins_now == 210
    st.harmonies_spec = list(team.harmonies_spec)
    st.harmony_weights = list(team.harmony_weights)
    st.shop_visits = 4
    st.shop_refresh_remaining_last = 0
    ledger_f20 = build_ledger_from_runtime_state(coins=210, in_shop=True, shop_type="final", shop_refresh_remaining=0)
    econ_f20 = EconomyEngine(ledger_f20)
    it_note = types.SimpleNamespace(internal_name=team.core_note_ids[0], quantity=5, price=72, bought=False, grid_num=1, trekker_specified=False)
    it_drink = types.SimpleNamespace(internal_name="potential_drink", quantity=1, price=200, bought=False, grid_num=2, trekker_specified=False)
    picked_f20 = econ_f20.select_best_shop_item([it_note, it_drink], coins_now=210, current_enh_cost=540, can_refresh_later=False)
    assert picked_f20 is it_drink

    # 5) 5-region (CN / TW / EN / JP / KR) u650_ceiling_choose_event integration + unknown-wallet safety
    e117_by_lang = {
        "cn": ("辉光币或生命值发生随机变化！", "获得30辉光币"),
        "tw": ("輝光幣或生命值隨機發生變化！", "獲得30輝光幣"),
        "en": ("Coins or HP randomly changes!", "Obtain 30 Coins"),
        "jp": ("コインまたはHPがランダムで変動する！", "コインを30枚獲得する"),
        "kr": ("코인 또는 HP 랜덤 변화!", "30 코인 획득"),
    }
    for lg, (g_cons, s_cons) in e117_by_lang.items():
        st.lang = lg
        ev = EventInfo(question="117", choices=[Choice(text="A", consequence=g_cons, box=[0, 0, 1, 1]), Choice(text="B", consequence=s_cons, box=[1, 0, 1, 1])])
        chosen_ch = u650_ceiling_choose_event(None, {}, ev, ev.choices)
        assert chosen_ch is ev.choices[0], f"{lg} E117 should pick upper-tail gamble"

    # Unknown wallet (context=None -> coins_read=-1) on a paid coin option safely returns None to fall back
    st.lang = "cn"
    ev_paid = EventInfo(
        question="121",
        choices=[
            Choice(text="买", consequence="消耗100辉光币，获得1个潜能", box=[0, 0, 1, 1]),
            Choice(text="赌", consequence="50%恢复30%生命，50%概率获得1个潜能", box=[1, 0, 1, 1]),
        ],
    )
    assert u650_ceiling_choose_event(None, {}, ev_paid, ev_paid.choices) is None

    # 6) Stage-B _core_progress(suggest=True) reports optional upgrade transfers & Pruner cold-start guard
    fire_code = "AAAAcgAAAHkAAAB+MAbA7ADNsAMAAMwGGAGBtwADRDYAA0QNAANEAwAAAAAAAAAAAAAAAADFG44glEA="
    team_fire = load_team_from_share_code(fire_code, lang="cn")
    adapter.start_run(team_fire, PolicyOverrides(enable_ceiling_core=True), starting_notes=dict(team_fire.starting_notes), ocr_seed=0)
    State = adapter.pot_state
    State.owned_potentials.potentials = []
    # Empty/cold-start owned potentials at 12F must NEVER false-abort
    ledger_empty = build_ledger_from_runtime_state(coins=500, in_shop=True, shop_type="regular")
    assert Pruner(ledger_empty).evaluate_12f(god_roll_mode=True)[0] is False

    # Populate all Lv.6 cores at Lv.6, Lv.1+♥ 优势火力 at Lv.4 (3 zero-loss donor pts), optional 渡火轮回 at Lv.2
    for si, tk in enumerate(team_fire.trekkers):
        for nm in tk.lv6_cores:
            State.owned_potentials.potentials.append(OwnedPotential(nm, 6, 6, Trekker(si, None, tk.name, si == 0), "common"))
    State.owned_potentials.potentials.append(OwnedPotential("优势火力", 4, 1, Trekker(0, None, team_fire.trekkers[0].name, True), "common"))
    opt_fire = team_fire.trekkers[2].optionals[0][0]
    State.owned_potentials.potentials.append(OwnedPotential(opt_fire, 2, 1, Trekker(2, None, team_fire.trekkers[2].name, False), "common"))
    prog_s = adapter.core_progress(suggest=True)
    assert prog_s.after_edit == 0
    assert prog_s.changes.get("优势火力") == -3
    assert prog_s.changes.get(opt_fire) == 3
    assert prog_s.retained_optional_levels == 5


def test_ceiling_core_shared_5pt_donor_cap_and_enhance_dominance():
    """Locked ground-truth regression tests for 2-stage shared 5-pt donor cap and Enhance dominance."""
    import copy

    bootstrap_auto_tower_ex()
    from custom.climb_tower.auto_tower_ex.ceiling_core import (
        CeilingLedger,
        ScreenOffer,
    )

    share_code = "AAAAfQAAAKAAAABrMCgYG4BdhsAABsGGGGAAtwADRAoAA0QnAANELgADRCgAA0QFAANEDwMAAV+bPAABX6A8AAFfojzFBU2BQAA="
    team = load_team_from_share_code(share_code, forbidden=())

    def _make_ledger(
        *,
        decoded_preset=None,
        owned_levels: dict[tuple[str, str], int],
        note_counts: dict[str, int],
        coins: int,
        shop_visits: int,
        in_shop: bool,
        shop_type: str,
        shop_refresh_remaining: int,
        pink_core_count: int,
        plus3_used: int,
        enhance_plus2_used: int,
    ) -> CeilingLedger:
        return CeilingLedger(
            decoded_preset=team.decoded_preset if decoded_preset is None else decoded_preset,
            forbidden_names=set(),
            harmonies_spec=team.harmonies_spec,
            harmony_weights=team.harmony_weights,
            master_note=team.master_melody,
            core_note_ids=team.core_note_ids,
            core_note_freq=team.core_note_freq,
            owned_levels=owned_levels,
            pink_core_count=pink_core_count,
            note_counts=note_counts,
            coins=coins,
            shop_visits=shop_visits,
            in_shop=in_shop,
            shop_type=shop_type,
            shop_refresh_remaining=shop_refresh_remaining,
            plus3_used=plus3_used,
            plus3_reliable=True,
            enhance_plus2_used=enhance_plus2_used,
            enhance_streak_f=0,
            obs_p=False,
            obs_q=False,
        )

    def _make_offer(ledger: CeilingLedger, idx: int, slot: int, name: str, old_lv: int, new_lv: int) -> ScreenOffer:
        r = ledger.roles[slot]
        kind = r.card_kinds.get(name, "junk")
        rarity = "rare" if name in r.rare_set else "common"
        return ScreenOffer(
            index=idx,
            slot=r.slot,
            role=r.name,
            name=name,
            old_lv=old_lv,
            new_lv=new_lv,
            span=new_lv - old_lv,
            rarity=rarity,
            is_core_pink=False,
            is_forbidden=False,
            kind=kind,
        )

    # GT Case 1: Enhance 3->5 anti-inversion
    gt1_owned = {
        ("苍兰", "灵魂萃取"): 3,
        ("薇洛（盛夏）", "海风执纪"): 3,
        ("薇洛（盛夏）", "劝诫依旧"): 3,
        ("苍兰", "冰蚀漩涡"): 4,
        ("缇莉娅", "绝妙接力"): 3,
    }
    gt1_notes = {m: 15 for m in team.core_note_ids}
    L1 = _make_ledger(
        owned_levels=gt1_owned,
        note_counts=gt1_notes,
        coins=425,
        shop_visits=1,
        in_shop=True,
        shop_type="regular",
        shop_refresh_remaining=0,
        pink_core_count=1,
        plus3_used=3,
        enhance_plus2_used=0,
    )
    assert L1.card_transition_value(L1.roles[0], "灵魂萃取", "opt", 3, 5, is_enhance=True) == pytest.approx(2.70915777, abs=1e-6)
    assert L1.card_transition_value(L1.roles[2], "绝妙接力", "lv6", 3, 5, is_enhance=True) == pytest.approx(2.70393505, abs=1e-6)
    assert L1.card_transition_value(L1.roles[1], "海风执纪", "lv6", 3, 5, is_enhance=True) == pytest.approx(2.76486267, abs=1e-6)

    chosen1a, score1a, _ = L1.pot_engine.choose_on_screen(
        [
            _make_offer(L1, 0, 0, "灵魂萃取", 3, 5),
            _make_offer(L1, 1, 2, "绝妙接力", 3, 5),
            _make_offer(L1, 2, 1, "海风执纪", 3, 5),
        ],
        source="enhance",
        can_refresh=False,
        refresh_cost=-1,
        coins_now=425,
    )
    assert chosen1a is not None and chosen1a.name == "海风执纪"
    assert score1a == pytest.approx(2.76486267, abs=1e-6)

    chosen1b, score1b, _ = L1.pot_engine.choose_on_screen(
        [
            _make_offer(L1, 0, 0, "灵魂萃取", 3, 5),
            _make_offer(L1, 1, 2, "绝妙接力", 3, 5),
            _make_offer(L1, 2, 0, "寒冰礼物", 1, 3),
        ],
        source="enhance",
        can_refresh=False,
        refresh_cost=-1,
        coins_now=425,
    )
    assert chosen1b is not None and chosen1b.name == "绝妙接力"
    assert score1b == pytest.approx(2.70393505, abs=1e-6)

    # GT Case 2: Enhance 5->6 dilution double-count fix
    gt2_owned = dict(gt1_owned)
    gt2_owned[("苍兰", "灵魂萃取")] = 5
    L2 = _make_ledger(
        owned_levels=gt2_owned,
        note_counts=gt1_notes,
        coins=365,
        shop_visits=1,
        in_shop=True,
        shop_type="regular",
        shop_refresh_remaining=0,
        pink_core_count=1,
        plus3_used=3,
        enhance_plus2_used=1,
    )
    assert L2.card_transition_value(L2.roles[1], "劝诫依旧", "lv6", 3, 4, is_enhance=True) == pytest.approx(1.48873273, abs=1e-6)
    assert L2.card_transition_value(L2.roles[0], "灵魂萃取", "opt", 5, 6, is_enhance=True) == pytest.approx(1.72851325, abs=1e-6)

    chosen2, score2, _ = L2.pot_engine.choose_on_screen(
        [
            _make_offer(L2, 0, 1, "劝诫依旧", 3, 4),
            _make_offer(L2, 1, 1, "海风执纪", 3, 4),
            _make_offer(L2, 2, 0, "灵魂萃取", 5, 6),
        ],
        source="enhance",
        can_refresh=False,
        refresh_cost=-1,
        coins_now=365,
    )
    assert chosen2 is not None and chosen2.name == "劝诫依旧"
    assert score2 == pytest.approx(1.48873273, abs=1e-6)

    # GT Case 3: Shared 5-point donor cap live reroll
    gt3_owned = {
        ("苍兰", "灵魂萃取"): 6,
        ("苍兰", "冰蚀漩涡"): 6,
        ("苍兰", "晶霜结界"): 3,
        ("苍兰", "针锋相对"): 3,
        ("薇洛（盛夏）", "海风执纪"): 6,
        ("薇洛（盛夏）", "劝诫依旧"): 4,
        ("薇洛（盛夏）", "巨浪吞城"): 3,
        ("缇莉娅", "绝妙接力"): 4,
        ("缇莉娅", "奇招馈能"): 3,
        ("缇莉娅", "强光致盲"): 6,
        ("缇莉娅", "护卫决心"): 3,
    }
    gt3_notes = {m: 35 for m in team.core_note_ids}
    L3 = _make_ledger(
        owned_levels=gt3_owned,
        note_counts=gt3_notes,
        coins=1400,
        shop_visits=2,
        in_shop=False,
        shop_type="",
        shop_refresh_remaining=0,
        pink_core_count=5,
        plus3_used=8,
        enhance_plus2_used=3,
    )
    assert L3.zero_loss_donor_pts == 2
    assert L3.opt_donor_pts == 7
    assert L3.rem_5pt_total_room == 0
    assert L3.card_transition_value(L3.roles[0], "晶霜结界", "must1", 3, 4, is_enhance=False) == pytest.approx(0.74037250, abs=1e-6)
    assert L3.card_transition_value(L3.roles[0], "针锋相对", "opt", 3, 4, is_enhance=False) == pytest.approx(0.74066526, abs=1e-6)

    # Repeat ledger build to exercise _INVENTORY_SUMMARY_LRU unpack alignment
    L3_cached = _make_ledger(
        owned_levels=gt3_owned,
        note_counts=gt3_notes,
        coins=1400,
        shop_visits=2,
        in_shop=False,
        shop_type="",
        shop_refresh_remaining=0,
        pink_core_count=5,
        plus3_used=8,
        enhance_plus2_used=3,
    )
    assert L3_cached.total_opt_gap == L3.total_opt_gap
    assert L3_cached._best_owned_opt_donor_w == pytest.approx(L3._best_owned_opt_donor_w, abs=1e-12)

    chosen3, score3, _ = L3.pot_engine.choose_on_screen(
        [
            _make_offer(L3, 0, 0, "末日祝福", 0, 1),
            _make_offer(L3, 1, 0, "晶霜结界", 3, 4),
            _make_offer(L3, 2, 0, "针锋相对", 3, 4),
        ],
        source="default",
        can_refresh=True,
        refresh_cost=40,
        coins_now=1400,
        rem_refreshes_after=5,
        refresh_count=0,
    )
    assert chosen3 is None
    assert score3 == pytest.approx(0.74066526, abs=1e-6)

    # GT Case 4: Heart-marked opt + ♥ sub-core exemption on Enhance
    preset_heart_opt = copy.deepcopy(team.decoded_preset)
    preset_heart_opt["code"] = f"{team.code}#heart_opt_exempt"
    preset_heart_opt["trekkers"][0]["heart_marked"] = list(preset_heart_opt["trekkers"][0]["heart_marked"]) + ["灵魂萃取"]
    L4 = _make_ledger(
        decoded_preset=preset_heart_opt,
        owned_levels=gt1_owned,
        note_counts=gt1_notes,
        coins=425,
        shop_visits=1,
        in_shop=True,
        shop_type="regular",
        shop_refresh_remaining=0,
        pink_core_count=1,
        plus3_used=3,
        enhance_plus2_used=0,
    )
    assert "灵魂萃取" in L4.roles[0].heart_set
    sc_opt_heart = L4.card_transition_value(L4.roles[0], "灵魂萃取", "opt", 3, 5, is_enhance=True)
    sc_core_t1 = L4.card_transition_value(L4.roles[2], "绝妙接力", "lv6", 3, 5, is_enhance=True)
    assert sc_opt_heart > sc_core_t1

    chosen4, score4, _ = L4.pot_engine.choose_on_screen(
        [
            _make_offer(L4, 0, 0, "灵魂萃取", 3, 5),
            _make_offer(L4, 1, 2, "绝妙接力", 3, 5),
            _make_offer(L4, 2, 0, "寒冰礼物", 1, 3),
        ],
        source="enhance",
        can_refresh=False,
        refresh_cost=-1,
        coins_now=425,
    )
    assert chosen4 is not None and chosen4.name == "灵魂萃取"
    assert score4 == pytest.approx(sc_opt_heart, abs=1e-6)



