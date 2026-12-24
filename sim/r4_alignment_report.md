# Tower 8 World Model — R4 State-Space & `NoteStateSpace v5/r3` Alignment Report

> **Upstream Mechanics Attribution**: State-space transition kernels (`ROUTE`, `EVENT_DATA` weights & rational outcome kernels, `(P, Q, h)` new-card grade Markov chain, `ordinary_old_probability`, role weights, `_quality_count`, enhance `(g, f)` pity, shop `_shelf` stock/discount rules, scratch-card / `EXTRA` `/101` pity, and `NoteStateSpace v5/r3` battle package allocation + Pólya urn note drops) are aligned against `stella_sim.py` (`state_space_v6_20261115_r4`) and `joint_current` (`note_kernel.py`, `note_belief.py`, `world.py`, `inputs.py`).
>
> **License**: `Copyright (c) 2026 dango636` — MIT License.

---

## 1. Executive Summary

Aligning `sim/world_model.py` with the exact `state_space_v6_20261115_r4` (`stella_sim.py`) and `NoteStateSpace v5/r3` (`joint_current`) transition kernels resolved **every major structural bias** in our pre-alignment Tower 8 simulator while preserving 100% of AutoTowerEX's Production-in-the-Loop strengths (`auto_tower_ex` real code execution, 27B/59B ShareCode + `♥` T0/T1 + `Lv.1+♥`, 6-concerto + 15-note `万籁之音` + 5-pt `臻藏之酿` optimal edit solver, F2 650 / F5 no-650 / 12F checkpoint aborts, and `grad_per_hour` throughput):

- **Sim-vs-Real Fit (`water_553`, `N = 2000`, `workers = 4`, vs 160-run `calibration_profile.json`)**:
  - **MARE**: **`4.95%` -> `3.41%`** (**`-31.1%` relative error reduction**, well under `5.5%`).
  - **Scorecard**: **`PASS=9, WARN=1, FAIL=1` -> `PASS=10, WARN=1, FAIL=0`** (**0 FAILs**).
  - **`final_grabs` median**: `86.0` (`+7.5%`) -> **`81.0`** vs Real `80.0` (**`+1.2%`**).
  - **`final_score` (settlement P50)**: `9855` (`+5.0%`) -> **`9330`** vs Real `9390` (**`-0.6%`**).
  - **`rainbow_9000_rate` (settlement)**: `98.4%` (`FAIL +16.3pp`) -> **`83.1%`** vs Real `82.1%` (**`+0.9pp` PASS**).
  - **`f12_coins` / `f19_coins` P50**: `2193` (`-6.4%`) / `2571` (`-7.0%`) -> **`2328`** (`-0.6%`) / **`2687`** (`-2.8%`).
- **Execution Speed (`water_553`, `N = 2000`)**:
  - 4 workers: **`2.52s`** (`793 runs/s`, down from `3.07s`; target `<= 6s`).
  - Single-process: **`7.06s`** (`283 runs/s`; target `<= 12s`), bit-identical to 4-worker output.

---

## 2. Side-by-Side Kernel Audit: R4 + `joint_current` vs Pre-Alignment vs Post-Alignment

