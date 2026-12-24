# Tower 8 (Difficulty 8) Mechanics Research & Evidence Audit

> **Purpose**: Ground-truth specification for the AutoTowerEX Tower 8 World Model (`sim/world_model.py`) and Bayesian / empirical calibrator (`sim/calibrator.py`), combining **official CN unpacked game JSON tables**, **official CN/JP/EN patch notices**, **cross-language community studies** (CN NGA/Bilibili/TapTap, TW Bahamut, JP wikiru/game8/hohzuki-tries/raval-hurei/osaboritools, EN Miraheze/Reddit/GitHub), and **live telemetry cross-checks**.
>
> Machine-readable priors companion: [`sim/community_priors.json`](community_priors.json).

---

## 0. Evidence Tier Discipline

Every numeric parameter and rule in this report is explicitly tagged:

| Tier | Definition | How `@calibrator` & `@sim-engine` Should Use It |
| :--- | :--- | :--- |
| **Tier A** | Official CN unpacked JSON tables (`Hiro420/StellaSoraData`, `CN/bin/*.json` + `language/zh_CN/*.json`) or official CN/EN/JP patch notices. | **Hard structural lock** — never override with noisy heuristics unless live logs reveal a subsequent server hotfix. |
| **Tier B** | Verified online community studies, wikis, or open-source tools/emulators (cited with URL & scope; emulator approximations explicitly flagged). | **Informative prior & structural guardrail** — adopt directly where consistent with Tier A, and verify numerical claims against live logs. |
| **Tier C** | Prior empirical telemetry from live Tower 8 runs (`67+` runs in `tower8_cn_mechanics.md` and `160`-run calibrator audit). | **Empirical benchmark / calibration anchor** — primary ground truth for server-side RNG absent from client tables. |
| **Tier D** | Server-side unconfirmed parameter absent from client JSON and without rigorous published sample counts. | **Explicit `[low, high]` prior** — MUST be fitted by `sim/calibrator.py` from live logs rather than fabricated as certainty. |

---

## 1. Landscape Audit: Open-Source Emulators, Data Repos & Community Tools

A thorough survey across GitHub, JP/CN/TW/EN wikis, and forums confirms an important baseline: **no public full-run Monte Carlo or MDP simulator of the complete Tower 8 loop (rooms + shops + events + reroll weights + note drops + post-run record editing) currently exists.** Existing projects fall into four complementary categories:

