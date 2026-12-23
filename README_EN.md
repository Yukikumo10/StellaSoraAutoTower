# StellaSoraAutoTower (AutoTowerEX)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![GitHub](https://img.shields.io/badge/GitHub-Yukikumo10%2FStellaSoraAutoTower-181717?logo=github)](https://github.com/Yukikumo10/StellaSoraAutoTower)

[中文](README.md) | **English**

An automated, preset-driven Tower 8 endgame record farming extension for **MaaStellaSora** (**CN / TW / EN / JP / KR** auto-detected). Installed non-destructively alongside stock MaaStellaSora files, so upstream client updates never conflict—simply re-run the one-click installer after updating MaaStellaSora.

---

## Features

- **Any Element, Any 3-Trekker Team via In-Game Preset ShareCode**: Supports both the latest share codes (with Main Discs & `♥` heart marks) and legacy share codes. Automatically switches between Water/Wind, Fire/Dark, and Light/Earth towers based on the Main Trekker's element.
- **Intuitive Preset Marking Rules (`Lv.6` / `♥` / `Lv.1–5`)**:
  - **`Lv.6`**: Mandatory max-level core potentials. If you mark *some* (not all) `Lv.6` potentials with `♥`, marked cores are prioritized for opening, upgrading, and reserving the global `10×` `0→3` bonus cap; if all or none are marked, all `Lv.6` cores share equal priority.
  - **`Lv.1` + `♥`**: Mandatory **1-level mechanic unlock** (grabbed immediately on `0→1`, never upgraded or enhanced, does not consume substitute budget, and automatically waits for all `Lv.6` cores to open if a trekker's `Lv.6 + Lv.1♥` exceeds the 8/7/7 regular slot cap).
  - **Other `Lv.1` (unmarked) & `Lv.2–5`**: Optional substitutes / record-edit donors (ordered `5 > 4 > 3 > 2 > 1`, `no_enhance: true`, whole-team substitute level total capped at `<= 6` and concentrated onto one card to align with the 5-point record edit cap).
- **Zero-Click Disc & Concerto Recognition**: Decodes all 3 Main Discs and 6 Concertos straight from new preset codes, or reads them directly from the pre-start Disc Setup screen (with automatic 5F bag scan fallback when starting mid-run).
- **Two-Stage High-Efficiency Early-Abort Funnel**: Automatically aborts and decomposes runs (including auto-unlocking `>= 5800` high-score locks and exiting directly from the potential selection modal without consuming target run count) on missed opening 650-coin gamble, no 650 event by 5F shop, or failed 12F checkpoint (dynamically scaled for 3/4/5 core note types). Runs passing 12F always complete through 20F.
- **Draws and enhancements.** General draws and regular drinks allow up to five rerolls. Directed Main drinks allow three. From floor 12, balanced teams prioritize level gains and heart marks, then finish cards and favor assists within the same tier. Main-heavy builds retain their previous priority order.
- **Record adjustment planning.** The final shop distinguishes missing cards from levels that can be transferred to acquired cards. It compares the best total Concerto levels before and after each affordable purchase combination, using the same inventory and a shared 15-Note transfer limit. Settlement logs suggest Potential and Note transfers. The script never spends adjustment items.
- **All 5 Servers Auto-Adapted + Mid-Run Checkpoint Resume**: Automatically detects the active MaaStellaSora region (`CN / TW / EN / JP / KR`), decodes the same ShareCode into localized trekker/potential/disc names, loads the matching localized event rule pack and UI OCR table, and saves atomic checkpoints so mid-run restarts resume cleanly without losing counters or triggering false early aborts.
- **One-Click Online 5-Language Catalog Updater**: Pulls the latest CN/TW/EN/JP/KR trekker potentials and disc/concerto tables directly from `Hiro420/StellaSoraData` whenever new banners release ahead of MaaStellaSora updates.
- **Portable Text Logs & Optional Anonymous Telemetry**: Appends full run summaries (`team`, `discs`, `potentials`, `notes`, `concertos`) to `logs/auto_tower_ex/爬塔纪录日志.txt`. Includes an **opt-in (default OFF)** anonymous run-trace upload switch to help improve strategies and OCR resilience.

---

## Quick Start

1. Download and extract the latest archive from [Releases](https://github.com/Yukikumo10/StellaSoraAutoTower/releases) (or clone `https://github.com/Yukikumo10/StellaSoraAutoTower.git`).
2. Double-click **`一键导入到MaaStellaSora.bat`**, drag your MaaStellaSora root folder (the folder containing `interface.json` and `python/`) into the window, and press Enter.
3. Restart MaaStellaSora, enable **`自动毕业爬塔`** under the Ascension / Star Tower task group, paste your in-game Potential Preset ShareCode into **`潜能预设码`**, and start from the Home screen.
   - *(Optional)* Add any harmful/anti-synergy potential names to **`禁抓潜能（可选）`** (comma or space separated).
4. **Updating for New Banners**: Double-click **`一键更新秘纹与角色底表.bat`** and drop your MaaStellaSora root folder to sync newly released trekkers and discs (CN/TW/EN/JP/KR) from `Hiro420/StellaSoraData` (supports Windows system proxy and automatic jsDelivr fallback).
5. **Uninstalling**: Double-click **`一键卸载.bat`** and drop the same folder to cleanly remove all files and registration patches.

---

## Privacy & Opt-In Anonymous Telemetry

- **Default OFF**: The **`上传匿名日志`** switch is turned **off** by default. Nothing is transmitted unless you explicitly enable it.
- **What is sent (when enabled)**: Only gameplay decision data for each run—script version, preset share code, team/disc names, event choices, potential offers/picks/refreshes, shop actions, 12F checkpoint metrics, and final settlement summary.
- **What is NEVER collected**: No game UID, no screenshots, no local file paths, no usernames, and no machine identifiers.
- Self-hosting maintainers can deploy `telemetry-worker/worker.js` to Cloudflare Workers (see `telemetry-worker/README.md`) so GitHub tokens remain strictly server-side.

---

## Documentation

- Detailed mechanics & decision tree (Chinese): [`决策树与运营机制详解.md`](决策树与运营机制详解.md)
- Telemetry relay setup (Chinese): [`telemetry-worker/README.md`](telemetry-worker/README.md)

## Feedback & License

- Bug reports & strategy suggestions: [GitHub Issues](https://github.com/Yukikumo10/StellaSoraAutoTower/issues)
- Released under the [MIT License](LICENSE), aligned with [MaaStellaSora](https://github.com/MaaStellaSora/MaaStellaSora).
