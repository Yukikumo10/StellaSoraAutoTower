"""CRN Monte Carlo Ceiling Benchmark, Ablation Engine, Calibration Fit Evaluator & CLI.

Runs paired Common Random Numbers (CRN) simulations through the real
``ProductionPolicyAdapter`` + ``Tower8WorldModel`` and computes post-edit
ceiling DPS upper-tail quantiles (P90 / P95 / P99), realistic session
expected best records (1h / 2h / 4h), and Sim-vs-Real calibration diagnostics.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import statistics
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .adapter import PolicyOverrides, ProductionPolicyAdapter
from .data_loader import BENCHMARK_PRESETS, SimTeamSpec, load_team_from_share_code
from .world_model import SimRunResult, Tower8WorldModel, load_calibration_profile

SCORE_HIST_BINS: tuple[tuple[str, int, int | None], ...] = (
    ("<8.0k", 0, 8000),
    ("8.0-8.5k", 8000, 8500),
    ("8.5-9.0k", 8500, 9000),
    ("9.0-9.5k", 9000, 9500),
    ("9.5-10k", 9500, 10000),
    ("10k+", 10000, None),
)

BUILTIN_ABLATION_PRESETS: dict[str, dict[str, Any]] = {
    "no_12f_abort": {"enable_12f_abort": False},
    "no_650_abort": {"enable_650_abort": False},
    "no_harmony_floor": {"enable_harmony_floor": False},
    "no_donor_stop_loss": {"enable_donor_stop_loss": False},
    "no_hypercarry": {"enable_hypercarry_mode": False},
    "standard_mode": {"god_roll_mode": False},
    "lenient_12f": {"f12_strictness": 0.85},
    "strict_12f": {"f12_strictness": 1.15},
    "ocr_noise_5pct": {"ocr_miss_rate": 0.05},
}


def _quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = q * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def _expected_horizon_best(all_attempt_vals: list[float], mean_attempt_sec: float, hours: float) -> float:
    """Exact order-statistic E[max(X_1..X_K)] over a fixed wall-clock farming horizon."""
    if not all_attempt_vals or mean_attempt_sec <= 0.0 or hours <= 0.0:
        return 0.0
    sv = sorted(float(v) for v in all_attempt_vals)
    n = len(sv)
    k_eff = max(1.0, (hours * 3600.0) / mean_attempt_sec)
    acc = 0.0
    prev_cdf = 0.0
    for i, val in enumerate(sv, start=1):
        cdf_k = (i / n) ** k_eff
        acc += val * (cdf_k - prev_cdf)
        prev_cdf = cdf_k
    return round(acc, 3)


def _metric_summary(values: list[int | float]) -> dict[str, float | int]:
    if not values:
        return {
            "n": 0, "mean": 0.0, "std": 0.0,
            "p10": 0.0, "p25": 0.0, "p50": 0.0, "p75": 0.0,
            "p90": 0.0, "p95": 0.0, "p99": 0.0, "p995": 0.0, "max": 0.0,
        }
    fvals = sorted(float(v) for v in values)
    n = len(fvals)
    mean = sum(fvals) / n
    std = statistics.stdev(fvals) if n > 1 else 0.0
    return {
        "n": n,
        "mean": round(mean, 2),
        "std": round(std, 2),
        "p10": round(_quantile(fvals, 0.10), 2),
        "p25": round(_quantile(fvals, 0.25), 2),
        "p50": round(_quantile(fvals, 0.50), 2),
        "p75": round(_quantile(fvals, 0.75), 2),
        "p90": round(_quantile(fvals, 0.90), 2),
        "p95": round(_quantile(fvals, 0.95), 2),
        "p99": round(_quantile(fvals, 0.99), 2),
        "p995": round(_quantile(fvals, 0.995), 2),
        "max": round(fvals[-1], 2),
    }


def _rate_ci95(hits: int, n: int) -> tuple[float, float, float]:
    """Wilson score 95% confidence interval for a binomial proportion."""
    if n <= 0:
        return 0.0, 0.0, 0.0
    z = 1.959963984540054
    p = hits / n
    denom = 1.0 + (z * z) / n
    center = (p + (z * z) / (2.0 * n)) / denom
    half = (z / denom) * math.sqrt((p * (1.0 - p)) / n + (z * z) / (4.0 * n * n))
    return round(p, 5), round(max(0.0, center - half), 5), round(min(1.0, center + half), 5)


def _mean_ci95(values: list[float]) -> tuple[float, float, float, float]:
    if not values:
        return 0.0, 0.0, 0.0, 0.0
    n = len(values)
    mean = sum(values) / n
    std = statistics.stdev(values) if n > 1 else 0.0
    half = 1.959963984540054 * std / math.sqrt(n) if n > 1 else 0.0
    return round(mean, 3), round(std, 3), round(mean - half, 3), round(mean + half, 3)


def _normal_two_sided_p(z_abs: float) -> float:
    return round(math.erfc(abs(z_abs) / math.sqrt(2.0)), 6)


def _score_histogram(scores: list[int]) -> dict[str, dict[str, Any]]:
    n = len(scores)
    out: dict[str, dict[str, Any]] = {}
    for label, lo, hi in SCORE_HIST_BINS:
        if hi is None:
            cnt = sum(1 for s in scores if s >= lo)
        else:
            cnt = sum(1 for s in scores if lo <= s < hi)
        out[label] = {
            "count": cnt,
            "rate": round(cnt / n, 4) if n > 0 else 0.0,
        }
    return out


@dataclass
class BenchmarkResult:
    preset_name: str
    preset_code: str
    team_shape: tuple[int, int, int]
    n_runs: int
    seed: int
    completed_runs: int
    completion_rate: float
    aborted_f2_650: int
    aborted_f5_no650: int
    aborted_f12: int
    gamble_650_triggered: int
    gamble_650_wins: int
    gamble_650_win_rate: float
    f12_evaluated: int
    f12_passed: int
    f12_pass_rate: float

    # Primary Ceiling Record-Farming KPIs (realistic 1h / 2h / 4h session expected best & upper-tail quantiles)
    ceiling_dps_p90: float
    ceiling_dps_p95: float
    ceiling_dps_p99: float
    ceiling_dps_p995: float
    ceiling_dps_max: float
    expected_best_1h: float
    expected_best_2h: float
    expected_best_4h: float

    # Secondary / calibration compatibility fields
    rainbow_9000_rate: float
    rainbow_9000_ci95: tuple[float, float]
    rainbow_9000_rate_all: float
    raw_rainbow_9000_rate: float
    core_grad_rate: float
    core_grad_ci95: tuple[float, float]
    core_grad_rate_all: float
    core_grad_native_rate: float
    edited_score_mean: float
    edited_score_std: float
    edited_score_ci95: tuple[float, float]
    edited_dps_proxy_mean: float
    edited_dps_proxy_std: float
    edited_dps_proxy_ci95: tuple[float, float]
    grad_per_hour: float
    rainbow_per_hour: float
    total_sim_hours: float

    score_histogram: dict[str, dict[str, Any]]
    metrics: dict[str, dict[str, float | int]]
    invariant_checks: dict[str, int]
    overrides: dict[str, Any]
    profile_version: str
    profile_source: str
    elapsed_wall_sec: float
    runs_per_sec: float
    runs: list[SimRunResult] = field(default_factory=list, repr=False)

    def to_dict(self, *, include_runs: bool = False) -> dict[str, Any]:
        d = asdict(self)
        if not include_runs:
            d.pop("runs", None)
        return d


@dataclass
class PairedMetricDelta:
    metric: str
    baseline_mean: float
    candidate_mean: float
    delta_mean: float
    delta_ci95: tuple[float, float]
    p_value: float
    significant_95: bool
    variance_reduction_ratio: float


@dataclass
class AblationResult:
    preset_name: str
    preset_code: str
    n_runs: int
    seed: int
    baseline: BenchmarkResult
    candidate: BenchmarkResult
    paired_deltas: dict[str, PairedMetricDelta]
    elapsed_wall_sec: float
    ceiling_deltas: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "preset_name": self.preset_name,
            "preset_code": self.preset_code,
            "n_runs": self.n_runs,
            "seed": self.seed,
            "baseline": self.baseline.to_dict(include_runs=False),
            "candidate": self.candidate.to_dict(include_runs=False),
            "ceiling_deltas": dict(self.ceiling_deltas),
            "paired_deltas": {k: asdict(v) for k, v in self.paired_deltas.items()},
            "elapsed_wall_sec": self.elapsed_wall_sec,
        }


@dataclass
class CalibrationMetricFit:
    metric: str
    sim_value: float
    sim_p25: float | None
    sim_p75: float | None
    real_value: float
    real_p25: float | None
    real_p75: float | None
    real_n: int
    abs_diff: float
    rel_diff_pct: float | None
    status: str  # "PASS" | "WARN" | "FAIL" | "SKIP"


@dataclass
class CalibrationFitReport:
    profile_version: str
    profile_source: str
    compared_count: int
    pass_count: int
    warn_count: int
    fail_count: int
    mean_abs_rel_err_pct: float | None
    items: list[CalibrationMetricFit]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _worker_run_chunk(
    args: tuple[str, tuple[str, ...], str, dict[str, Any], list[int], dict[str, Any]],
) -> list[SimRunResult]:
    preset_code, forbidden, lang, overrides_dict, seeds, profile = args
    team = load_team_from_share_code(preset_code, forbidden=forbidden, lang=lang)
    ov = PolicyOverrides(**overrides_dict)
    world = Tower8WorldModel(calibration_profile=profile)
    with world.adapter.simulation_scope():
        return [world.simulate_run(team, s, overrides=ov) for s in seeds]


def summarize_runs(
    runs: list[SimRunResult],
    team: SimTeamSpec,
    overrides: PolicyOverrides,
    profile: dict[str, Any],
    seed: int,
    elapsed_wall_sec: float,
) -> BenchmarkResult:
    n = len(runs)
    completed = [r for r in runs if r.completed]
    nc = len(completed)

    ab_f2 = sum(1 for r in runs if r.aborted_stage == "f2_650")
    ab_f5 = sum(1 for r in runs if r.aborted_stage == "f5_no650")
    ab_f12 = sum(1 for r in runs if r.aborted_stage == "f12_checkpoint")

    g_trig = sum(1 for r in runs if r.gamble_650_triggered)
    g_wins = sum(1 for r in runs if r.gamble_650_triggered and r.gamble_650_won)
    g_rate = round(g_wins / g_trig, 4) if g_trig > 0 else 0.0

    f12_eval_runs = [r for r in runs if r.f12_passed is not None]
    f12_pass_cnt = sum(1 for r in f12_eval_runs if r.f12_passed)
    f12_pass_rate = round(f12_pass_cnt / len(f12_eval_runs), 4) if f12_eval_runs else 1.0

    rainbow_hits = sum(1 for r in completed if r.rainbow_9000)
    raw_rainbow_hits = sum(1 for r in completed if r.raw_score >= 9000)
    grad_hits = sum(1 for r in completed if r.core_grad_edited)
    native_grad_hits = sum(1 for r in completed if r.core_grad_native)

    rb_rate, rb_lo, rb_hi = _rate_ci95(rainbow_hits, nc)
    cg_rate, cg_lo, cg_hi = _rate_ci95(grad_hits, nc)

    ed_scores = [float(r.edited_score) for r in completed]
    ed_dps = [float(r.edited_dps_proxy) for r in completed]
    sc_mean, sc_std, sc_lo, sc_hi = _mean_ci95(ed_scores)
    dps_mean, dps_std, dps_lo, dps_hi = _mean_ci95(ed_dps)

    total_sec = sum(r.elapsed_sec for r in runs)
    mean_attempt_sec = (total_sec / n) if n > 0 else 0.0
    total_hrs = total_sec / 3600.0 if total_sec > 0 else 0.0
    grad_per_hr = round(grad_hits / total_hrs, 3) if total_hrs > 0 else 0.0
    rainbow_per_hr = round(rainbow_hits / total_hrs, 3) if total_hrs > 0 else 0.0

    all_attempt_ceil = [float(r.edited_ceiling_dps) if r.completed else 0.0 for r in runs]
    best_1h = _expected_horizon_best(all_attempt_ceil, mean_attempt_sec, 1.0)
    best_2h = _expected_horizon_best(all_attempt_ceil, mean_attempt_sec, 2.0)
    best_4h = _expected_horizon_best(all_attempt_ceil, mean_attempt_sec, 4.0)

    metrics = {
        "f5_coins": _metric_summary([r.f5_coins for r in runs if r.f5_coins is not None]),
        "f12_coins": _metric_summary([r.f12_coins for r in runs if r.f12_coins is not None]),
        "f19_coins": _metric_summary([r.f19_coins for r in runs if r.f19_coins is not None]),
        "f20_coins": _metric_summary([r.f20_coins for r in runs if r.f20_coins is not None]),
        "coins_end": _metric_summary([r.coins_end for r in completed]),
        "f12_core_notes": _metric_summary([r.f12_core_notes for r in runs if r.f12_core_notes is not None]),
        "final_notes": _metric_summary([r.final_notes_total for r in completed]),
        "final_core_notes": _metric_summary([r.final_core_notes for r in completed]),
        "final_grabs": _metric_summary([r.final_grabs for r in completed]),
        "optional_levels_edited": _metric_summary([r.optional_levels_edited for r in completed]),
        "raw_score": _metric_summary([r.raw_score for r in completed]),
        "edited_score": _metric_summary([r.edited_score for r in completed]),
        "edited_dps_proxy": _metric_summary([r.edited_dps_proxy for r in completed]),
        "edited_ceiling_dps": _metric_summary([r.edited_ceiling_dps for r in completed]),
        "raw_harmony_sum": _metric_summary([r.raw_harmony_sum for r in completed]),
        "edited_harmony_sum": _metric_summary([r.edited_harmony_sum for r in completed]),
        "high_harmony_levels_edited": _metric_summary([r.high_harmony_levels_edited for r in completed]),
        "team_gap_edited": _metric_summary([r.team_gap_edited for r in completed]),
        "pot_refreshes": _metric_summary([r.pot_refreshes for r in completed]),
        "total_enhances": _metric_summary([r.total_enhances for r in completed]),
        "enhance_plus2_procs": _metric_summary([r.enhance_plus2_procs for r in completed]),
        "plus3_used": _metric_summary([r.plus3_used for r in completed]),
    }

    invariants = {
        "max_plus3_used": max((r.plus3_used for r in runs), default=0),
        "plus3_offered_after_cap_total": sum(r.plus3_offered_after_cap for r in runs),
        "max_enhance_plus2_procs": max((r.enhance_plus2_procs for r in runs), default=0),
        "cap_violation_offers_total": sum(r.cap_violation_offers for r in runs),
        "team_exp_draws_mismatch": sum(1 for r in completed if r.team_exp_draws != 19),
    }

    return BenchmarkResult(
        preset_name=team.name,
        preset_code=team.code,
        team_shape=team.shape,
        n_runs=n,
        seed=seed,
        completed_runs=nc,
        completion_rate=round(nc / n, 4) if n > 0 else 0.0,
        aborted_f2_650=ab_f2,
        aborted_f5_no650=ab_f5,
        aborted_f12=ab_f12,
        gamble_650_triggered=g_trig,
        gamble_650_wins=g_wins,
        gamble_650_win_rate=g_rate,
        f12_evaluated=len(f12_eval_runs),
        f12_passed=f12_pass_cnt,
        f12_pass_rate=f12_pass_rate,
        ceiling_dps_p90=float(metrics["edited_ceiling_dps"]["p90"]),
        ceiling_dps_p95=float(metrics["edited_ceiling_dps"]["p95"]),
        ceiling_dps_p99=float(metrics["edited_ceiling_dps"]["p99"]),
        ceiling_dps_p995=float(metrics["edited_ceiling_dps"]["p995"]),
        ceiling_dps_max=float(metrics["edited_ceiling_dps"]["max"]),
        expected_best_1h=best_1h,
        expected_best_2h=best_2h,
        expected_best_4h=best_4h,
        rainbow_9000_rate=rb_rate,
        rainbow_9000_ci95=(rb_lo, rb_hi),
        rainbow_9000_rate_all=round(rainbow_hits / n, 5) if n > 0 else 0.0,
        raw_rainbow_9000_rate=round(raw_rainbow_hits / nc, 5) if nc > 0 else 0.0,
        core_grad_rate=cg_rate,
        core_grad_ci95=(cg_lo, cg_hi),
        core_grad_rate_all=round(grad_hits / n, 5) if n > 0 else 0.0,
        core_grad_native_rate=round(native_grad_hits / nc, 5) if nc > 0 else 0.0,
        edited_score_mean=sc_mean,
        edited_score_std=sc_std,
        edited_score_ci95=(sc_lo, sc_hi),
        edited_dps_proxy_mean=dps_mean,
        edited_dps_proxy_std=dps_std,
        edited_dps_proxy_ci95=(dps_lo, dps_hi),
        grad_per_hour=grad_per_hr,
        rainbow_per_hour=rainbow_per_hr,
        total_sim_hours=round(total_hrs, 3),
        score_histogram=_score_histogram([r.edited_score for r in completed]),
        metrics=metrics,
        invariant_checks=invariants,
        overrides=asdict(overrides),
        profile_version=str(profile.get("version", "unknown")),
        profile_source=str(profile.get("_loaded_from", "custom")),
        elapsed_wall_sec=round(elapsed_wall_sec, 3),
        runs_per_sec=round(n / max(1e-6, elapsed_wall_sec), 1),
        runs=runs,
    )


def run_benchmark(
    preset_code: str,
    overrides: PolicyOverrides | None = None,
    n_runs: int = 1000,
    seed: int = 42,
    *,
    forbidden: set[str] | tuple[str, ...] | list[str] | None = None,
    lang: str = "cn",
    calibration_profile: dict[str, Any] | None = None,
    profile_path: str | Path | None = None,
    progress_cb: Callable[[int, int], None] | None = None,
    workers: int = 1,
    _progress_offset: int = 0,
    _progress_total: int | None = None,
) -> BenchmarkResult:
    """Execute ``n_runs`` Tower 8 simulations for ``preset_code`` (key or ShareCode)."""
    t0 = time.perf_counter()
    ov = overrides if overrides is not None else PolicyOverrides()
    profile = calibration_profile if calibration_profile is not None else load_calibration_profile(profile_path)
    team = load_team_from_share_code(preset_code, forbidden=forbidden, lang=lang)
    seeds = [int(seed) + i for i in range(int(n_runs))]
    total_cb = _progress_total if _progress_total is not None else n_runs

    runs: list[SimRunResult] = []
    if workers > 1 and n_runs >= 64:
        chunk_size = max(16, (n_runs + workers * 4 - 1) // (workers * 4))
        ov_dict = asdict(ov)
        forb_tuple = tuple(sorted(team.forbidden))
        tasks = [
            (team.code, forb_tuple, team.lang, ov_dict, seeds[i : i + chunk_size], profile)
            for i in range(0, n_runs, chunk_size)
        ]
        done = 0
        with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as pool:
            for chunk_res in pool.map(_worker_run_chunk, tasks):
                runs.extend(chunk_res)
                done += len(chunk_res)
                if progress_cb is not None:
                    progress_cb(_progress_offset + done, total_cb)
        runs.sort(key=lambda r: r.seed)
    else:
        world = Tower8WorldModel(calibration_profile=profile)
        step = max(1, n_runs // 50)
        with world.adapter.simulation_scope():
            for idx, s in enumerate(seeds, start=1):
                runs.append(world.simulate_run(team, s, overrides=ov))
                if progress_cb is not None and (idx % step == 0 or idx == n_runs):
                    progress_cb(_progress_offset + idx, total_cb)

    elapsed = time.perf_counter() - t0
    return summarize_runs(runs, team, ov, profile, seed, elapsed)


def _compute_paired_delta(
    name: str,
    base_vals: list[float],
    cand_vals: list[float],
) -> PairedMetricDelta:
    n = min(len(base_vals), len(cand_vals))
    if n == 0:
        return PairedMetricDelta(name, 0.0, 0.0, 0.0, (0.0, 0.0), 1.0, False, 1.0)
    b_mean = sum(base_vals[:n]) / n
    c_mean = sum(cand_vals[:n]) / n
    diffs = [cand_vals[i] - base_vals[i] for i in range(n)]
    d_mean = sum(diffs) / n
    if n > 1:
        d_var = statistics.variance(diffs)
        b_var = statistics.variance(base_vals[:n])
        c_var = statistics.variance(cand_vals[:n])
        se = math.sqrt(d_var / n)
        half = 1.959963984540054 * se
        z_stat = (d_mean / se) if se > 1e-12 else (0.0 if abs(d_mean) < 1e-12 else 10.0)
        p_val = _normal_two_sided_p(z_stat)
        unpaired_var = b_var + c_var
        vr_ratio = (unpaired_var / d_var) if d_var > 1e-12 else (1.0 if unpaired_var <= 1e-12 else 999.0)
    else:
        half = 0.0
        p_val = 1.0
        vr_ratio = 1.0
    lo, hi = round(d_mean - half, 5), round(d_mean + half, 5)
    return PairedMetricDelta(
        metric=name,
        baseline_mean=round(b_mean, 5),
        candidate_mean=round(c_mean, 5),
        delta_mean=round(d_mean, 5),
        delta_ci95=(lo, hi),
        p_value=p_val,
        significant_95=(lo > 0.0 or hi < 0.0),
        variance_reduction_ratio=round(min(999.0, vr_ratio), 2),
    )


def run_crn_ablation(
    preset_code: str,
    baseline_overrides: PolicyOverrides | None = None,
    candidate_overrides: PolicyOverrides | None = None,
    n_runs: int = 2000,
    seed: int = 42,
    progress_cb: Callable[[int, int], None] | None = None,
    *,
    forbidden: set[str] | tuple[str, ...] | list[str] | None = None,
    lang: str = "cn",
    calibration_profile: dict[str, Any] | None = None,
    profile_path: str | Path | None = None,
    workers: int = 1,
) -> AblationResult:
    """Run paired CRN ablation comparing ``baseline_overrides`` vs ``candidate_overrides``."""
    t0 = time.perf_counter()
    profile = calibration_profile if calibration_profile is not None else load_calibration_profile(profile_path)
    base_ov = baseline_overrides if baseline_overrides is not None else PolicyOverrides()
    cand_ov = candidate_overrides if candidate_overrides is not None else PolicyOverrides()

    total_steps = n_runs * 2
    base_res = run_benchmark(
        preset_code,
        base_ov,
        n_runs=n_runs,
        seed=seed,
        forbidden=forbidden,
        lang=lang,
        calibration_profile=profile,
        progress_cb=progress_cb,
        workers=workers,
        _progress_offset=0,
        _progress_total=total_steps,
    )
    cand_res = run_benchmark(
        preset_code,
        cand_ov,
        n_runs=n_runs,
        seed=seed,
        forbidden=forbidden,
        lang=lang,
        calibration_profile=profile,
        progress_cb=progress_cb,
        workers=workers,
        _progress_offset=n_runs,
        _progress_total=total_steps,
    )

    # Paired per-seed comparisons across ALL seeds (100% matched by seed)
    b_runs = base_res.runs
    c_runs = cand_res.runs

    # Completed-both paired subset for score & DPS comparisons
    both_pairs = [(b, c) for b, c in zip(b_runs, c_runs) if b.completed and c.completed]

    paired = {
        "edited_ceiling_dps_both_completed": _compute_paired_delta(
            "edited_ceiling_dps_both_completed",
            [float(b.edited_ceiling_dps) for b, _ in both_pairs],
            [float(c.edited_ceiling_dps) for _, c in both_pairs],
        ),
        "edited_dps_proxy_both_completed": _compute_paired_delta(
            "edited_dps_proxy_both_completed",
            [float(b.edited_dps_proxy) for b, _ in both_pairs],
            [float(c.edited_dps_proxy) for _, c in both_pairs],
        ),
        "edited_score_both_completed": _compute_paired_delta(
            "edited_score_both_completed",
            [float(b.edited_score) for b, _ in both_pairs],
            [float(c.edited_score) for _, c in both_pairs],
        ),
        "edited_harmony_both_completed": _compute_paired_delta(
            "edited_harmony_both_completed",
            [float(b.edited_harmony_sum) for b, _ in both_pairs],
            [float(c.edited_harmony_sum) for _, c in both_pairs],
        ),
        "completion_rate": _compute_paired_delta(
            "completion_rate",
            [1.0 if b.completed else 0.0 for b in b_runs],
            [1.0 if c.completed else 0.0 for c in c_runs],
        ),
        "team_gap_edited_both_completed": _compute_paired_delta(
            "team_gap_edited_both_completed",
            [float(b.team_gap_edited) for b, _ in both_pairs],
            [float(c.team_gap_edited) for _, c in both_pairs],
        ),
    }
    ceil_deltas = {
        "expected_best_1h_delta": round(cand_res.expected_best_1h - base_res.expected_best_1h, 3),
        "expected_best_2h_delta": round(cand_res.expected_best_2h - base_res.expected_best_2h, 3),
        "expected_best_4h_delta": round(cand_res.expected_best_4h - base_res.expected_best_4h, 3),
        "p90_ceiling_dps_delta": round(cand_res.ceiling_dps_p90 - base_res.ceiling_dps_p90, 3),
        "p95_ceiling_dps_delta": round(cand_res.ceiling_dps_p95 - base_res.ceiling_dps_p95, 3),
        "p99_ceiling_dps_delta": round(cand_res.ceiling_dps_p99 - base_res.ceiling_dps_p99, 3),
    }

    return AblationResult(
        preset_name=base_res.preset_name,
        preset_code=base_res.preset_code,
        n_runs=n_runs,
        seed=seed,
        baseline=base_res,
        candidate=cand_res,
        paired_deltas=paired,
        elapsed_wall_sec=round(time.perf_counter() - t0, 3),
        ceiling_deltas=ceil_deltas,
    )


def evaluate_calibration_fit(
    results: BenchmarkResult,
    calibration_profile: dict[str, Any] | None = None,
) -> CalibrationFitReport:
    """Compare simulated quantiles & rates against ``calibration_profile['empirical_targets']``."""
    profile = calibration_profile if calibration_profile is not None else load_calibration_profile()
    targets = profile.get("empirical_targets") or {}

    # Compare settlement (pre-edit) score/rainbow/notes/grabs apples-to-apples against live settlement logs!
    sim_map: dict[str, tuple[float, float | None, float | None, bool]] = {
        "f5_coins": (float(results.metrics["f5_coins"]["p50"]), float(results.metrics["f5_coins"]["p25"]), float(results.metrics["f5_coins"]["p75"]), False),
        "f12_coins": (float(results.metrics["f12_coins"]["p50"]), float(results.metrics["f12_coins"]["p25"]), float(results.metrics["f12_coins"]["p75"]), False),
        "f19_coins": (float(results.metrics["f19_coins"]["p50"]), float(results.metrics["f19_coins"]["p25"]), float(results.metrics["f19_coins"]["p75"]), False),
        "f20_coins": (float(results.metrics["f20_coins"]["p50"]), float(results.metrics["f20_coins"]["p25"]), float(results.metrics["f20_coins"]["p75"]), False),
        "f12_core_notes": (float(results.metrics["f12_core_notes"]["p50"]), float(results.metrics["f12_core_notes"]["p25"]), float(results.metrics["f12_core_notes"]["p75"]), False),
        "final_notes": (float(results.metrics["final_notes"]["p50"]), float(results.metrics["final_notes"]["p25"]), float(results.metrics["final_notes"]["p75"]), False),
        "final_score": (float(results.metrics["raw_score"]["p50"]), float(results.metrics["raw_score"]["p25"]), float(results.metrics["raw_score"]["p75"]), False),
        "final_grabs": (float(results.metrics["final_grabs"]["p50"]), float(results.metrics["final_grabs"]["p25"]), float(results.metrics["final_grabs"]["p75"]), False),
        "gamble_650_win_rate": (float(results.gamble_650_win_rate), None, None, True),
        "rainbow_9000_rate": (float(results.raw_rainbow_9000_rate), None, None, True),
    }

    items: list[CalibrationMetricFit] = []
    rel_errs: list[float] = []
    pass_cnt = warn_cnt = fail_cnt = 0

    for metric_key, (sim_val, sim_p25, sim_p75, is_rate) in sim_map.items():
        raw_t = targets.get(metric_key)
        if raw_t is None:
            continue

        real_val: float | None = None
        real_p25: float | None = None
        real_p75: float | None = None
        real_n = 0

        if isinstance(raw_t, (int, float)) and not isinstance(raw_t, bool):
            real_val = float(raw_t)
            real_n = 1
        elif isinstance(raw_t, dict):
            real_n = int(raw_t.get("n", raw_t.get("sample_count", 0)) or 0)
            for k in ("p50", "median", "rate", "mean", "value"):
                v = raw_t.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    real_val = float(v)
                    break
            if isinstance(raw_t.get("p25"), (int, float)):
                real_p25 = float(raw_t["p25"])
            if isinstance(raw_t.get("p75"), (int, float)):
                real_p75 = float(raw_t["p75"])

        if real_val is None or (isinstance(raw_t, dict) and real_n == 0 and real_val == 0.0):
            items.append(CalibrationMetricFit(metric_key, round(sim_val, 3), sim_p25, sim_p75, 0.0, None, None, 0, 0.0, None, "SKIP"))
            continue

        abs_diff = sim_val - real_val
        if is_rate:
            rel_pct = None
            err = abs(abs_diff)
            if err <= 0.08:
                status = "PASS"
                pass_cnt += 1
            elif err <= 0.16:
                status = "WARN"
                warn_cnt += 1
            else:
                status = "FAIL"
                fail_cnt += 1
        else:
            rel_pct = round(abs(abs_diff) / max(1e-6, abs(real_val)) * 100.0, 2)
            rel_errs.append(rel_pct)
            in_iqr = (real_p25 is not None and real_p75 is not None and real_p25 <= sim_val <= real_p75)
            if in_iqr or rel_pct <= 12.0:
                status = "PASS"
                pass_cnt += 1
            elif rel_pct <= 25.0:
                status = "WARN"
                warn_cnt += 1
            else:
                status = "FAIL"
                fail_cnt += 1

        items.append(
            CalibrationMetricFit(
                metric=metric_key,
                sim_value=round(sim_val, 3),
                sim_p25=round(sim_p25, 2) if sim_p25 is not None else None,
                sim_p75=round(sim_p75, 2) if sim_p75 is not None else None,
                real_value=round(real_val, 3),
                real_p25=round(real_p25, 2) if real_p25 is not None else None,
                real_p75=round(real_p75, 2) if real_p75 is not None else None,
                real_n=real_n,
                abs_diff=round(abs_diff, 3),
                rel_diff_pct=rel_pct,
                status=status,
            )
        )

    mean_rel = round(sum(rel_errs) / len(rel_errs), 2) if rel_errs else None
    return CalibrationFitReport(
        profile_version=str(profile.get("version", "unknown")),
        profile_source=str(profile.get("_loaded_from", "custom")),
        compared_count=pass_cnt + warn_cnt + fail_cnt,
        pass_count=pass_cnt,
        warn_count=warn_cnt,
        fail_count=fail_cnt,
        mean_abs_rel_err_pct=mean_rel,
        items=items,
    )


def format_benchmark_report(res: BenchmarkResult, fit: CalibrationFitReport | None = None) -> str:
    lines = [
        f"=== AutoTowerEX Tower 8 Benchmark ({res.preset_name}) ===",
        f"Shape={res.team_shape} | Runs={res.n_runs} (Completed={res.completed_runs}, {res.completion_rate*100:.1f}%) | "
        f"Seed={res.seed} | Wall={res.elapsed_wall_sec:.2f}s ({res.runs_per_sec:.0f} runs/s)",
        f"Profile={res.profile_version} ({res.profile_source}) | Aborts: F2_650={res.aborted_f2_650}, F5_no650={res.aborted_f5_no650}, F12={res.aborted_f12}",
        "",
        "Primary Ceiling KPIs (1h / 2h / 4h session expected best & upper-tail quantiles):",
        f"  Expected Best  : 1h={res.expected_best_1h:6.2f} | 2h={res.expected_best_2h:6.2f} | "
        f"4h={res.expected_best_4h:6.2f} ({res.total_sim_hours:.1f} sim hrs)",
        f"  Ceiling Quant  : P90={res.ceiling_dps_p90:6.2f} | P95={res.ceiling_dps_p95:6.2f} | "
        f"P99={res.ceiling_dps_p99:6.2f} | Max={res.ceiling_dps_max:6.2f}",
        f"  Edited Score   : {res.edited_score_mean:7.1f} +/- {res.edited_score_std:.1f}  CI95=[{res.edited_score_ci95[0]:.1f}, {res.edited_score_ci95[1]:.1f}]",
        "",
        "Edited Score Distribution:",
        "  " + " | ".join(f"{k}: {v['rate']*100:.1f}%({v['count']})" for k, v in res.score_histogram.items()),
        "",
        "Economy & Progression Medians (p25 / p50 / p75):",
        f"  F5 Coins       : {res.metrics['f5_coins']['p25']:.0f} / {res.metrics['f5_coins']['p50']:.0f} / {res.metrics['f5_coins']['p75']:.0f}",
        f"  F12 Coins      : {res.metrics['f12_coins']['p25']:.0f} / {res.metrics['f12_coins']['p50']:.0f} / {res.metrics['f12_coins']['p75']:.0f} (12F pass: {res.f12_pass_rate*100:.1f}%)",
        f"  F19 Coins      : {res.metrics['f19_coins']['p25']:.0f} / {res.metrics['f19_coins']['p50']:.0f} / {res.metrics['f19_coins']['p75']:.0f}",
        f"  F12 Core Notes : {res.metrics['f12_core_notes']['p25']:.0f} / {res.metrics['f12_core_notes']['p50']:.0f} / {res.metrics['f12_core_notes']['p75']:.0f}",
        f"  Final Grabs    : {res.metrics['final_grabs']['p25']:.0f} / {res.metrics['final_grabs']['p50']:.0f} / {res.metrics['final_grabs']['p75']:.0f}",
        f"  Harmony Edited : {res.metrics['edited_harmony_sum']['p25']:.1f} / {res.metrics['edited_harmony_sum']['p50']:.1f} / {res.metrics['edited_harmony_sum']['p75']:.1f}",
        "",
        "Upper-Tail Ceiling (p50 / p90 / p99 / p995 / max):",
        f"  Ceiling DPS    : {res.metrics['edited_ceiling_dps']['p50']:.2f} / {res.metrics['edited_ceiling_dps']['p90']:.2f} / "
        f"{res.metrics['edited_ceiling_dps']['p99']:.2f} / {res.metrics['edited_ceiling_dps']['p995']:.2f} / {res.metrics['edited_ceiling_dps']['max']:.2f}",
        f"  Total Grabs    : {res.metrics['final_grabs']['p50']:.0f} / {res.metrics['final_grabs']['p90']:.0f} / "
        f"{res.metrics['final_grabs']['p99']:.0f} / {res.metrics['final_grabs']['p995']:.0f} / {res.metrics['final_grabs']['max']:.0f}",
        f"  Opt Lvls Edit  : {res.metrics['optional_levels_edited']['p50']:.1f} / {res.metrics['optional_levels_edited']['p90']:.1f} / "
        f"{res.metrics['optional_levels_edited']['p99']:.1f} / {res.metrics['optional_levels_edited']['p995']:.1f} / {res.metrics['optional_levels_edited']['max']:.0f}",
        f"  High Harmony   : {res.metrics['high_harmony_levels_edited']['p50']:.1f} / {res.metrics['high_harmony_levels_edited']['p90']:.1f} / "
        f"{res.metrics['high_harmony_levels_edited']['p99']:.1f} / {res.metrics['high_harmony_levels_edited']['p995']:.1f} / {res.metrics['high_harmony_levels_edited']['max']:.0f}",
        f"  F20 Dead Coins : {res.metrics['coins_end']['p50']:.0f} / {res.metrics['coins_end']['p90']:.0f} / "
        f"{res.metrics['coins_end']['p99']:.0f}",
        f"  Invariants     : max_+3={res.invariant_checks['max_plus3_used']}/10, +3_after_cap={res.invariant_checks['plus3_offered_after_cap_total']}, "
        f"max_enh+2={res.invariant_checks['max_enhance_plus2_procs']}/5, cap_violations={res.invariant_checks['cap_violation_offers_total']}, "
        f"exp_mismatch={res.invariant_checks['team_exp_draws_mismatch']}",
    ]
    if fit is not None:
        lines.append("")
        lines.append(
            f"Sim-vs-Real Calibration Fit ({fit.profile_source}): "
            f"PASS={fit.pass_count} WARN={fit.warn_count} FAIL={fit.fail_count} "
            f"| MeanAbsRelErr={fit.mean_abs_rel_err_pct if fit.mean_abs_rel_err_pct is not None else 'N/A'}%"
        )
        if not fit.items:
            lines.append("  (No empirical_targets in loaded profile yet — run calibrator.py to populate)")
        for it in fit.items:
            rel_s = f"{it.rel_diff_pct:5.1f}%" if it.rel_diff_pct is not None else f"{it.abs_diff:+6.3f}"
            lines.append(
                f"  [{it.status:4s}] {it.metric:<20s} sim={it.sim_value:8.3f}  real={it.real_value:8.3f} (n={it.real_n:<3d})  diff={rel_s}"
            )
    return "\n".join(lines)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="AutoTowerEX Tower 8 Production-in-the-Loop Simulator & CRN Benchmark")
    parser.add_argument("--preset", default="light_721", choices=sorted(BENCHMARK_PRESETS.keys()), help="Built-in preset key")
    parser.add_argument("--share-code", default="", help="Custom 27B/59B ShareCode (overrides --preset)")
    parser.add_argument("--forbidden", default=None, help="Optional comma-separated forbidden potential names (overrides preset default)")
    parser.add_argument("--lang", default="cn", help="Preset language code (cn/tw/en/jp/kr)")
    parser.add_argument("--runs", type=int, default=1000, help="Number of Monte Carlo runs")
    parser.add_argument("--seed", type=int, default=42, help="Base deterministic RNG seed")
    parser.add_argument("--workers", type=int, default=1, help="Parallel worker processes (1=single-process)")
    parser.add_argument("--profile", default="", help="Optional path to calibration_profile.json")
    parser.add_argument("--no-650-abort", action="store_true", help="Disable 650 early abort")
    parser.add_argument("--no-12f-abort", action="store_true", help="Disable 12F checkpoint abort")
    parser.add_argument("--standard", action="store_true", help="Use Standard mode instead of GodRoll mode")
    parser.add_argument("--compare", default="", choices=[""] + sorted(BUILTIN_ABLATION_PRESETS.keys()), help="Run paired CRN ablation against built-in candidate override")
    parser.add_argument("--fit", action="store_true", help="Evaluate Sim-vs-Real calibration goodness-of-fit")
    parser.add_argument("--json-out", default="", help="Optional path to write full JSON results")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    target_code = args.share_code.strip() or args.preset
    forbidden_arg = (
        [x.strip() for x in args.forbidden.split(",") if x.strip()]
        if args.forbidden is not None
        else None
    )
    profile = load_calibration_profile(args.profile or None)
    base_ov = PolicyOverrides(
        enable_650_abort=not args.no_650_abort,
        enable_12f_abort=not args.no_12f_abort,
        god_roll_mode=not args.standard,
    )

    if args.compare:
        cand_ov = base_ov.with_updates(**BUILTIN_ABLATION_PRESETS[args.compare])
        ab = run_crn_ablation(
            target_code,
            base_ov,
            cand_ov,
            n_runs=args.runs,
            seed=args.seed,
            forbidden=forbidden_arg,
            lang=args.lang,
            calibration_profile=profile,
            workers=args.workers,
        )
        fit = evaluate_calibration_fit(ab.baseline, profile) if args.fit else None
        print(format_benchmark_report(ab.baseline, fit))
        print("")
        print(f"=== Paired CRN Ablation: Baseline vs {args.compare} (N={args.runs}, wall={ab.elapsed_wall_sec:.2f}s) ===")
        cd = ab.ceiling_deltas
        print(
            f"  [Session Best Deltas] Δ1h={cd['expected_best_1h_delta']:+.3f} | "
            f"Δ2h={cd['expected_best_2h_delta']:+.3f} | Δ4h={cd['expected_best_4h_delta']:+.3f} | "
            f"ΔP90={cd['p90_ceiling_dps_delta']:+.3f} | ΔP95={cd['p95_ceiling_dps_delta']:+.3f} | "
            f"ΔP99={cd['p99_ceiling_dps_delta']:+.3f}"
        )
        for k, d in ab.paired_deltas.items():
            sig = "*" if d.significant_95 else " "
            print(
                f"  {sig} {k:<32s} base={d.baseline_mean:8.3f}  cand={d.candidate_mean:8.3f}  "
                f"delta={d.delta_mean:+8.4f} CI95=[{d.delta_ci95[0]:+.4f}, {d.delta_ci95[1]:+.4f}] p={d.p_value:.4f} VR={d.variance_reduction_ratio:.1f}x"
            )
        if args.json_out:
            Path(args.json_out).write_text(json.dumps(ab.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return 0

    res = run_benchmark(
        target_code,
        base_ov,
        n_runs=args.runs,
        seed=args.seed,
        forbidden=forbidden_arg,
        lang=args.lang,
        calibration_profile=profile,
        workers=args.workers,
    )
    fit = evaluate_calibration_fit(res, profile) if args.fit else None
    print(format_benchmark_report(res, fit))
    if args.json_out:
        payload = res.to_dict(include_runs=False)
        if fit is not None:
            payload["calibration_fit"] = fit.to_dict()
        Path(args.json_out).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
