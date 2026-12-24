# Tower 8 Simulator Calibration Report

- **Profile Version**: `1.0.0`
- **Generated At**: `2026-12-24T19:17:29Z`
- **Community Priors Integrated**: `Yes`

## 1. Deduplicated Real-Run Corpus Summary

All real runs were parsed across local Python agent logs, structured JSONL debug traces, settlement summary logs, UI monitor logs, and line-streamed MaaFramework debug archives (`maafw*.log*`), with strict synthetic unit-test burst filtering and cross-source timestamp deduplication.

| Metric | Value |
| :--- | ---: |
| Total deduplicated real runs | **160** |
| Completed 20F runs | **28** |
| Resolved 650 gambles (wins / total) | **63 / 134** (47.0%) |
| 12F checkpoint passed / aborted | **26 / 32** (44.8% pass) |
| Observed 8-slot shop pages | **205** (1640 slots) |
| Classified real event encounters | **443** |
| Streamed MaaFw log lines (files) | **7,753,819** (16 files) |
| Rainbow `>= 9000` rate (reconciled formula score) | **23 / 28** (82.1%) |

## 2. Key Empirical Mechanics Verified from Live Logs

1. **Shop Refresh Cost is `100` Coins (`Tier C/Live Proof`)**: Across **53/53** observed shop refreshes (both regular F19 and final F20 shops), every refresh deducted exactly **100 coins** (contradicting the legacy 50-coin assumption; official CN `StarTowerGrowthNode.json` contains no shop-refresh discount node).
2. **Enhance Machine Cost Ladder Resets Per Shop**: Only the **very first enhance of the run** (F5 #1) is free (`0c`, GrowthNode `10801`, observed `64/64`). Each subsequent shop (F12, F19, F20) resets its ladder start to **`60c`** (observed `97/120` starting at `60c`: `60 -> 120 -> 180 -> 260 -> 340 -> 540 -> 740`).
3. **8-Slot Shop Shelf Composition & Per-Visit Spec-Drink Decay**: Real 8-slot shop pages average **4.36 potential drinks** and **3.64 note packs** (drinks/page distribution: `{'2': 0.0195, '3': 0.0829, '4': 0.4146, '5': 0.4829}`; `×5` vs `×15` note packs = `76.9%` vs `23.1%`). Drinks/page stays invariant across visits (`F5: 4.31`, `F12: 4.43`, `F19: 4.42`, `F20: 4.34`), while Main-specified drink share decays as Main approaches the 8/7/7 cap (`F5: 35.9%` -> `F12: 15.8%` -> `F19: 15.2%` -> `F20: 12.0%`, reconciling TapTap's ~30% early-shop claim with the 20.6% run-wide average). Discounted slots per page = **4** in `205/205` pages (100% match to GrowthNode `20802`).
4. **Event 105 (650 Gamble) 3-Pick Pity, Stage-1 Front-Loading & Post-Combat Room Count**: Event 105 appears on **F2 in 67.9%** of runs and before F5 in **84.4%** of runs, with **0%** occurrence post-F5. Official 3-pick pity (`30% -> 65% -> 100%`, resetting on win) yields stationary win rate **`51.41%`** and tier shares `[51.4%, 36.0%, 12.6%]`, matching our live sample (**63/134 = 47.0%**, blended **`48.0%`**). **Critical empirical cross-check on post-combat events**: completed runs average **6.18** total events (`p50=6`, `min=5`, `max=7`, `n=28`), rejecting the 6-Normal-room-only `4.80` interpretation (`>10σ`) and confirming that all **11 Normal + Elite battle rooms** roll the `30%` post-combat event (`expected = 6.23`).
5. **Potential RNG Invariants & Tier-D Fits**: Global `10×` `0->3` cap holds strictly (`0` `0->3` offers after 10 picked `0->3` across `137` post-cap new cards; per-card `0->3` before cap = `50.5%` -> screen `>=1` `+3` = `85.3%`; per-card `0->2` after cap = `68.6%` -> screen `max==2` = `87.7%`, mathematically reconciling per-card rates with prior `70%`/`88.5%` screen figures). Regular (non-enhance) upgrade `+2` rate is **`0.88%`** (`11/1265`). Non-specified refresh trekker switch rate is **`57.4%`** (`n=540`; specified drinks = `0.0%`). Enhance `+2` empirical hazard while `<5` charges remain averages **`48.9%`** (`208/425` screens, `25/28` completed runs hitting `5/5`, rejecting pure i.i.d. `Bernoulli(0.30)`). Unowned Rare (`3/12`) vs Normal (`9/12`) per-card offer weight ratio is **`0.7436`** (`n=4400`, early `<=2` owned clean subset = `0.7493`, `n=1261`, tier `Tier C`).

## 3. Economy & Note-Drop Calibration

### Observed Coins by Shop Visit (650-Won Runs)

| Shop | n | Mean | P25 | P50 | P75 | Std |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| F5 | 64 | 1579.5 | 1540.0 | 1580.0 | 1630.0 | 89.7 |
| F12 | 62 | 2305.9 | 2153.2 | 2343.0 | 2447.5 | 226.9 |
| F19 | 30 | 2730.1 | 2628.2 | 2763.0 | 2865.8 | 198.9 |
| F20 | 28 | 1901.5 | 1570.8 | 1936.0 | 2103.8 | 333.4 |

- **Inter-stage extra coin residual** (beyond base `80/320/700` + `50%×50c` max-5 scratch cards + tracked events): Stage 1 = `1c` (clean residual mean `1.0c`, `n=50`), Stage 2 = `15c`, Stage 3 = `10c`; F20 Boss delta = `700.0c` (`n=0`).
- **Calibrated combat base note drops**: `normal = 3.47`, `elite = 5.55`, `boss = 7.97` (14 combat floors sum = `72.48` base notes; solved from aligned `42+3=45` starting notes + `15.67` surprise + `13.5` boss bonus + `5.64` empirical event net + `38.39` shop bought -> closes F5 total mean `62.56`, F12 core mean `91.5` / P50 `88.0`, and F20 total mean `190.64`).

## 4. Event 105 Tiers & Top Event Weights

| Event 105 Tier | Share | Wins / n | Empirical Win Rate |
| :--- | ---: | ---: | ---: |
| 30pct | 48.1% | 18 / 64 | 28.1% |
| 65pct | 36.1% | 24 / 48 | 50.0% |
| 100pct | 15.8% | 21 / 21 | 100.0% |

## 5. Wall-Clock Timing Distribution (Outlier-Trimmed Seconds)

| Phase | n | Mean (s) | P25 (s) | P50 (s) | P75 (s) | Std (s) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| F2 650-loss abort | 65 | 43.6 | 32.0 | 43.0 | 52.0 | 12.2 |
| F5 no-650 abort | 24 | 50.4 | 48.0 | 50.0 | 52.0 | 5.2 |
| F12 checkpoint abort | 31 | 170.3 | 159.5 | 170.0 | 181.0 | 12.1 |
| Full 20F clear | 24 | 431.2 | 425.8 | 434.0 | 439.2 | 15.4 |
| Per shop visit (active) | 152 | 66.3 | 51.8 | 66.0 | 78.0 | 19.3 |

## 6. Empirical Targets for Automated Sim-vs-Real Fit (`sim/benchmark.py`)

| Target Metric | n | Point (P50 / Rate) | Mean | P25 – P75 / 95% CI |
| :--- | ---: | ---: | ---: | :--- |
| `f5_coins` | 64 | 1580.0 | 1579.5 | 1540.0 – 1630.0 |
| `f12_coins` | 62 | 2343.0 | 2305.9 | 2153.2 – 2447.5 |
| `f19_coins` | 30 | 2763.0 | 2730.1 | 2628.2 – 2865.8 |
| `f20_coins` | 28 | 1936.0 | 1901.5 | 1570.8 – 2103.8 |
| `f12_core_notes` | 49 | 88.0 | 91.5 | 79.0 – 104.0 |
| `final_score` | 28 | 9390.0 | 9461.8 | 9127.5 – 9832.5 |
| `final_grabs` | 28 | 80.0 | 78.1 | 75.0 – 81.0 |
| `final_notes` | 28 | 189.5 | 190.6 | 181.5 – 196.8 |
| `gamble_650_win_rate` | 134 | 47.0% | 63/134 | [38.8%, 55.4%] |
| `f12_pass_rate` | 58 | 44.8% | 26/58 | [32.8%, 57.6%] |
| `rainbow_9000_rate` | 28 | 82.1% | 23/28 | [64.4%, 92.1%] |

## 7. Community Priors vs Local Logs Cross-Check

Loaded `sim/community_priors.json` (`v1.0.0`, `13` cited Tier A–C sources).

| Parameter | Community Prior / Range (Tier) | Local Empirical (n) | Selected | Resolution | Status |
| :--- | :--- | :--- | ---: | :--- | :--- |
| `events.event_105_win_prob` | 0.5141 (Tier B) | 0.4701 (n=134) | 0.4803 | beta_binomial_blend(prior_n=40) | **MINOR_DIFF** |
| `events.event_105_f2_prob` | 0.645 (Tier B) | 0.6792 (n=159) | 0.6792 | local_live_invariant | **MINOR_DIFF** |
| `events.expected_total_events_per_run` | 4.8 (Tier B) | 6.18 (n=28) | 6.18 | local_live_invariant | **DISCREPANCY** |
| `potentials.refresh_trekker_switch_prob` | 0.562 (Tier C) | 0.5741 (n=540) | 0.5736 | beta_binomial_blend(prior_n=20) | **MATCH** |
| `potentials.new_card_plus3_prob_before_cap (screen_vs_card)` | 0.7 (Tier C) | 0.5054 (n=4406) | 0.5054 | local_live_invariant | **DISCREPANCY** |
| `potentials.new_card_plus2_prob_after_cap (screen_vs_card)` | 0.885 (Tier C) | 0.6861 (n=137) | 0.6861 | local_live_invariant | **DISCREPANCY** |
| `potentials.upgrade_plus2_prob` | 0.014 (Tier C) | 0.0087 (n=1265) | 0.0088 | beta_binomial_blend(prior_n=15) | **MATCH** |
| `potentials.rare_vs_normal_draw_weight_ratio` | 0.7 [0.35, 1.0] (Tier D) | 0.7436 (n=4400) | 0.7436 | local_live_invariant | **IN_RANGE** |
| `shop.refresh_cost` | 100.0 (Tier C) | 100.0 (n=53) | 100.0 | local_live_invariant | **MATCH** |
| `shop.spec_drink_share_of_drinks` | 0.3 (Tier B) | 0.2058 (n=894) | 0.2058 | local_live_invariant | **DISCREPANCY** |
| `economy.extra_coin_per_stage_estimate.stage1` | 50.0 [0, 120] (Tier D) | 1.0 (n=50) | 1.0 | local_live_invariant | **IN_RANGE** |
| `notes.stage_base_note_drops.normal` | 5.0 [3.0, 8.0] (Tier D) | 3.47 (n=28) | 3.47 | local_live_invariant | **IN_RANGE** |
| `notes.stage_base_note_drops.elite` | 9.0 [6.0, 13.0] (Tier D) | 5.55 (n=28) | 5.55 | local_live_invariant | **OUT_OF_RANGE** |
| `notes.stage_base_note_drops.boss` | 14.0 [9.0, 18.0] (Tier D) | 7.97 (n=28) | 7.97 | local_live_invariant | **OUT_OF_RANGE** |
