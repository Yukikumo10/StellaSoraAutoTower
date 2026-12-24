# AutoTowerEX Standalone Resources

This directory contains the minimal, pruned MaaFramework v2 resource closure required to run **AutoTowerEX** (`自动毕业爬塔`) in-process via `runtime.maa_engine` without MFAAvalonia or a full MaaStellaSora installation.

## Attribution & License

The climb-tower pipeline definitions, template images, and multi-region overlays in this directory are derived from **MaaStellaSora** under the MIT License (`Copyright (c) 2024 MaaXYZ`, `Copyright (c) 2025 MaaStellaSora`). See [LICENSE_MaaStellaSora.txt](../vendor/maastellasora_ct/LICENSE_MaaStellaSora.txt) for full license terms.

`resources/base/pipeline/climb_tower/climb_tower_universal650.json` is sourced directly from our canonical AutoTowerEX pipeline at `files/resource/base/pipeline/climb_tower/climb_tower_universal650.json`.

## Directory Layout & Loading Order

`StandaloneMaaEngine.build_resource(lang, platform)` loads bundles in order:

1. `resources/base/` — Core climb-tower pipelines (`climb_tower_agent*.json`, `climb_tower_universal650.json`, pruned `base.json`, `talk.json`, and `climb_tower_neural*.json` subsets), reachable template images (`Base/`, `ClimbTower_agent/` + all 13 `melodies/`, `ClimbTower_neural/`), and CN/multi-script OCR model (`model/ocr/`).
2. `resources/{tw,en,jp,kr}/` *(optional, loaded when `lang != "cn"`)* — Region-specific OCR patterns, UI button overlays, and Korean OCR model (`kr/model/ocr/`).
3. `resources/windows/` *(optional, loaded on Windows desktop controllers)* — Native Windows pipeline flag overlay.

Unrelated daily, commission, activity, invite, vita, and legacy archived water-team pipelines/images are intentionally excluded.

## OCR Model Binaries (`.onnx`, gitignored)

Because `*.onnx` binaries are gitignored in `.gitignore`, the ONNX files are kept locally for execution and are not tracked in git:

- `resources/base/model/ocr/det.onnx` & `rec.onnx` (paired with tracked `keys.txt` and `README.md`)
- `resources/kr/model/ocr/det.onnx` & `rec.onnx` (paired with tracked `keys.txt` and `LICENSE`, needed for Korean server `lang="kr"`)

To populate or refresh local OCR models and upstream climb-tower resources from a local MaaStellaSora release, run:

```powershell
python tools/sync_upstream.py --upstream <path_to_MaaStellaSora> --apply
```

## Single Source of Truth for Strategy Configs

Event rules (`ascension_event_universal650_{cn,tw,en,jp,kr}.json`) and the trekker/disc catalog (`tower8_trekker_catalog.json`) remain at `files/agent/agent_config/` as the single source of truth shared between the MaaStellaSora plugin installer and the standalone runtime.