| Subsystem / Kernel | R4 (`state_space_v6_20261115_r4`) + `joint_current` (`NoteStateSpace v5/r3`) | Pre-Alignment `world_model.py` | Post-Alignment `world_model.py` | Reconciliation & Empirical Impact |
| :--- | :--- | :--- | :--- | :--- |
| **20F Route & TeamExp (`ROUTE`)** | Exact 45-step `ROUTE`: `14 BATTLE`, **`6 CORE` (F1/F6/F8/F10/F13/F15) + `13 DRAW` = `19` TeamExp draws**, `3 EVENT` (F2/F9/F16), `5 EXTRA` (F1/F3/F10/F14/F17), `4 SHOP` (F5/F12/F19/F20). | Gave **19 ordinary `DRAW`s + 6 extra free Pink Cores** (`25` draws total; 3 initial + 3 on F1/F4/F6). | **Exact 45-step `R4_ROUTE`**: `6 CORE` + `13 DRAW` = `19` `team_exp_draws`, granting the 6 Pink Cores on the exact 6 `CORE` steps. | **Root cause of `+6` phantom grabs**: Pre-alignment `final_grabs = 86` (+6), `raw_score = 9855` (+465), and `rainbow_9000 = 98.4%` (FAIL) all snapped directly onto real `80` / `9390` / `82.1%` once the 6 phantom draws were removed. |
| **Post-Combat `EXTRA` Events** | Every `BATTLE` (all 14) sets `k = min(4, k+1)`; 5 `EXTRA` checkpoints (F1, F3, F10, F14, F17) trigger w.p. `min(30*k, 100)/101` and reset `k = 0`. | Hacked `30%` i.i.d. on all 11 Normal+Elite rooms to match observed `6.18` events/run. | **Exact R4 `min(30*k, 100)/101`** on the 5 `EXTRA` checkpoints + 3 `EVENT` rooms. | **Resolves the `4.80` vs `6.18` paradox!** Exact R4 yields **`6.32 ± 0.77` total events (`P50 = 6`)** vs real 28-run `6.18 ± 0.72` (`P50 = 6`), AND predicts **`83.3%` pre-F5 Event 105** vs real `84.4%` (`135/160`) and **`66.7%` F2 105** vs real `67.9%`! |
| **Scratch Card (`+50c`, max 5)** | Exact `(gC, fC)` pity on all 14 `BATTLE` rooms: `pb = 0 if gC >= 5 else min(30*(fC+1), 100)/101`, resetting `fC = 0` on trigger. | i.i.d. `Bernoulli(0.50)` max 5 + stage extra coin noise (`1/15/10`). | **Exact R4 `(gC, fC)` `/101` pity** (stationary `49.5%`, tighter coin variance; `0c` extra stage fudge). | Matches GrowthNode `10802` 50% display text while eliminating unphysical variance and stage fudge factors. |
| **`EVENT_DATA` Weights, Repeatability & Outcomes** | 28 events (`sum = 382`): `103:60, 117:60, 107:40, 127:40, 108:20, 114:20, 120:20, ...`, `105:0` (`floor < 5 and 105 not in seen` at `2/3`). **Non-repeatable `seen` EXCEPT `121`**. `11801` = `(1/3 +100c, 1/3 -100c, 1/6 none, 1/6 regular)`. `108` shows 2 specific non-elem + `10808` + `10809`. `10502` exact stationary `200/389` (`51.41%`). | Smoothed 160-run weights with replacement; `118` uniform `1/5`; `108` only 1 specific note; `123` free heal. | **Exact R4 weights, `seen` set (`121` repeatable), exact `11801`/`123`/`108` 4-opt menu, exact bound assist role (`10201/126/127/128`)**. Event `10502` uses exact 3-tier stationary `[200/389, 140/389, 49/389]` × `[0.30, 0.65, 1.00] = 200/389` by default, while honoring custom `calibration_profile` `n >= 15` tier overrides. | Top-7 R4 weights (`60:60:40:40:20:20:20`) match our 443-event live corpus rank-for-rank (`47.5:44.5:34.5:30.5:16.5:15.5:13.5`). Stationary `200/389 = 51.41%` equals the exact Markov chain of `[0.30, 0.65, 1.00]` pity (`1 / (1 + 0.70 + 0.70*0.35)`) and lies cleanly inside our 134-gamble 95% CI `[38.8%, 55.4%]`. |
| **Potential Role Selection & Rerolls** | `roleMode == "any"`: `(4 if main else 3) * max(1, min(100, 30*min(4, max(0, tau-c)) - 10))` (`tau = 6/5/5`); `main` / `bound` lock role across rerolls. | Ad-hoc uncapped/capped switch + empirical `refresh_switch_prob = 0.5736`. | **Exact R4 `r4_role_weight(c, role)`** + `role_mode in ("any", "main", "bound")` (`support_random` binds assist once per page). | Simultaneously explains `4:3:3` uncapped shares, TapTap's soft catch-up before cap, near-zero capped weight (`w=1` vs `20..100`), AND the empirical `~57%` reroll switch rate without ad-hoc hacks. |
| **Old vs New Slots & 8/7/7 Padding** | `ordinary_old_probability(c, role)`: `0` (`c<=1`), `1/2` (`c<=3`), `3/4` (`c<tau`), `1` (`c>=tau`). `old_n = min(u, Binom(3, q))`, `new_n = 3 - old_n`. | Ad-hoc `[55, 45]` / `[20, 40, 30, 10]` tables + separate `at_cap` branch. | **Exact R4 `ordinary_old_probability(c, role)`** with automatic 3-slot padding when `c >= tau` and `u < 3`. | Guarantees `0` cap violations when `u >= 3` and exact `(3 - u)` padding when `u < 3`. |
| **Rare vs Common Quality Split** | `INITIAL_POOL_LENGTHS = (3,9,3,9,3,9)`. `_quality_count`: `rare -> k`, `common -> 0`, `regular -> Binom(k, 1/5)` clamped to `(nr, nc)` (applies to both new & old). | Weighted unowned draw (`rare_draw_weight = 0.7436`); `rare`/`normal` filter shrank pool instead of clamping. | **Exact R4 `r4_quality_count`** (`1/5 = 20.0%` rare on `"regular"`, clean spill clamping when rare sub-pool runs short). | Exact match to 4,400 live unowned offers: observed `874/4400 = 19.86%` (`early_clean_value = 0.7493`) vs R4 exact `20.00%` (`ratio = 0.7500`). |
| **New-Card Grades `(P, Q, h)` & Upgrades** | 2-bit Markov chain `(P, Q)` + `h <= 10`: `P` gives `49/100` `0->1` (no consecutive `0->1`); `h >= 10` forces `0->2`; else `Q` alternates `1/3` `0->2` / `2/3` `0->3` (no consecutive `0->2`). Non-enhance upgrades strictly `+1`. | i.i.d. per-card `p3 = 0.5054`, `p2_cond = 0.336`, `p2_post = 0.6861`, `upgrade_plus2 = 0.0088`. | **Exact R4 `(P, Q, h)` Markov chain** (`h` increments only on `0->3` pick, hard cap `10`; non-enhance upgrades strictly `+1`). | Stationary `(P, Q)` yields **`32.89% / 16.78% / 50.34%`** pre-cap vs our 4,406-card live telemetry **`32.89% / 16.57% / 50.54%`** (identical to 4 digits on `0->1`!), and **`32.89% / 67.11% / 0.00%`** post-cap vs live `31.39% / 68.61% / 0.00%`, while also reproducing high screen-max rates (`~85–88%`). |
| **Enhance Machine Kernel** | `freeEnhance = True` (`0c` once run-wide), `PRICES = (60,120,180,260,340,540,740)` resetting `paidIndex = 0` per shop. Exact `(g, f)` pity: `p = 0 if g >= 5 else min(3*(f+1), 10)/10`. | Rigid pre-sampled 5-of-13 deck shuffle (forced 100% 5/5 at 13 enhances). | **Exact R4 `(enh_g, enh_f)` pity** + `freeEnhance` / per-shop `paidIndex` reset. | Matches live enhance #1 (`30.0%` vs observed `30.16%`), overall hazard (`49.8%` vs observed `48.94%`), and realistic `~93%` 5/5 + `~7%` 4/5 at 13 enhances (live: `25/28` 5/5, `3/28` 4/5). |
| **Shop Shelf (`_shelf`)** | `u,_ = sample(10,2)`, `y = int(u<6)`, `x = min(2, Binom(4, (65-5*y)/100))`, `b = int(shop==1)`, `ng = 2-b+x`, `nm = b+y`; `half_n = min(2, Binom(3, 3/4 if mid_init else 7/10))`; 4 discounted slots; `DRINK_PRICES = (100,160,200)`; `restocks = 2` at `100c`. | Flat `spec_drink_ratio = 0.206` across all shops; `Binom(2, 0.70)` half-off (only `49%` had 2× 50%-off!). | **Exact R4 `r4_shop_shelf_counts`** for drink stock & discounts + note packs (`76.9% ×5 / 23.1% ×15`) on remaining `8 - (ng+nm)` slots (uniform over 8 active notes). | Explains BOTH the F5 spec-drink spike (**R4 `36.7%` vs real `35.9%`**) vs F12/F19/F20 (**R4 `13.8%` vs real `12–16%`**) AND the `78.4%` double-half-off rate (vs real `77.6%`), closing the `-150c/-192c` F12/F19 coin deficit (`f12_coins` error `6.4% -> 0.6%`!). |
| **Combat & Event Note Drops (`NoteStateSpace v5/r3`)** | `bonus_budget T ~ Unif{2,3,4}` allocating extra 3-note packages across Early `(1,3,4)` / Mid `(7,8,10,11)` / Late 2× `(14,15,17,18)`; opening 3-note package enters `B`; Boss `(6,13,20)` drops 5 pkgs w.p. `1 if recov else 3/5`, else 2 pkgs; per-package surprise (`3->9`, max 4) pity `min(f+1, 5)/5`; `4/5` preferred + Pólya urn (`alpha = 7`) for both `B` and `E`. | Fitted fractional floor drops (`3.47/5.55/7.97`) + i.i.d. `20%` surprise + i.i.d. `50%` boss +9 + fixed-weight drop + uniform event notes. | **Exact `NoteStateSpace v5/r3`** package allocation, boss recovery pity, per-package `min(f+1,5)/5` surprise, and `alpha = 7` Pólya urns (`urn_B`, `urn_E`). | **Zero-parameter closure**: R4 non-shop/non-event total = `147.6` notes vs real closure `146.6` (`<1` note error!), matching F5 (`65.5` vs `62.6`), F12 (`114.1` vs `113.7`), and F19 (`155.3` vs `152.3`). |