1. **Unpacked Official Data Archives (`Tier A`)**:
   - **`Hiro420/StellaSoraData`** (<https://github.com/Hiro420/StellaSoraData>) — CN/JP/EN unpacked client `bin/*.json` and localized text tables. All Tier A findings below are directly audited from the CN `bin/` archive (`Config`, `StarTower*`, `Event*`, `SubNote*`, `CharPotential`, `Potential`, `Item`, `EffectValue`).
   - **`freiheit-freisein/stellasora-data`** (<https://github.com/freiheit-freisein/stellasora-data>) — CC BY 4.0 structured community JSON schema (records, notes, builds) used by fan calculators.
2. **Open-Source Server Emulator (`Tier B — emulator reference, NOT official server RNG`)**:
   - **`Melledy/Nebula`** (<https://github.com/Melledy/Nebula>) — Java-based open-source server emulator for *Stella Sora*. Implements StarTower floors, currencies, secondary skills, monolith bonus potential talents, shop refresh plumbing, and partial NPC events driven by client data tables.
   - **Critical Provenance Caveat**: Client `bin/` tables intentionally omit server-side RNG weights (potential draw weights, rare-vs-normal card weights, shop `GoodsGroupId` slot tables, stage-specific event spawn weights, and Difficulty 8 `0->2`/`0->3` boost formulas). Nebula's handlers for those pieces are **community-written emulator approximations**, NOT extracted Yostar backend source code. We use Nebula strictly to cross-check protocol/table relationships, never as authoritative Tier A RNG truth.
3. **Static Damage Calculators & Formula Notes (`Tier B`, cross-checked against `Tier A`)**:
   - **`freiheit-freisein/stellasora-damage-notes`** (<https://github.com/freiheit-freisein/stellasora-damage-notes>) & **`sim.stella-tool.com`** (<https://sim.stella-tool.com>) — reverse-engineered damage formula buckets (DEF mitigation, elemental resistance brackets `0–250 / 251–750 / 751–2000`, PEN, VUL, Crit). Matches official CN `Config.json` constants (`DynamicDEFCap=500`, `LowResistance=0..250 -> 0..0.25`, `MiddleResistance=251..750 -> 0.35..0.60`, `HighResistance=751..2000 -> 0.90..0.99`, `BaseSuppress=0.1`, `DynamicSuppress=0.9`).
4. **Static Build Planners, Preset Catalogs & Community Guides (`Tier B`)**:
   - **JP**: `hohzuki-tries.com` (ほおずきラボ — full 28-event room/probability breakdown & Tower 8 routing), `game8.jp` (Enhance Machine floor reset & 650 pity), `wikiru.jp` (Stage-1 650 window & 3-pick pity), `raval-hurei.com` (6/5 kind-cap drop-off & note thresholds), `superdenkochan.github.io/StellaSora_osaboritools/simu_potential.html` (static potential build planner).
   - **CN / TW**: Bilibili《塔 8 纪录发育指南》(<https://www.bilibili.com/opus/1193078396562702340>), NGA 星塔探索研究帖 (8/7/7 cap, 3-slot padding, ~70% Miracle of Radiance empirical test, 强化机 +2 timing), 巴哈姆特 `夜喵貓貓咪喵` (Main Disc concerto note drop weights & "音符灌水" analysis), GameKee, `stella.ennead.cc` / `JforPlay/sstoy` (<https://github.com/JforPlay/sstoy>).
   - **EN**: Stella Sora Miraheze Wiki (<https://stellasora.miraheze.org/>), `r/StellaSora` (7/7/7 balancing, save-refresh-for-F20 meta), `JL-43/jls-stella-sora-builds` (<https://github.com/JL-43/jls-stella-sora-builds>, top Boss Blitz / Joint Drill meta ShareCode benchmarks across elements).

---

## 2. Tower 8 Blueprint, Economy & GrowthNode Buffs

### 2.1 Exact 20-Floor Structure (`Tier A`)

From `StarTower.json` (`109` Light/Terra `EET=[5,3]`, `209` Aqua/Ventus `EET=[1,4]`, `309` Ignis/Umbra `EET=[2,6]`, all `Difficulty=8, ValueDifficulty=9, FloorNum=[6,7,7]`), `StarTowerStage.json` (`1090101..3090307`), `StarTowerFloorExp.json`, and `StarTowerTeamExp.json`:

| Stage | Floors | Room Types (`RoomType`) | Base Coins (`InteriorCurrencyQuantity`) | Base Exp (`StarTowerFloorExp`) |
| :--- | :--- | :--- | :--- | :--- |
| **Stage 1 (6F)** | F1 Normal, F2 Event (`7`), F3 Normal, F4 Elite (`1`), **F5 Shop (`6`)**, F6 Boss (`2`) | 2 Normal, 1 Elite, 1 Boss, 1 Event, 1 Shop | `80 + 0 + 80 + 320 + 0 + 700 = 1180` | `50 + 0 + 50 + 100 + 0 + 200 = 400` |
| **Stage 2 (7F)** | F7 Normal, F8 Elite (`1`), F9 Event (`7`), F10 Normal, F11 Elite (`1`), **F12 Shop (`6`)**, F13 Boss (`2`) | 2 Normal, 2 Elite, 1 Boss, 1 Event, 1 Shop | `80 + 320 + 0 + 80 + 320 + 0 + 700 = 1500` | `50 + 200 + 0 + 50 + 200 + 0 + 200 = 700` |
| **Stage 3 (7F)** | F14 Normal, F15 Elite (`1`), F16 Event (`7`), F17 Normal, F18 Elite (`1`), **F19 Shop (`6`)**, F20 Final Boss (`3`) + Post-Clear Shop/Enhance | 2 Normal, 2 Elite, 1 Final Boss, 1 Event, 1 Shop (+ F20 Final Shop) | `80 + 320 + 0 + 80 + 320 + 0 + 700 = 1500` | `50 + 200 + 0 + 50 + 200 + 0 + 200 = 700` |
| **Total** | **20 Floors** (6 Normal, 5 Elite, 3 Boss, 3 Event, 3 Regular Shop + 1 Final Shop) | — | **`4180`** base floor coins | **`1800`** exp → **exactly `19` TeamExp draws** (`50 + 50 + 17×100`) |

### 2.2 Economy & Coin Drops (`Tier A` + `Tier D`)

- **Starting Coins (`Tier A`)**: `Config.StarTowerInitialCornNumber = 200` + `StarTowerGrowthNode.10702 第一桶金Ⅲ` (`+200`; replaces `10103`/`10403` in `EffectClient=11`) = **`400` coins**.
- **Scratch Card (`Tier A`)**: `StarTowerGrowthNode.10802 刮刮乐Ⅲ` — every combat room (`每通过1个战斗房间`, all 14 combat rooms: 6 Normal + 5 Elite + 3 Boss) has **`50%`** chance for **`+50` coins**, capped at **`5` procs/run** (`+250` max; `P(5/5 in 14 trials) ≈ 91.0%`, expected `+244c`).
- **Deterministic + Scratch-Card Baseline**: `400 + 4180 + ~244 = ~4824` coins before Event 105 (`+650` / `-200`), other event coins, and combat object drops (`StarTowerDropItem.Id=1`, `DropSplitRange=[3,5]`). Matches Bilibili/NGA community figure of **`~5000` coins** excluding special events (`Tier B`).
- **Extra Combat Coin Drops (`Tier D`)**: Any extra per-stage coin variance beyond `80/320/700` + `10802` lives server-side (plausible `[0, 120]` Stage 1, `[0, 260]` Stage 2/3) and should be fitted directly from F5/F12/F19/F20 OCR wallet snapshots.

---

## 3. Shop Pool, Pricing, Refresh & Enhancement Machine Mechanics

### 3.1 Shop Shelf Structure & Pricing (`Tier A` + `Tier C`)

- **Slot Count (`Tier A`)**: Base `2` slots + `StarTowerGrowthNode.20702 星塔严选Ⅲ` (`+6` slots) = **`8` slots/page**. `StarTowerShopGoods.json` contains exactly **8 rows** (`Id 1..8`) spanning `GoodsGroupId 1..6`:
  - `GoodsGroupId 1` (Ids 1–2), `3` (Ids 4–5), `4` (Id 6), `5` (Id 7): `ShowItem = 90003` (`潜能特饮`, Potential Drink).
  - `GoodsGroupId 2` (Id 3): `ShowItem = 90002 × 5` (5-Note Pack; legacy placeholder ID `90002` reused for melody packs).
  - `GoodsGroupId 6` (Id 8): `ShowItem = 90002 × 15` (15-Note Pack).
- **Standard Base Prices (`Tier A/C`, verified in client UI & MaaStellaSora `ITEM_STANDARD_PRICES`)**:
  - Potential Drink (`potential_drink`, random or Main-specified): **`200`c** (`160`c at 80%, `100`c at 50%).
  - 5-Note Pack (`melody_5`): **`90`c** (`72`c at 80%, `45`c at 50%).
  - 15-Note Pack (`melody_15`): **`400`c** (`320`c at 80%, `200`c at 50%).
- **Discount Mechanics (`Tier A` + `Tier C`)**:
  - `StarTowerGrowthNode.20802 会员折扣Ⅲ`: **Exactly 4 random slots** receive an **`80%` discount** (verified `205/205` live pages); up to **2** of those 4 discounted slots independently have a **`70%`** chance each to upgrade to a **`50%` discount** (`P(0×50%)=9%`, `P(1×50%)=42%`, `P(2×50%)=49%`, mean `1.40` half-price slots/page).
- **Shop Refresh Limit & Cost (`Tier A` + `Tier C`)**:
  - Limit (`Tier A`): `StarTowerGrowthNode.20902 货仓的钥匙` (`1`) + `30601 仓管的权能` (`+1`) = **`2` global shop refreshes per entire run**.
  - Cost (`Tier C`): **`100` coins** on **both** F19 regular shop and F20 final shop (verified **`53/53`** live refreshes by `@calibrator`). *Note: this supersedes the outdated `50`c assumption in `tower8_cn_mechanics.md` / `world_model.py` and the `200`c figure cited in some older Bilibili guides.*
- **Actual 8-Slot Drink vs Note Composition (`Tier C` + `Tier B`)**:
  - **CRITICAL BUG IN CURRENT `world_model.py`**: `world_model.py` defaults to `drink_general=0.17, drink_main_spec=0.09` (`26%` drinks = **`2.08` drinks/page**).
  - **Live 205-page empirical audit (`Tier C`)**: Each 8-slot page averages **`4.36` drinks + `3.64` note packs** (`54.5%` drinks, `45.5%` notes). The drink-count distribution is sharply peaked at 4–5 drinks (`2: 2%`, `3: 8%`, `4: 41%`, `5: 48%`), strongly consistent with structured `GoodsGroupId` slot allocation rather than i.i.d. low-probability draws!
  - **Main-Specified Drink Share (`Tier B` vs `Tier C`)**: TapTap/NGA guides estimate `~30%` of drinks are Main-trekker specified; 205 live pages measure **`20.6%`** of drinks (`~0.90` spec drinks/page). `@calibrator` should use the empirical `20.6%` and check for any F5/F12/F19/F20 drift.
  - **5-Note vs 15-Note Split (`Tier C`)**: **`76.9%`** 5-note (`90`c) vs **`23.1%`** 15-note (`400`c) among note slots (`~2.80` small packs + `~0.84` large packs per page).
- **F5/F12/F19 vs F20 Shop Groups (`Tier A` + `Tier D`)**: `StarTower.json` assigns identical `ShopNpc=3` (regular F5/F12/F19, `RoomType=6, GuaranteedMapId=1019201`), `StandShopNpc=9` (post-boss F20 final shop), and `UpgradeNpc=4` across all 3 Diff 8 towers. Whether `StandShopNpc=9` uses distinct server-side slot weights from `ShopNpc=3` is **`Tier D`** and should be checked per visit in `calibrator.py`.

### 3.2 Enhancement Machine (`强化机`) Mechanics (`Tier A` + `Tier B` + `Tier C` + `Tier D`)

- **Spawn Floors (`Tier A`)**: `10601 冲线的褒奖` (F20 post-clear) + `20301 吞金的陷阱` (every Diff 4+ shop room: F5, F12, F19) → **4 Enhance Machine stations per run**.
- **Exact Cost Ladder (`Tier A`)**:
  - Base table: `Config.StrengthenMachineGoldConsume = "120,180,240,320,400,600,800"`.
  - `30402 套餐协议Ⅱ`: reduces enhance cost by **`60`** (replaces `30102` `-30`) → **`[60, 120, 180, 260, 340, 540, 740]`**.
  - `10801 幸运币`: first use of Enhance Machine in the run is **`0` coins (free)**.
- **Per-Shop Cost Reset (`Tier B` + `Tier C`, correcting `tower8_cn_mechanics.md`)**:
  - Confirmed independently by JP `game8.jp` (*"強化マシンは階層が変わると必要コインがリセットされる"*), CN TapTap/Bilibili strategy guides (*"每层 60+120+180"*), `world_model.py`, and **`63/63`** live runs audited by `@calibrator`: **F5 starts at `0 → 60 → 120 → 180...`, and F12 / F19 / F20 each reset to `60 → 120 → 180 → 260 → 340 → 540 → 740`**. (Older text in `tower8_cn_mechanics.md` saying *"progresses across the run"* was inaccurate.)
- **`5×` `+2` Procs & `40301 公平的贪婪` (`Tier A` + `Tier D`)**:
  - `30802 潜能飞升Ⅲ` (`Tier A`): **`30%`** chance when enhancing to gain `+1` extra level (`+2` total), **max `5` procs/run**.
  - `40301 公平的贪婪` (`Tier A`, Diff 8+): When `潜能飞升` triggers, **all 3 offered potentials receive `+2` simultaneously, consuming only `1` charge** (not 3 charges as in Diff 7, and not 0 charges as one mistranslated JP summary claimed).
  - **Statistical Anomaly Requiring Calibration (`Tier D`)**: Under pure i.i.d. `Bernoulli(0.30)` across ~13 enhances, expected capped `+2` procs would be only **`3.69`** (`P(5/5) = 34.6%`). Yet both Bilibili Diff 8 guides (*"内部存在概率权重差，通常需要爬到18层甚至最非到20层才能吃满5次"*) and 67+ live runs report **hitting `5/5` `+2`s almost every completed run**. This strongly indicates **server-side pity / escalating weight or deck-shuffle**. `@calibrator` must fit the empirical hazard `P(+2 | enhance_serial, plus2_so_far)` rather than assuming naive i.i.d. `0.30` or blind uniform shuffle.
- **Selection Pool (`Tier A/C`)**: 3-choice pick 1 sampled without replacement from all owned unmaxed regular potentials (`1 <= lv < 6`) across all 3 trekkers (pink cores excluded).

---

## 4. Potential Pool Structure, Draw RNG, 8/7/7 Cap & Rerolls

### 4.1 Exact Per-Trekker Pool & Rarity Split (`Tier A`)

Auditing all **47 trekkers** in `CharPotential.json` + `Item.json` + `Potential.json` reveals a 100% uniform structural invariant:
- **Pink Core Potentials (`*SpecificPotentialIds`, `MaxLevel=1`, `BuildScore=180`)**: **`4`** per role (2 per `Build` branch); max **`2`** obtainable per trekker (`6` per team).
- **Regular Potentials (`MaxLevel=6` with `30301 无际心海Ⅱ`, `BuildScore=60/lv`)**: **Exactly `12`** per role for every trekker (`47/47`):
  - **`3` Rare (`Item.Rarity=1`, 蓝彩)**: inside `MasterNormalPotentialIds` / `AssistNormalPotentialIds` (1 per Build 1/2/3).
  - **`9` Normal (`Item.Rarity=2`, 金色)**: `6` role-specific (`*NormalPotentialIds`) + `3` shared (`CommonPotentialIds`, all `Rarity=2`).
- **Modeling Impact**: Events explicitly filter by `EventResult.Effect=3, Parameter=[pool_id, slot_id]` where `101` = Any regular (`12` cards), `103` = Normal-only (`9` cards), and `104` = **Rare-only (`3` cards!)**. Current `world_model.py` ignores `Rarity` completely and treats all 12 cards as `"common"`, mispricing Rare-targeted events (`10203`, `104`, `10601`, `110`, `11303`, `116`, `119`, `122`, `12502`, `128`).

### 4.2 New-Card `0->3` / `0->2` / `0->1` Mechanics & Regular Upgrade `+2` Correction (`Tier A` + `Tier B` + `Tier C` + `Tier D`)

- **Official Nodes (`Tier A`)**:
  - `30801 心花怒放Ⅲ`: *"难度7及以上的星塔探索中，获取新潜能时，有20%的概率额外提升1级，单局星塔探索触发次数不限"* — applies **strictly to NEW potentials (`old_lv == 0`)**, NOT upgrades!
  - `30901 辉光的奇迹`: *"难度7及以上的星塔探索中，前10次触发「心花怒放」效果时，一定概率额外提升1级"* (producing `0->3`).
  - `40401 后付的代价` (Diff 8+): *"「辉光的奇迹」强化为在实际选取时再消耗触发次数"* — **deducts 1 of the 10 charges ONLY when a `0->3` card is actually picked**, eliminating the Diff-7 "吞次数 on unpicked cards" bug!
- **CRITICAL BUG IN CURRENT `world_model.py` (`upgrade_plus2_prob = 0.22`)**:
  - Because `30801` only affects new cards, regular non-enhance upgrades (`old_lv >= 1`) almost never roll `+2`. `@calibrator`'s 160-run audit confirms **`11 / 781 = 1.4%`** (NOT `22%`!). Leaving `upgrade_plus2_prob = 0.22` artificially inflates simulated core levels across ~15+ upgrade picks per run.
- **Tier A Text vs Live Diff 8 `0->2`/`0->3` Gap (`Tier C` + `Tier D`)**:
  - In live Diff 8 traces (`67+` runs): before 10 `0->3` picks, **`70.0%`** of new-card offers roll `0->3` (aligning with NGA's empirical `~70%` Miracle of Radiance estimate); **after 10 `0->3` picks, `0/78 (0.0%)` roll `0->3` and `88.5%` (`69/78`) roll `0->2`**.
  - Notice `88.5%` post-cap `0->2` is dramatically higher than the raw `20%` text of Diff-7 node `30801`, proving a **server-side Difficulty 8 base level-bonus** absent from client `bin/`. Keep `0.70` / `0.885` as Tier C anchors and let `@calibrator` refine from all 160 runs stratified by `plus3_picked` and draw source (`default` vs `drink` vs `event`).

### 4.3 `8/7/7` Kind Cap, 3-Slot Padding, Trekker Weights & `40c` Rerolls (`Tier A` + `Tier B` + `Tier C` + `Tier D`)

- **Kind Cap (`Tier A`)**: `Config.BuildGeneratorMasterPotentialTypeCount = 8`, `BuildGeneratorAssistPotentialTypeCount = 7` (subtracting 2 pink cores → **`6 / 5 / 5` regular potentials**).
- **Redirection When At Cap (`Tier B` + `Tier C`)**: Confirmed across NGA, Bahamut, JP `raval-hurei.com`, Reddit `r/StellaSora`, and 67+ live runs:
  - None capped (`n=587`): Main `34.4%` / Assist1 `31.2%` / Assist2 `34.4%` (near-uniform `1/3` each).
  - Main at 6 reg only (`n=17`): Main **`0.0%`** / Assist1 `52.9%` / Assist2 `47.1%`.
  - Assist2 at 5 reg only (`n=11`): Main `54.5%` / Assist1 `45.5%` / Assist2 **`0.0%`**.
  - Both Main & Assist2 capped (`n=10`): Main `0.0%` / Assist1 **`90.0%`** / Assist2 `10.0%`.
- **Pre-Cap Soft Catch-Up Bias (`Tier B` / `Tier D`)**: TapTap, Reddit, and JP guides report a soft balancing weight favoring whichever trekker lags substantially in total potential count/levels before hitting 8/7/7. Plausible lag multiplier `[1.0, 2.5]` (`Tier D`) — `@calibrator` should test whether uncapped slot probabilities correlate with owned counts/levels.
- **3-Slot Padding (`补偿牌机制`, `Tier B` + `Tier C`)**: When an at-cap trekker IS rolled (e.g., via Main-specified drink, Event 102, or all teammates capped) and has `k < 3` owned unmaxed regular potentials, the 3-choice popup pads the remaining `3 - k` slots with unowned regular cards; if `k >= 3`, `0` unowned cards appear.
- **Rare vs Normal Card Draw Weight (`Tier D`)**: Absent from client tables; per-card Rare:Normal weight ratio plausible range **`[0.35, 1.00]`** (at `1.00`, uniform across 3 Rare + 9 Normal = `25%` Rare). Calibrate directly from live unowned offer logs.
- **Potential Reroll (`Tier A` + `Tier C`)**: `30702 星空之命Ⅲ` reduces reroll cost by `60` (`100 - 60 = 40` coins). Empirical trekker switch rate on general reroll = **`56.2%`** (`Tier C`; Note: uniform random resampling across 3 trekkers gives `66.7%`, so `56.2%` shows slight stickiness or cap-redirection skew).

---

## 5. Event System: Spawn Floors, All 28 Events (`101–128`) & Event 105 Pity

### 5.1 Event Room Schedule & `20503 命运的选择Ⅱ` Bug Fix (`Tier A` + `Tier B`)

- **Guaranteed Event Floors (`Tier A`)**: `StarTowerStage.json` (`RoomType=7`) places guaranteed `抉择之间` rooms on **F2, F9, F16** (`3` per run).
- **CRITICAL BUG IN CURRENT `world_model.py` — Post-Combat `30%` Events (`Tier A` + `Tier B`)**:
  - `StarTowerGrowthNode.20503 命运的选择Ⅱ`: *"难度4及以上的星塔，**战斗之间**完成后有30%的概率出现随机事件，单局星塔探索最大触发5次"*.
  - Independently verified by JP `hohzuki-tries.com` (*"戦闘ノ間（1・3・7・10・14・17層）：クリア時に30%の確率で発生"*): **`30%` ONLY rolls on the `6` Normal Combat rooms (`F1, F3, F7, F10, F14, F17`)**, NOT on Elite (`强敌之间`) or Boss (`首领之间/魔王之间`) rooms!
  - Current `world_model.py` rolls `30%` on all 13 combat rooms F1–F18 (~`3.8` post-combat events, ~`6.8` total events/run), overestimating event frequency by **~42%**! True expected count is `Binomial(6, 0.30)` = **`1.80`** post-combat events → **`4.80` total events/run**.

### 5.2 Event 105 (650 Gamble): 3-Tier Cross-Run Pity & Stage-1 Front-Loading (`Tier A` + `Tier B` + `Tier C`)

- **Official Dynamic Text (`Tier A`)**: `EventOptions.10502`: `"{0}%概率获得650，{1}%概率失去200"`.
- **Official Pity Rule (`Tier A` + `Tier B`)**: CN Update Notice (`https://stellasora.yostar.cn/news/4916`, 2026-10-20) + JP `game8.jp` / `wikiru.jp` / `hohzuki-tries.com`: base **`30%`** win (`+650c`) / `70%` lose (`-200c`); each failed selection of `10502` increases the next pick's win probability; **guaranteed `100%` by the 3rd selection**; resets to `30%` immediately upon winning. Runs that never encounter Event 105 do not advance pity.
- **Exact 3-Tier Escalation (`Tier C`, 134 resolved live gambles from `@calibrator`)**:
  - Advertised tiers: **`30% → 65% → 100%`** (`30%`: `18/65 = 27.7%`; `65%`: `26/48 = 54.2%`; `100%`: `21/21 = 100%`; pooled `65/134 = 48.5%`).
  - Exact Markov chain stationary math for `[0.30, 0.65, 1.00]`: expected selections per win = `1 + 0.70 + 0.70×0.35 = 1.945` → **stationary win rate = `51.41%`**, stationary tier occupancy = `51.4% / 36.0% / 12.6%` (closely matching observed `48.5% / 35.8% / 15.7%`).
- **Stage-1 Front-Loading (`Tier B` + `Tier C`)**: Bilibili/NGA/wikiru guides and 160 live runs confirm Event 105 appears **exclusively in Stage 1** (`64.5%` on F2, `78.9%` cumulative pre-F5 including F1/F3 post-combat events, **`0.0%` post-F5**).

### 5.3 Complete Tier A Audit of All 28 Events (`101–128`) & Fixes for `world_model.py`

Auditing `StarTowerEvent.json` (28 rows), `EventOptions.json` (86 rows), and `EventResult.json` (113 rows) reveals **3 missing events (`126–128`)** and **9 option/outcome discrepancies** vs current `world_model.py`:

| Event ID | Type (`StarTowerEvent`) | Exact CN `EventOptions` & `EventResult` (`Tier A`) | Current `world_model.py` Discrepancy |
| :--- | :--- | :--- | :--- |
| **101** | 交易-潜能 | `10101`: `-100c` → Normal pot (`103`); `10102`: `-120c` → Any pot (`101`); `10103`: `+30c` | **BUG**: Invented a free 50% gamble option (conflated with 121). |
| **102** | 交易-潜能 | `10201`: `-120c` → Assist pot (`101`, slot 2/3); `10202`: `-160c` → Main pot (`101`, slot 1); `10203`: `-200c` → Rare pot (`104`); `10204`: `+30c` | Missing `10203` (`-200c` Rare) and `+30c` fallback. |
| **103** | 获取辉光币 | `10301`: `-5` rand notes → `+150c`; `10302`: `+30c` | Matches. |
| **104** | 获取潜能 | `10401`: `-10` rand notes → Rare pot (`104`); `10402`: `-200c` → Rare pot (`104`); `10403`: `+30c` | Missing Rare (`104`) pool filter & `+30c` fallback. |
| **105** | 赌辉光币 | `10501`: `50% +200c / 50% -100c`; `10502`: `{0}% +650c / {1}% -200c` (3-tier pity `30/65/100`); `10503`: `+30c` | Upgrade from flat `0.50` to exact `[0.30, 0.65, 1.00]` pity chain + Stage-1-only gating. |
| **106** | 赌潜能 | `10601`: `-20%` HP → `50%` Rare (`104`); `10602`: `-40%` HP → `100%` Normal (`103`); `10603`: `+30c` | **BUG**: Lumped into 100% pot; omitted `10601` 50% Rare option. |
| **107** | 获取音符 | `10701..10707`: `+5` specific **non-elemental** note (`90011..90017` ONLY); `10708`: `+5` random notes | **BUG**: Allowed elemental notes in targeted options. |
| **108** | 交易音符 | `10801..10807`: `-140c` → `+10` specific **non-elemental** note (`90011..90017` ONLY); `10808`: `-90c` → `+10` rand notes; `10809`: `+30c` | **BUG**: Allowed elemental notes in targeted options. |
| **109** | 购买随机 | `10901`: **`50% +100c` / `50%` Normal pot (`103`)**; `10902`: `-120c` → Any pot (`101`) | **BUG**: Dropped `+100c` payout on `10901` (understates free coin income!). |
| **110** | 购买随机 | `11001`: **`50% +120c` / `50%` Rare pot (`104`)**; `11002`: `-160c` → Rare pot (`104`) | **BUG**: Dropped `+120c` payout on `11001` & Rare pool filter. |
| **111/112/113** | 恢复or潜能 | `111`: heal 20% vs `-20%` HP Normal (`103`); `112`: heal 20% vs `-30%` HP Any (`101`); `113`: heal 20% vs `-30%` HP Any (`101`) vs `-50%` HP Rare (`104`) | Missing Rare/Normal pool differentiation. |
| **114/115/116** | 问答 (12题) | Correct answer (`*03`): `114` → **`+10` random notes**; `115` → Any pot (`101`); `116` → **Rare pot (`104`)** | **BUG**: Modeled `114` as 8 targeted notes instead of 10 random notes; `116` missing Rare filter. |
| **117** | 随机货币 | `11701`: 4 results (`+100c`, `-100c`, `+30%` HP, `-30%` HP) — **NO potential!**; `11702`: `+30c` | **BUG**: Gave 33% potential when `117` has **0%** potential! |
| **118** | 随机货币&潜能 | `11801`: 5 results (`+100c`, `-100c`, `+30%` HP, `-30%` HP, Any pot `101`); `11802`: `+30c` | **BUG**: Modeled 33% pot instead of ~20% pot + coin swing. |
| **119** | 随机货币&潜能 | `11901`: 3 results (`+120c`, `-120c`, Rare pot `104`); `11902`: `+30c` | Missing `±120c` coin swing & Rare filter. |
| **120** | 随机音符 | `12001`: `-50c` → `+5` rand notes; `12002`: `50% +30% HP / 50% +5 rand notes` | Matches. |
| **121** | 随机潜能 | `12101`: `-100c` → Any pot (`101`); `12102`: `50% +30% HP / 50% Any pot (101)` | Matches (once split from `101`). |
| **122** | 随机潜能 | `12201`: `-180c` → Rare pot (`104`); `12202`: `50% +30% HP / 50% Rare pot (104)` | Missing Rare (`104`) pool filter. |
| **123** | 随机潜能 | `12301`: `-50c` → `+20%` HP; `12302`: `-30%` HP → Any pot (`101`) | Matches. |
| **124/125** | 随机潜能 | `12401`: `33%` Any (`101`) / `33%` +20% HP / `33%` -30% HP; `12501`: `33%` Normal (`103`) vs `12502`: `33%` Rare (`104`) vs `12503`: `+30c` | Missing Rare/Normal distinction on `12502`. |
| **126 / 127 / 128** | **免费援护潜能** | `12601`: free Assist Normal (`103`, slot 2/3) vs heal; `12701`: free Assist Any (`101`, slot 2/3) vs `+5` rand notes; `12801`: free Assist Rare (`104`, slot 2/3) vs `+30c` | **BUG**: Completely missing from `world_model.py`! |

*Note on event spawn weights (`Tier D`)*: `hohzuki-tries.com` confirms per-floor spawn weights across the 28 events are unpublished server-side parameters. `@calibrator` should fit stage-conditioned event weights directly from all classified live event logs.

---

## 6. Combat Note Drops, Primary-Note Bias & 3/4/5/6-Note Team Scaling

### 6.1 Exact CN Table Mechanics (`Tier A`)

- **Drop Pools (`SubNoteSkillDropGroup.json` + `StarTower.json`)**:
  - Group 2 (`109` Light/Terra): 7 base (`90011..90017`) + `90022` Light + `90021` Terra = 9 notes.
  - Group 3 (`209` Aqua/Ventus): 7 base + `90018` Water + `90020` Wind = 9 notes.
  - Group 4 (`309` Ignis/Umbra): 7 base + `90019` Fire + `90023` Dark = 9 notes.
- **`40101 圣洁的共鸣` (`Tier A`)**: In Diff 8+, when Main Trekker element matches tower `EET`, ONLY the matching elemental note drops → shrinks active drop pool from `9` to **`8` notes** (`1` elemental + `7` non-elemental).
- **Primary-Note Bias Constants (`Config.json`, `Tier A`)**:
  - `SubNotePrimaryDropProbe = 8000` → **`80.0%`** primary-note drop probability!
  - `SubNotePrimaryWeightArea = "100,150"`, `SubNoteSecondaryWeightArea = "100,200"`, `SubNoteSkillGroupNumber = "3"` (3 Main Discs defining primary concerto notes).
- **GrowthNode Note Bonuses (`Tier A`)**:
  - `10102 源初的歌谣`: **`+3`** starting notes.
  - `20401 同谐的心弦Ⅳ`: **`+60%`** combat note drop probability in Normal battle rooms (`战斗之间`).
  - `30501 惊喜音符Ⅲ`: **`20%`** chance on note acquisition for **`+6`** bonus notes, max **`4`** procs/run.
  - `30701 幸运音符Ⅲ`: **`50%`** chance after Boss / Final Boss (`F6, F13, F20`) for **`+9`** bonus notes.

### 6.2 Team-Width Dilution & Event Random-Note Nuance (`Tier B` + `Tier D`)

- **3/4/5/6-Note Team Behavior under `80%` Primary Bias**:
  - With `8` active notes (`40101`), `80%` of combat note drops concentrate on the team's `K` concerto-required notes (weighted by concerto overlap frequency, e.g., `3:3:2:1:1` per Bahamut/NGA `夜喵貓貓咪喵` testing), while `20%` spread across the `8 - K` non-core junk notes:
    - **3-note team**: `~26.7%` per core note, `~4.0%` per junk note (`5` junk types).
    - **4-note team** (e.g., Water/Light): `~20.0%` per core note, `~5.0%` per junk note (`4` junk types).
    - **5-note team** (e.g., Dark/Fire/Terra): `~16.0%` per core note, `~6.7%` per junk note (`3` junk types).
    - **6-note team** (e.g., Wind): `~13.3%` per core note, `~10.0%` per junk note (`2` junk types).
  - Consequently, 5–6-note teams experience tighter per-note margins (justifying lower F12 note floors `82/85/80/75` and stronger reliance on the `15`-note `万籁之音` edit cap).
- **Event Random Notes Do NOT Inherit Primary Bias (`Tier B`)**: NGA/Bahamut research (`夜喵貓貓咪喵`) specifically notes that random notes granted by NPC events (`EventResult.Effect=17`) ignore Main Disc primary weights and roll uniformly across the active pool. `world_model.py` currently uses `_pick_note_id()` (with 80% bias) for both combat AND events — we recommend adding a separate boolean parameter `event_random_notes_inherit_primary_bias` (default `false`, verifiable by `@calibrator`).
- **Base Drop Quantities per Combat Room (`Tier D`)**: Client tables do not expose exact note counts per Normal/Elite/Boss room (only `StarTowerDropItem.Id=5` visual split `[1,2]`). Calibrate `stage_base_note_drops` directly from F5/F12/F19/F20 bag note deltas minus shop purchases and event gains.

---

## 7. Actionable Checklist for `@calibrator` and `@sim-engine`

### For `@sim-engine` (`sim/world_model.py` & `sim/data_loader.py`)
1. **[WM-01 — CRITICAL]** Restrict `20503` 30% post-combat events strictly to `kind == "normal"` (`F1, F3, F7, F10, F14, F17`).
2. **[WM-02 — CRITICAL]** Replace `26%` drink shelf weights with calibrated `~54.5%` drink share (or discrete drinks-per-page PMF `2:2%, 3:8%, 4:41%, 5:48%` + `20.6%` spec drink share + `76.9%/23.1%` 5-note/15-note split).
3. **[WM-03 — CRITICAL]** Lower `upgrade_plus2_prob` from `0.22` to `~0.014` (`30801` applies only to new cards).
4. **[WM-04 — HIGH]** Set `shop.refresh_cost = 100` for **both** regular (F19) and final (F20) shops.
5. **[WM-05 — HIGH]** Implement all **28** events (`101–128`, adding `126/127/128`) with exact Tier A `EventResult` outcomes (fix `101`, `106`, `107/108` non-elemental restriction, `109/110` `+100c`/`+120c` payouts, `114` 10 random notes, `117` 0% pot, `118` 20% pot, `119` `±120c`).
6. **[WM-06 — HIGH]** Support the exact 3-state Event 105 pity chain `[0.30, 0.65, 1.00]` (with Stage-1 front-loading, 0% post-F5) for sequential multi-run farming throughput & streak-variance fidelity.
7. **[WM-07 — MEDIUM]** Tag each trekker's 12 regular potentials in `SimTrekkerSpec` with official `Rarity` (`3` Rare + `9` Normal from `CharPotential`/`Item`), so Rare (`104`) and Normal (`103`) events sample the true sub-pool.
8. **[WM-08 — MEDIUM]** Decouple event random-note sampling from combat `80%` primary-note bias via configurable `event_random_notes_inherit_primary_bias`.

### For `@calibrator` (`sim/calibrator.py` & `sim/calibration_report.md`)
1. Ingest `sim/community_priors.json`, lock all **`Tier A`** parameters as hard invariants, apply Bayesian shrinkage toward **`Tier B/C`** priors where sample size is small, and fit all **`Tier D`** parameters empirically from local + community logs.
2. Emit an explicit **Tier A / Community / Local-Log Discrepancy Table** in `calibration_report.md` specifically auditing:
   - Enhance Machine `+2` hazard curve across enhance index `0..15` (`Bernoulli(0.30)` vs deck-shuffle vs pity).
   - New-card `(0->1, 0->2, 0->3)` probabilities pre-cap vs post-cap (reconciling `30801`'s `20%` text vs `~88.5%` Diff 8 post-cap `0->2`).
   - Rare (`Rarity=1`) vs Normal (`Rarity=2`) unowned card offer rate ratio.
   - Per-visit (`F5/F12/F19/F20`) shop drink/note counts and spec-drink share (`20.6%` live vs `~30%` community claim).
   - Stage-conditioned event frequencies across all 28 events (`101–128`).
   - Combat base note drops (`normal`/`elite`/`boss`) and whether event random notes show `80%` primary bias or uniform draws.
