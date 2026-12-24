# Legacy MaaStellaSora Plugin Mode (Compatibility Archive Notice)

Starting with **AutoTowerEX Studio v2.0.0**, AutoTowerEX runs as an independent Windows desktop application (`app.py` / `AutoTowerEX.vbs` / `AutoTowerEX.bat`) with:

- Built-in **PySide6** desktop GUI (Launch Studio, Live Run Monitor, Offline CRN Tower 8 Simulator Lab, Records & Updater Center)
- In-process **MaaFramework** runtime (`runtime/`) with zero external MaaStellaSora / MFAAvalonia installation required
- `< 1 MB` domestic-friendly **Delta Auto-Updater** (`updater/`) with SHA-256 verification and automatic rollback

## Legacy Plugin Installer Compatibility

For users who still prefer running AutoTowerEX as a task plugin inside an existing **MaaStellaSora (`v1.12.0+` / MFAAvalonia)** installation, the legacy root installer and helper scripts remain intact and functional at the repository root:

- `install.py` — idempotent plugin installer & uninstaller (`python install.py --target <MaaStellaSora_dir>` / `--uninstall`)
- `一键导入到MaaStellaSora.bat` — Windows drag-and-drop wrapper for `install.py`
- `一键卸载.bat` — Windows drag-and-drop uninstaller wrapper
- `update_catalog.py` & `一键更新秘纹与角色底表.bat` — online CN/multi-region trekker & disc catalog updater

## Single Source of Truth

Both **AutoTowerEX Studio** (standalone) and the **legacy MaaStellaSora plugin installer** share the exact same canonical strategy code and data files under `files/`:

- `files/agent/custom/climb_tower/universal_650_script.py`
- `files/agent/custom/climb_tower/auto_tower_ex/*.py`
- `files/agent/agent_config/tower8_trekker_catalog.json`
- `files/agent/agent_config/ascension_event_universal650_{cn,tw,en,jp,kr}.json`
- `files/resource/base/pipeline/climb_tower/climb_tower_universal650.json`
- `files/interface/tasks/climb_tower_universal650.json`

Strategy updates automatically benefit both modes without code duplication. New desktop features (visual preset inspector, offline CRN simulator, live floor stepper, and one-click delta hot-updates) are exclusive to **AutoTowerEX Studio**.
