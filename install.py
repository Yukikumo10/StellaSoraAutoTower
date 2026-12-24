"""Idempotent installer / uninstaller for MaaStellaSora 通用650刷纪录（预设码全队版）."""
from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path

PACK_DIR = Path(__file__).resolve().parent
FILES_DIR = PACK_DIR / "files"

MANAGED_REL_FILES = [
    "agent/agent_config/ascension_event_universal650_cn.json",
    "agent/agent_config/ascension_event_universal650_tw.json",
    "agent/agent_config/ascension_event_universal650_en.json",
    "agent/agent_config/ascension_event_universal650_jp.json",
    "agent/agent_config/ascension_event_universal650_kr.json",
    "agent/agent_config/tower8_trekker_catalog.json",
    "agent/custom/climb_tower/universal_650_script.py",
    "agent/custom/climb_tower/auto_tower_ex/__init__.py",
    "agent/custom/climb_tower/auto_tower_ex/abort.py",
    "agent/custom/climb_tower/auto_tower_ex/discs.py",
    "agent/custom/climb_tower/auto_tower_ex/events.py",
    "agent/custom/climb_tower/auto_tower_ex/harmony.py",
    "agent/custom/climb_tower/auto_tower_ex/potential.py",
    "agent/custom/climb_tower/auto_tower_ex/potential_handler.py",
    "agent/custom/climb_tower/auto_tower_ex/prep.py",
    "agent/custom/climb_tower/auto_tower_ex/preset.py",
    "agent/custom/climb_tower/auto_tower_ex/progress.py",
    "agent/custom/climb_tower/auto_tower_ex/screen.py",
    "agent/custom/climb_tower/auto_tower_ex/settlement.py",
    "agent/custom/climb_tower/auto_tower_ex/shop.py",
    "agent/custom/climb_tower/auto_tower_ex/shop_strategy.py",
    "agent/custom/climb_tower/auto_tower_ex/state.py",
    "resource/base/pipeline/climb_tower/climb_tower_universal650.json",
    "interface/tasks/climb_tower_universal650.json",
]

INTERFACE_IMPORT = "interface/tasks/climb_tower_universal650.json"
INIT_IMPORT_LINE = "from .universal_650_script import *"
INIT_ALL_SYMBOLS = [
    "Universal650PreparationAction",
    "Universal650SelectPartyAction",
    "Universal650ReadSetupAndStartAction",
    "Universal650PopupClickAction",
    "Universal650EarlyAbortRecognition",
    "Universal650ShopAction",
    "Universal650LeaveShopAction",
    "Universal650AbortAndDecomposeAction",
    "Universal650RecordLogAction",
    "Universal650LoopAction",
    "Universal650ChoosePotentialRecognition",
    "Universal650EventRecognition",
]


def _validate_target(target: Path) -> None:
    if not (target / "interface.json").exists():
        raise SystemExit(f"[错误] 目标目录下未找到 interface.json: {target}")
    if not (target / "agent" / "custom" / "climb_tower" / "__init__.py").exists():
        raise SystemExit(f"[错误] 目标目录下未找到 agent/custom/climb_tower/__init__.py: {target}")


def _patch_interface_json(target: Path, uninstall: bool = False) -> None:
    path = target / "interface.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    imports = list(data.get("import") or [])
    if uninstall:
        imports = [x for x in imports if x != INTERFACE_IMPORT]
    elif INTERFACE_IMPORT not in imports:
        anchor = "interface/tasks/climb_tower.json"
        if anchor in imports:
            imports.insert(imports.index(anchor) + 1, INTERFACE_IMPORT)
        else:
            imports.append(INTERFACE_IMPORT)
    data["import"] = imports
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _patch_climb_tower_init(target: Path, uninstall: bool = False) -> None:
    path = target / "agent" / "custom" / "climb_tower" / "__init__.py"
    text = path.read_text(encoding="utf-8")
    eol = "\r\n" if "\r\n" in text else "\n"

    if uninstall:
        cleaned = []
        for ln in text.splitlines():
            st = ln.strip()
            if st == INIT_IMPORT_LINE:
                continue
            if any(st in (f'"{sym}",', f'"{sym}"', f"'{sym}',", f"'{sym}'") for sym in INIT_ALL_SYMBOLS):
                continue
            cleaned.append(ln)
        path.write_text(eol.join(cleaned) + eol, encoding="utf-8")
        return

    if INIT_IMPORT_LINE not in text:
        if "__all__" in text:
            text = text.replace("__all__", INIT_IMPORT_LINE + eol + eol + "__all__", 1)
            text = text.replace(eol + eol + eol + "__all__", eol + eol + "__all__")
        else:
            text = text.rstrip() + eol + INIT_IMPORT_LINE + eol

    m = re.search(r"(__all__\s*=\s*\[)(.*?)(\])", text, flags=re.DOTALL)
    if m:
        body = m.group(2)
        existing = set(re.findall(r'["\']([^"\']+)["\']', body))
        to_add = [s for s in INIT_ALL_SYMBOLS if s not in existing]
        if to_add:
            stripped = body.rstrip()
            if stripped and not stripped.endswith(","):
                stripped += ","
            add_block = "".join(f'{eol}    "{s}",' for s in to_add)
            text = text[: m.start(2)] + stripped + add_block + eol + text[m.end(2) :]

    path.write_text(text, encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description="Install or uninstall MaaStellaSora 自动毕业爬塔 (AutoTowerEX).")
    ap.add_argument("--target", required=True, help="Path to MaaStellaSora root directory")
    ap.add_argument("--uninstall", action="store_true", help="Remove installed custom files and patches")
    args = ap.parse_args()

    target = Path(args.target).resolve()
    _validate_target(target)

    if args.uninstall:
        for rel in MANAGED_REL_FILES:
            dst = target / rel
            if dst.exists():
                dst.unlink()
        pkg_dir = target / "agent" / "custom" / "climb_tower" / "auto_tower_ex"
        if pkg_dir.exists():
            shutil.rmtree(pkg_dir)
        _patch_interface_json(target, uninstall=True)
        _patch_climb_tower_init(target, uninstall=True)
        print(f"[完成] 已干净卸载「自动毕业爬塔」全部文件与注册补丁 -> {target}")
        return

    for rel in MANAGED_REL_FILES:
        src = FILES_DIR / rel
        dst = target / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    _patch_interface_json(target, uninstall=False)
    _patch_climb_tower_init(target, uninstall=False)
    print(f"[完成] 已成功导入 {len(MANAGED_REL_FILES)} 个文件并注册「自动毕业爬塔」-> {target}")
    print("请重启 MaaStellaSora，在「星塔」任务分组中即可看到「自动毕业爬塔」。")


if __name__ == "__main__":
    main()
