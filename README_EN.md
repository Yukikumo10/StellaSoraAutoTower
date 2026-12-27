# SuperVita

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![GitHub](https://img.shields.io/badge/GitHub-Yukikumo10%2FStellaSoraAutoTower-181717?logo=github)](https://github.com/Yukikumo10/StellaSoraAutoTower)

[中文](README.md) | **English**

Standalone Windows desktop application for automated *Stella Sora* Ascension / Star Tower (Difficulty 8) ceiling record farming. Built on [MaaFramework](https://github.com/MaaXYZ/MaaFramework) and open-source crawl modules from [MaaStellaSora](https://github.com/MaaStellaSora/MaaStellaSora), supporting **CN / TW / EN / JP / KR** servers. Ships as a self-contained portable archive with bundled Python and OCR models—extract and double-click `SuperVita.exe` with zero environment setup.

---

## Quick Start (Zero Prerequisites)

1. Download the latest portable archive **`SuperVita-win-x64-v2.3.4.zip`** (or latest `SuperVita-win-x64-*.zip`) from [Releases](https://github.com/Yukikumo10/StellaSoraAutoTower/releases).
2. Extract the **entire archive** into a normal folder (do not copy `SuperVita.exe` out by itself).
3. Double-click **`SuperVita.exe`**.
4. Configure your run on the **Launch** (`出征台`) page:
   - Paste your in-game **Potential Preset ShareCode** (and optionally pin multiple presets to the top strip);
   - Pick your server region, party slot, controller mode (`Win32 Background` by default for PC, with on-demand one-click UAC elevation when launched without admin privileges; also supports `Win32 Foreground`, `ADB`, and `PlayCover` without requiring admin), and target run count;
   - *(Optional)* Enter any anti-synergy potential names under Forbidden Potentials.
5. Keep the game at a 16:9 aspect ratio (1280×720 or higher recommended), stay on the Home screen, and click Start. Mid-tower restarts can resume from local checkpoints.
   - **16:10 / non-16:9 displays**: In-game settings only expose your monitor's native aspect ratio. Right-click the game executable shortcut → Properties → append `-screen-fullscreen 0 -screen-width 1280 -screen-height 720` (or `1920` / `1080`) after a space in Target and launch via that shortcut, or use a 16:9 Android emulator.

> **Antivirus note**: `SuperVita.exe` is a lightweight native launcher paired with an embedded Python runtime and Qt6/ONNX DLLs. If security software flags the folder, whitelist the extracted directory. Startup errors are logged to `logs/startup_crash.log`.

---

## Highlights

### Three-Page Desktop Workbench
- **Launch (`出征台`)**: Live ShareCode decoding (team roles, Main Discs, and concerto note requirements), 3-tier manual concerto priority override (`Default` / `★ Boost` / `↓ Lv.1-Only`, persisted per preset), opt-in settlement record triage toggles (Top `1–15` sliding arena auto-decompose, optional per-preset cross-session watermark inheritance with one-click reset, historical `#1` auto-favorite, ordinary kept auto-unlock—all OFF by default with strict anti-false-delete safety checks), built-in preset marking rules guide, saved preset strip, 16:9 window check, run count and abort toggles, one-click start/resume.
- **Live Monitor (`实时监控`)**: Real-time floor progress, coins, owned potentials, note counts, and structured run logs.
- **Records & Updates (`纪录与更新`)**:
  - Searchable run log viewer with **post-edit power ranking**, 3-trekker grab split fingerprints (e.g. `86抓(34/26/26)`), settlement disposition tags, Rainbow-only filter, and non-destructive UI clear (underlying `logs/auto_tower_ex/爬塔纪录日志.txt` stays intact);
  - **One-Click 5-Language Catalog Sync**: Pulls newly released trekkers, potentials, and discs directly from `Hiro420/StellaSoraData`;
  - **Delta Auto-Updater**: `< 1 MB` incremental updates with full SHA-256 verification and automatic rollback while preserving `user_data/` and `logs/`;
  - Light/dark themes and optional translucent background wallpaper.

### Preset ShareCode Marking Rules (`Lv.6` / `♥` / `Lv.1–5`)
- **`Lv.6`**: Mandatory max-level core potentials. All `Lv.6` cores compete equally on real level gain; `♥` acts as a same-tier tie-breaker and post-run edit priority.
- **`Lv.1` + `♥`**: Mandatory 1-level mechanic unlock (`0→1` taken promptly without crowding core enhancement; extra levels are only taken when serving as zero-loss record-edit donors).
- **Other `Lv.1` (unmarked) & `Lv.2–5`**: Optional secondary potentials and record-edit donors, weighed dynamically against remaining core/concerto gaps and the 5-point edit transfer cap.
- **Automatic Disc/Concerto Discovery & 3-Tier Priority Override**: Decodes Main Discs and all 6 Concertos directly from 59B ShareCodes with clickable 3-tier priority chips (`Default` / `★ Boost` / `↓ Lv.1-Only`—cutting only exclusive notes of suppressed concertos while keeping shared-note buying pull and yielding 20F 15-note edits to boosted/core concertos). Legacy 27B codes read Disc Setup automatically (with 5F bag fallback) and accept text overrides by concerto or disc name.

### Ceiling-Oriented Decision Core
- **Unified Post-Edit Utility Model**: Jointly optimizes potential picks & rerolls, `+3` option value, 5-point donor planning, dynamic coin shadow pricing across all 4 shops (including exact 20F final-page knapsack solving), and upper-tail event choices.
- **Two-Stage Early-Abort Funnel**: Automatically resets runs that miss the opening 650-coin gamble (or fail to meet it by 5F) or fall below ceiling viability at 12F—exiting straight from potential selection, auto-unlocking `>= 5800` score locks, and preserving target run count. Runs clearing 12F finish through 20F and log suggested Potential/Note edits without ever spending your edit items.

---

## Privacy & Opt-In Anonymous Telemetry

- **Off by default**: Anonymous telemetry is disabled unless you explicitly enable it.
- **When enabled**: Only gameplay decision metadata is sent (version, ShareCode, team/disc names, event/card/shop choices, 12F metrics, and run summary; ~4–8 KB JSON per run).
- **Never collected**: No game UID, screenshots, local file paths, usernames, or hardware identifiers.
- Self-hosted relay source: [`telemetry-worker/README.md`](telemetry-worker/README.md).

---

## Running & Building from Source

```powershell
git clone https://github.com/Yukikumo10/StellaSoraAutoTower.git
cd StellaSoraAutoTower
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

Build the standalone portable ZIP, `< 1 MB` delta pack, and run local upgrade/rollback verification:

```powershell
.\.venv\Scripts\python.exe tools\build_standalone.py --delta-only --bundle-python --zip-portable --verify
```

---

## Acknowledgements & License

- Released under the [MIT License](LICENSE).
- Built with [MaaFramework](https://github.com/MaaXYZ/MaaFramework), [MaaStellaSora](https://github.com/MaaStellaSora/MaaStellaSora), and unpacked tables from [Hiro420/StellaSoraData](https://github.com/Hiro420/StellaSoraData).
- Bug reports and suggestions: [GitHub Issues](https://github.com/Yukikumo10/StellaSoraAutoTower/issues).