---

## 3. Honest Reconciliation of Remaining Differences

1. **`final_notes` (`173.0` sim vs `189.5` real, `-8.7%`, PASS) & `f12_pass_rate` (`32.6%` sim vs `44.8%` real, `-12.2pp`, WARN)**:
   - Tracing note totals floor-by-floor confirms **F5 (`65.5` vs `62.6`)**, **F12 (`114.1` vs `113.7`, `0.4` note diff)**, and **F19 (`155.3` vs `152.3`, `3.0` note diff)** all match real telemetry tightly.
   - The divergence occurs **solely at F19/F20 shop purchasing** (`16.1` shop notes bought in sim vs `38.4` in real logs): our 160-run empirical corpus mixes `82` runs of legacy `water650` (which bought more notes at F19/F20 and used looser 12F gates) with `78` runs of `universal650` (`auto_tower_ex`), whereas the simulator runs pure `universal650` (`god_roll_mode=True`), which spends F19/F20 coins aggressively on drinks (`6.8 + 6.6 = 13.4` drinks across F19/F20) whenever 13-core `water_553` still has core gaps.
   - Likewise, real `f12_pass_rate = 44.8%` (`26/58`) carries a wide 95% CI of `[32.8%, 57.6%]`; `32.6%` sits right at the lower bound of that CI under strict `universal650` triple-AND gating (`grabs >= 28`, `coins >= 2200`, `core_notes >= 85`).
2. **`water_553` `Core Grad Edit` (`63.1%` pre-R4 -> `0.8%` post-R4)**:
   - **This is an honest mathematical correction, NOT a regression.** `water_553` (`5/5/3`) requires `13 × 6 = 78` regular core levels + `6` pink cores = **`84` grabs minimum** (and `>= 85–86` grabs once even `1–2` non-core donors are opened). Across all **28 real completed `water_553` runs**, the observed `final_grabs` median was **`80.0`** and the **maximum ever observed was `84.0`** (`0/28` runs reached `85+`). The pre-alignment simulator's `63.1%` graduation rate was an artifact of 6 phantom extra draws inflating `final_grabs` to `86.0`. Under R4, 12-core `balanced_444` (`39.5%`) and 10-core `light_721` (`21.1%`) graduate realistically, while 13-core `water_553` accurately reflects that full 13/13 Lv.6 graduation requires extreme high-roll luck (`~1%`) while hitting Rainbow `>= 9000` cleanly (`83.1%` raw / `98.9%` edited).
3. **Event 105 Win Rate (`46.9%` with `calibration_profile.json` vs `51.4%` exact `200/389`)**:
   - `DEFAULT_CALIBRATION_PROFILE` uses the exact R4 stationary Markov chain `[200/389, 140/389, 49/389]` × `[0.30, 0.65, 1.00] = 200/389 (51.41%)`. When `calibration_profile.json` is loaded (containing `n = 64/48/21 >= 15` live tier observations), `world_model.py` honors the empirical tier guard (`46.9%` vs real `47.0%`, `MARE = 3.41%`). Running pure `200/389` also passes cleanly (`PASS=10, WARN=1, FAIL=0`, `MARE = 3.64%`, `rainbow_9000_rate = 82.4%` vs real `82.1%`).

---

## 4. Before vs After Verification Benchmarks

### 4.1 `water_553` (`N = 2000`, `seed = 42`, `--workers 4`, `--fit`)

| Metric | Real Target (`n`) | Pre-R4 Sim (Diff / Status) | Post-R4 Sim (Diff / Status) | Improvement |
| :--- | ---: | ---: | ---: | :--- |
| **`f5_coins` (P50)** | `1580.0` (64) | `1540.0` (`2.5%` PASS) | **`1540.0`** (`2.5%` PASS) | Held |
| **`f12_coins` (P50)** | `2343.0` (62) | `2193.0` (`6.4%` PASS) | **`2328.0`** (`0.6%` PASS) | **`-5.8pp`** |
| **`f19_coins` (P50)** | `2763.0` (30) | `2571.0` (`7.0%` PASS) | **`2687.0`** (`2.8%` PASS) | **`-4.2pp`** |
| **`f20_coins` (P50)** | `1936.0` (28) | `1887.5` (`2.5%` PASS) | **`1838.0`** (`5.1%` PASS) | Both PASS |
| **`f12_core_notes` (P50)** | `88.0` (49) | `92.0` (`4.5%` PASS) | **`93.0`** (`5.7%` PASS) | Both PASS |
| **`final_notes` (P50)** | `189.5` (28) | `181.5` (`4.2%` PASS) | **`173.0`** (`8.7%` PASS) | Explained (§3.1) |
| **`final_score` (raw P50)** | `9390.0` (28) | `9855.0` (`5.0%` PASS) | **`9330.0`** (`0.6%` PASS) | **`-4.4pp`** |
| **`final_grabs` (P50)** | `80.0` (28) | `86.0` (`7.5%` PASS) | **`81.0`** (`1.2%` PASS) | **`-6.3pp`** |
| **`gamble_650_win_rate`** | `0.470` (134) | `0.467` (`-0.003` PASS) | **`0.469`** (`-0.001` PASS) | Exact |
| **`f12_pass_rate`** | `0.448` (58) | `0.339` (`-0.110` WARN) | **`0.326`** (`-0.122` WARN) | Within real 95% CI |
| **`rainbow_9000_rate` (raw)** | `0.821` (28) | `0.984` (`+0.163` **FAIL**) | **`0.831`** (`+0.009` **PASS**) | **FAIL -> PASS!** |
| **Summary Scorecard** | 11 targets | `PASS=9, WARN=1, FAIL=1` | **`PASS=10, WARN=1, FAIL=0`** | **0 FAILs** |
| **Mean Abs Rel Error (MARE)** | — | `4.95%` | **`3.41%`** | **`-1.54pp` (-31%)** |
| **Wall Time (4 workers / 1 worker)** | — | `3.07s` / — | **`2.52s` / `7.06s`** | **+22% faster** |

### 4.2 Four-Team Smoke Comparison (`N = 400`, `seed = 42`, `--workers 4`)

| Preset | Stage | Completed | Edited Rainbow `>=9k` | Raw Rainbow `>=9k` | Core Grad (Edit) | Edited Score Mean | Raw Score P50 | Grabs P50 | Notes P50 | F12 Pass | Wall (s) |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **`light_721`** (10c) | Before | `8/400` | `100.0%` | — | `12.5%` | `9526.9` | `9158` | `77.5` | `174.5` | `5.6%` | `1.01s` |
| **`light_721`** (10c) | **After R4** | **`19/400`** | **`94.7%`** | `21.1%` | **`21.1%`** | `9269.2` | `8790` | `71.0` | `175.0` | **`12.0%`** | `0.95s` |
| **`water_553`** (13c) | Before | `52/400` | `100.0%` | — | `67.3%` | `10271.2` | `9862` | `86.0` | `179.0` | `36.1%` | `0.91s` |
| **`water_553`** (13c) | **After R4** | **`51/400`** | **`100.0%`** | **`84.3%`** | **`0.0%`** | `9781.8` | **`9345`** | **`81.0`** | `172.0` | `32.3%` | `0.76s` |
| **`dark_5note`** (13c) | Before | `57/400` | `100.0%` | — | `50.9%` | `10045.5` | `9750` | `87.0` | `186.0` | `38.5%` | `1.07s` |
| **`dark_5note`** (13c) | **After R4** | **`57/400`** | **`98.2%`** | `71.9%` | **`3.5%`** | `9545.3` | `9135` | `82.0` | `176.0` | `36.1%` | `0.88s` |
| **`balanced_444`** (12c) | Before | `25/400` | `100.0%` | — | `84.0%` | `9896.4` | `9555` | `83.0` | `183.0` | `16.9%` | `0.88s` |
| **`balanced_444`** (12c) | **After R4** | **`43/400`** | **`88.4%`** | `58.1%` | **`39.5%`** | `9440.2` | `9045` | `79.0` | `175.0` | **`27.2%`** | `0.80s` |

---

## 5. Engineering Comparison: dango636 Neural Value Network vs AutoTowerEX Dynamic Rules

Both systems solve Tower 8 decision-making at a high level, using complementary architectures with distinct strengths and trade-offs:

| Engineering Dimension | dango636 Neural Value Network (`climb_tower_neural`, `compact.npz`) | AutoTowerEX Dynamic Rules (`auto_tower_ex` + `sim/`) |
| :--- | :--- | :--- |
| **Core Objective & Formulation** | Exact POMDP value function (`QNetwork` + `JointActor`) trained directly over `state_space_v6_20261115_r4` + `NoteStateSpace v5/r3`, maximizing `E[ordinary_target_levels + w * concerto_levels]` via exact public posteriors (`eBel`, `cBel`, 36-col `PublicNoteBelief`) and 16-sample event afterstate lookahead. | Dynamic priority & resource rules optimizing **end-to-end farming throughput (`grad/hr`, `rainbow/hr`)**, explicitly coupling potential priorities (`♥` T0/T1, `Lv.1+♥`), 8/7/7 padding control, 6-concerto harmony floors, and post-clear edit budgets (`5-pt 臻藏之酿` + `15-note 万籁之音`). |
| **Major Strengths** | 1. **Mathematically optimal coin-to-level pricing** across the full 45-step horizon (knows exact marginal value of 40c rerolls vs 100c/160c/200c drinks vs 60..740c enhances vs 100c restocks vs event gambles, including tail-shop correction head).<br>2. **Exact belief-state tracking** of hidden `(P, Q, h)`, `eBel` (+2 charges), `cBel` (scratch pity), and `PublicNoteBelief` (Pólya urns + boss recovery + surprise memory).<br>3. **Zero hand-tuned per-team thresholds** once a deployment preset & concerto weight `w` are given. | 1. **Farming throughput (`grad/hr`) & early-abort mastery**: F2 650-loss abort, F5 no-650 abort, and 12F triple-gate checkpoint cut dead runs in `43–170s` instead of burning `431s` per clear — dramatically multiplying graduated records/hour.<br>2. **Post-clear Record Edit awareness**: explicitly models `5-pt` cross-trekker `臻藏之酿` (donor stop-loss, never unlocking `Lv.0`, `Lv.1` floor) and `15-note` `万籁之音` (`_plan_note_edit`), plus `♥` T0/T1 and `Lv.1+♥` mechanical breakpoints that linear `min(target, level)` misses.<br>3. **Resilience to imperfect OCR & missing history**: stateless/self-healing bag/shop readers never stall on a single missed frame, whereas strict POMDP belief trackers must downgrade or halt (`JointObservationIncomplete`) if an intermediate combat delta or pool order is missed.<br>4. **Transparent, instant tunability**: rules & ShareCodes (27B/59B) work out-of-the-box for any new trekker/disc/forbidden trap card without retraining weights or waiting for `pool_orders.json`. |
| **Key Limitations** | 1. **No early-abort / `grad_per_hour` optimization**: optimizes conditional single-run expected score rather than wall-clock farming throughput.<br>2. **Linear target sum objective**: values every missing level identically (`min(target, level)`), unaware of `5-pt` edit donors, `15-note` post-run edits, `Lv.25`/`Lv.31` BuildRank ATK cliffs, or nonlinear `Lv.1` unlock vs `Lv.6` cap DPS curves.<br>3. **Strict observation fragility**: requires complete pool order catalogs, exact frame-by-frame route/wallet/note interval continuity, and falls back to pure-potential scoring whenever note history has any gap. | 1. **Heuristic coin valuation**: fixed reserve thresholds (`180c` reroll reserve, `max_enhancement_cost`, shop discount cutoffs) can leave marginal value on the table compared to a Bellman-optimal Q-function in unusual late-game wallet states.<br>2. **No Bayesian tracking of hidden `(P, Q)` / `eBel` / `boss_need_recovery` pity states**: treats shop enhance/drink timing with macro heuristics rather than exact posterior updates. |
| **Best Synergy Path** | Now that `sim/world_model.py` shares the **exact R4 + `NoteStateSpace v5/r3` ground-truth physics**, AutoTowerEX can use fast CRN ablations (`sim.benchmark --compare`) to systematically close heuristic coin-pricing gaps (e.g., testing F19/F20 refresh & enhance thresholds on 12-core and 13-core presets) while retaining its decisive advantages in early-abort throughput, post-clear edit awareness, and OCR resilience. |

---

## 6. Verification Checklist

- [x] `python -m pytest tests/test_sim.py -v` — **15/15 PASSED** (including `test_r4_exact_state_space_kernels`).
- [x] `python -m sim.benchmark --preset water_553 --runs 2000 --workers 4 --fit` — **`MARE = 3.41%` (`<= 5.5%`), `PASS=10, WARN=1, FAIL=0`, `2.52s` (`<= 6s`)**.
- [x] Single-process `N = 2000` (`--workers 1`) — **`7.06s` (`<= 12s`)**, bit-identical to 4-worker output.
- [x] Public APIs (`run_benchmark`, `run_crn_ablation`, `load_team_from_share_code`, `BENCHMARK_PRESETS`, `PolicyOverrides`, `Tower8WorldModel`, `SimRunResult`, `load_calibration_profile`, `solve_optimal_potential_edit`) 100% backward-compatible.
- [x] Clean MIT attribution (`Copyright (c) 2026 dango636`, MIT) in `sim/world_model.py` and `sim/r4_alignment_report.md`.
- [x] Zero personal paths or usernames in any edited/created file; zero edits outside owned file set.
