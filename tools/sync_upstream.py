"""Upstream diff & sync tool for AutoTowerEX standalone vendor & resources.

Compares a local MaaStellaSora installation against our pruned standalone
runtime base under ``vendor/maastellasora_ct/`` and ``resources/``, and
optionally refreshes ONLY those upstream climb-tower files with ``--apply``.

Strict safety invariants:
- NEVER modifies ``files/agent/custom/climb_tower/auto_tower_ex/``,
  ``files/agent/custom/climb_tower/universal_650_script.py``,
  ``files/agent/agent_config/``, ``runtime/``, ``gui/``, or ``sim/``.
- NEVER copies legacy water-team files (``water_650_script.py``,
  ``climb_tower_water650.json``), ``climb_tower_vita.json``, unrelated
  daily/commission tasks, or ``__pycache__``.
- Always sources ``resources/base/pipeline/climb_tower/climb_tower_universal650.json``
  from our canonical ``files/resource/base/pipeline/climb_tower/climb_tower_universal650.json``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jsonc


PROJECT_ROOT = Path(__file__).resolve().parents[1]
VENDOR_ROOT = PROJECT_ROOT / "vendor" / "maastellasora_ct"
RESOURCES_ROOT = PROJECT_ROOT / "resources"
CANONICAL_U650_PIPELINE = (
    PROJECT_ROOT / "files" / "resource" / "base" / "pipeline" / "climb_tower" / "climb_tower_universal650.json"
)
AUTO_TOWER_EX_ROOT = PROJECT_ROOT / "files" / "agent" / "custom" / "climb_tower"

# Forbidden filenames/substrings that must NEVER enter vendor/ or resources/
FORBIDDEN_PATTERNS = (
    "water_650",
    "water650",
    "climb_tower_vita",
    "ailei_duona_weiluo",
    "__pycache__",
)

# Exact upstream Python/data files copied from <upstream>/agent/<rel> -> vendor/maastellasora_ct/<rel>
VENDOR_AGENT_FILES: tuple[str, ...] = (
    "custom/interactor_template.py",
    "custom/climb_tower/climb_tower_loop.py",
    "custom/climb_tower/climb_tower_melody_scan.py",
    "custom/climb_tower/climb_tower_potential_scan.py",
    "custom/climb_tower/climb_tower_preparation.py",
    "custom/climb_tower/climb_tower_record_scan.py",
    "custom/climb_tower/climb_tower_event/__init__.py",
    "custom/climb_tower/climb_tower_event/custom_rules.py",
    "custom/climb_tower/climb_tower_event/main.py",
    "custom/climb_tower/climb_tower_event/models.py",
    "custom/climb_tower/climb_tower_potential/__init__.py",
    "custom/climb_tower/climb_tower_potential/context.py",
    "custom/climb_tower/climb_tower_potential/handler_default.py",
    "custom/climb_tower/climb_tower_potential/handler_json.py",
    "custom/climb_tower/climb_tower_potential/handler_preset.py",
    "custom/climb_tower/climb_tower_potential/handler_preset2.py",
    "custom/climb_tower/climb_tower_potential/interactor.py",
    "custom/climb_tower/climb_tower_potential/korean_level.py",
    "custom/climb_tower/climb_tower_potential/main.py",
    "custom/climb_tower/climb_tower_potential/state.py",
    "custom/climb_tower/climb_tower_shop/__init__.py",
    "custom/climb_tower/climb_tower_shop/context.py",
    "custom/climb_tower/climb_tower_shop/handler.py",
    "custom/climb_tower/climb_tower_shop/interactor.py",
    "custom/climb_tower/climb_tower_shop/item_translations.json",
    "custom/climb_tower/climb_tower_shop/main.py",
    "custom/climb_tower/climb_tower_shop/pipeline.py",
    "custom/climb_tower/climb_tower_shop/pipeline_buyer.py",
    # Minimal pure-utility OCR & disc catalog closure used by auto_tower_ex (no neural model/callbacks)
    "custom/climb_tower_neural/image_ops.py",
    "custom/climb_tower_neural/name_matching.py",
    "custom/climb_tower_neural/note_catalog.py",
    "custom/climb_tower_neural/note_cross_checks.py",
    "custom/climb_tower_neural/note_ocr.py",
    "custom/climb_tower_neural/note_setup_reader.py",
    "custom/climb_tower_neural/paths.py",
    "custom/climb_tower_neural/data/bag_preset_rules.json",
    "custom/climb_tower_neural/data/note_ocr_rules.json",
    "custom/climb_tower_neural/data/note_rules.json",
    # Shared agent utils & i18n translations
    "utils/__init__.py",
    "utils/dev_config.py",
    "utils/image_handler.py",
    "utils/logger.py",
    "agent_config/i18n/zh_cn.json",
    "agent_config/i18n/zh_hant.json",
    "agent_config/i18n/en_us.json",
    "agent_config/i18n/ja_jp.json",
    "agent_config/i18n/ko_kr.json",
)

# Synthesized minimal package __init__.py files (avoid pulling unrelated daily/water/neural tasks)
SYNTHETIC_VENDOR_FILES: dict[str, str] = {
    "custom/__init__.py": (
        '"""Minimal standalone climb-tower namespace extracted from MaaStellaSora (MIT)."""\n'
    ),
    "custom/climb_tower/__init__.py": (
        '"""Upstream MaaStellaSora climb-tower runtime base (MIT).\n\n'
        "AutoTowerEX modules (``auto_tower_ex`` and ``universal_650_script``) are\n"
        "resolved from ``files/agent/custom/climb_tower`` via ``runtime.bootstrap``.\n"
        '"""\n\n'
        "from .climb_tower_shop import *\n"
        "from .climb_tower_preparation import *\n"
        "from .climb_tower_loop import *\n"
        "from .climb_tower_record_scan import *\n"
        "from .climb_tower_melody_scan import *\n"
        "from .climb_tower_event import *\n"
        "from .climb_tower_potential_scan import *\n"
        "from .climb_tower_potential import *\n\n"
        "__all__ = [\n"
        '    "ShopAction",\n'
        '    "AscensionPreparation",\n'
        '    "AscensionLoop",\n'
        '    "SelectParty",\n'
        '    "RecordScanAction",\n'
        '    "EventRecognition",\n'
        '    "PotentialBagTestRecognition",\n'
        "]\n"
    ),
    "custom/climb_tower_neural/__init__.py": (
        '"""Minimal pure-utility note OCR and disc catalog package extracted from MaaStellaSora (MIT).\n\n'
        "Intentionally omits neural network models and AgentServer lazy callbacks.\n"
        '"""\n'
    ),
}

# Exact node allowlists for shared/partial pipeline files (prunes unrelated daily/neural-bag nodes)
FILTERED_PIPELINE_NODES: dict[str, tuple[str, ...]] = {
    "base.json": (
        "通用_返回主页",
        "通用_主页标记",
        "通用_返回按钮",
        "通用_返回主页按钮",
        "通用_关闭心链按钮",
        "通用_点击空白处继续",
        "通用_关闭按钮",
        "通用_关闭升级界面",
        "通用_主页_出发",
        "通用_出发_主界面",
    ),
    "talk.json": (
        "心链_默契提升",
    ),
    "climb_tower/climb_tower_neural.json": (
        "星塔_神经网络_自动前进控件",
        "星塔_神经网络_自动前进中",
        "星塔_神经网络_自动前进已关闭图标",
        "星塔_神经网络_自动前进已关闭文字",
        "星塔_神经网络_恢复自动前进",
        "星塔_神经网络_暂停自动前进",
        "星塔_神经网络_运行环境",
    ),
    "climb_tower/climb_tower_neural_note.json": (
        "NoteOCR_Text",
        "星塔_音符采集_背包数量",
        "星塔_音符采集_协奏等级",
        "星塔_音符采集_事件文本规则",
    ),
    "climb_tower/climb_tower_neural_numbers.json": (
        "星塔_神经网络_定位事件钱包",
        "星塔_神经网络_商店_识别强化所需金币",
    ),
}

# Whole upstream climb_tower pipeline JSONs in resource/base/pipeline/
WHOLE_BASE_PIPELINES: tuple[str, ...] = (
    "climb_tower/climb_tower_agent.json",
    "climb_tower/climb_tower_agent_preparation.json",
    "climb_tower/climb_tower_agent_sub.json",
    "climb_tower/climb_tower_agent_sub_bag.json",
    "climb_tower/climb_tower_agent_sub_event.json",
    "climb_tower/climb_tower_agent_sub_potential.json",
    "climb_tower/climb_tower_agent_sub_shop.json",
)

# Multi-region overlay directories to sync (filtered to climb_tower + base/talk allowlists)
OVERLAY_REGIONS: tuple[str, ...] = ("en", "jp", "tw", "kr", "windows")

# All 13 melody icon templates dynamically referenced via f"ClimbTower_agent/melodies/{melody}.png"
ALL_MELODY_TEMPLATES: tuple[str, ...] = tuple(
    f"ClimbTower_agent/melodies/melody_of_{name}.png"
    for name in (
        "aqua",
        "burst",
        "focus",
        "ignis",
        "luck",
        "lux",
        "pummel",
        "skill",
        "stamina",
        "terra",
        "ultimate",
        "umbra",
        "ventus",
    )
)

# OCR models (note: .onnx binaries are gitignored in .gitignore and kept locally for runtime OCR)
OCR_MODEL_FILES: tuple[str, ...] = (
    "base/model/ocr/det.onnx",
    "base/model/ocr/rec.onnx",
    "base/model/ocr/keys.txt",
    "base/model/ocr/README.md",
    "kr/model/ocr/det.onnx",
    "kr/model/ocr/rec.onnx",
    "kr/model/ocr/keys.txt",
    "kr/model/ocr/LICENSE",
)


@dataclass
class SyncItem:
    rel_dest: str  # relative to project_root (posix)
    dest_path: Path
    desired_bytes: bytes
    source_desc: str


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _adapt_vendor_python(rel_path: str, raw: bytes) -> bytes:
    """Apply minimal, deterministic standalone log-directory hygiene to upstream utils.

    Keeps vendored logs inside the gitignored ``logs/`` folder at the repo root
    instead of polluting ``vendor/debug/``.
    """
    if rel_path == "utils/logger.py":
        text = raw.decode("utf-8")
        old = '    log_dir = Path(__file__).resolve().parents[2] / "debug" / "agent"'
        new = (
            '    _env_log = os.environ.get("AUTOTOWEREX_LOG_DIR")\n'
            '    if _env_log:\n'
            '        log_dir = Path(_env_log) / "agent"\n'
            '    elif Path(__file__).resolve().parents[2].name == "vendor":\n'
            '        log_dir = Path(__file__).resolve().parents[3] / "logs" / "agent"\n'
            '    else:\n'
            '        log_dir = Path(__file__).resolve().parents[2] / "debug" / "agent"'
        )
        if old in text:
            text = text.replace(old, new, 1)
        return text.encode("utf-8")

    if rel_path == "utils/image_handler.py":
        text = raw.decode("utf-8")
        old = (
            'save_dir = Path(__file__).resolve().parents[2] / "debug" / "agent_image"\n'
            "save_dir.mkdir(parents=True, exist_ok=True)"
        )
        new = (
            'save_dir = (\n'
            '    Path(__file__).resolve().parents[3] / "logs" / "agent_image"\n'
            '    if Path(__file__).resolve().parents[2].name == "vendor"\n'
            '    else Path(__file__).resolve().parents[2] / "debug" / "agent_image"\n'
            ")"
        )
        if old in text:
            text = text.replace(old, new, 1)
        old_save = "    file_path = save_dir / filename"
        new_save = "    save_dir.mkdir(parents=True, exist_ok=True)\n    file_path = save_dir / filename"
        if old_save in text and "save_dir.mkdir" not in text.split("def save_image", 1)[-1]:
            text = text.replace(old_save, new_save, 1)
        return text.encode("utf-8")

    if rel_path == "custom/climb_tower/climb_tower_potential/state.py":
        text = raw.decode("utf-8")
        old = '        file_path = Path(__file__).resolve().parents[4] / "debug" / "potential_draws" / filename'
        new = (
            '        _p4 = Path(__file__).resolve().parents[4]\n'
            '        if _p4.name == "vendor":\n'
            '            file_path = _p4.parent / "logs" / "potential_draws" / filename\n'
            '        else:\n'
            '            file_path = _p4 / "debug" / "potential_draws" / filename'
        )
        if old in text:
            text = text.replace(old, new, 1)
        return text.encode("utf-8")

    return raw


def _filter_pipeline_bytes(src_path: Path, allowed_keys: tuple[str, ...]) -> bytes | None:
    """Parse JSONC pipeline and retain ONLY allowed keys in deterministic order."""
    data = jsonc.loads(src_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return None
    filtered = {k: data[k] for k in allowed_keys if k in data}
    if not filtered:
        return None
    return (json.dumps(filtered, ensure_ascii=False, indent=4) + "\n").encode("utf-8")


def _extract_templates_from_pipeline_bytes(raw: bytes) -> set[str]:
    """Extract all template image relative paths from a Maa v2/v1 JSONC pipeline."""
    data = jsonc.loads(raw.decode("utf-8"))
    templates: set[str] = set()
    if not isinstance(data, dict):
        return templates

    def _walk(obj: Any) -> None:
        if not isinstance(obj, dict):
            return
        reco = obj.get("recognition")
        if isinstance(reco, dict):
            param = reco.get("param")
            if isinstance(param, dict):
                tpl = param.get("template")
                if isinstance(tpl, str):
                    templates.add(tpl)
                elif isinstance(tpl, list):
                    templates.update(str(x) for x in tpl if isinstance(x, str))
                for comb in ("any_of", "all_of"):
                    arr = param.get(comb)
                    if isinstance(arr, list):
                        for item in arr:
                            if isinstance(item, dict):
                                _walk(item)
        tpl_v1 = obj.get("template")
        if isinstance(tpl_v1, str):
            templates.add(tpl_v1)
        elif isinstance(tpl_v1, list):
            templates.update(str(x) for x in tpl_v1 if isinstance(x, str))

    for node in data.values():
        _walk(node)
    return templates


def _extract_templates_from_python_dir(py_dir: Path) -> set[str]:
    """Extract concrete .png template references embedded inside Python source files."""
    templates: set[str] = set()
    if not py_dir.exists():
        return templates
    for py_file in py_dir.rglob("*.py"):
        if "__pycache__" in py_file.parts:
            continue
        text = py_file.read_text(encoding="utf-8")
        for match in re.finditer(r'["\']([^"\'{}]+\.png)["\']', text):
            rel = match.group(1).replace("\\", "/")
            if "/" in rel or rel.endswith(".png"):
                templates.add(rel)
    return templates


def _assert_safe_rel(rel: str) -> None:
    low = rel.lower()
    for pat in FORBIDDEN_PATTERNS:
        if pat in low:
            raise ValueError(f"Refusing forbidden path in sync plan: {rel}")


def build_sync_plan(
    upstream_root: Path,
    project_root: Path = PROJECT_ROOT,
    *,
    include_ocr_models: bool = True,
) -> list[SyncItem]:
    """Build the complete, deterministic list of vendored & resource files to sync."""
    upstream_root = upstream_root.resolve()
    project_root = project_root.resolve()
    vendor_root = project_root / "vendor" / "maastellasora_ct"
    resources_root = project_root / "resources"
    u650_pipe_src = (
        project_root / "files" / "resource" / "base" / "pipeline" / "climb_tower" / "climb_tower_universal650.json"
    )

    if not (upstream_root / "agent").is_dir() or not (upstream_root / "resource").is_dir():
        raise FileNotFoundError(
            f"Upstream path does not look like a MaaStellaSora directory (missing agent/ or resource/): {upstream_root}"
        )

    items: list[SyncItem] = []

    # 1. Upstream MIT License attribution
    lic_src = upstream_root / "LICENSE"
    if not lic_src.is_file():
        raise FileNotFoundError(f"Upstream LICENSE file not found: {lic_src}")
    items.append(
        SyncItem(
            rel_dest="vendor/maastellasora_ct/LICENSE_MaaStellaSora.txt",
            dest_path=vendor_root / "LICENSE_MaaStellaSora.txt",
            desired_bytes=lic_src.read_bytes(),
            source_desc="upstream:LICENSE",
        )
    )

    # 2. Vendor upstream Python + data + i18n files
    for rel in VENDOR_AGENT_FILES:
        _assert_safe_rel(rel)
        src = upstream_root / "agent" / rel
        if not src.is_file():
            raise FileNotFoundError(f"Missing expected upstream agent file: {src}")
        raw = _adapt_vendor_python(rel, src.read_bytes())
        items.append(
            SyncItem(
                rel_dest=f"vendor/maastellasora_ct/{rel}",
                dest_path=vendor_root / rel,
                desired_bytes=raw,
                source_desc=f"upstream:agent/{rel}",
            )
        )

    # 3. Synthesized clean package __init__.py files
    for rel, content in SYNTHETIC_VENDOR_FILES.items():
        items.append(
            SyncItem(
                rel_dest=f"vendor/maastellasora_ct/{rel}",
                dest_path=vendor_root / rel,
                desired_bytes=content.encode("utf-8"),
                source_desc="synthetic:standalone-init",
            )
        )

    # 4. Base pipelines (filtered shared files + whole climb_tower_agent* + canonical universal650)
    reachable_templates: set[str] = set(ALL_MELODY_TEMPLATES)
    reachable_templates.update(_extract_templates_from_python_dir(project_root / "files" / "agent" / "custom" / "climb_tower"))

    # Also scan upstream vendor python sources for embedded .png references
    for rel in VENDOR_AGENT_FILES:
        if rel.endswith(".py"):
            txt = (upstream_root / "agent" / rel).read_text(encoding="utf-8")
            for match in re.finditer(r'["\']([^"\'{}]+\.png)["\']', txt):
                reachable_templates.add(match.group(1).replace("\\", "/"))

    base_pipe_src = upstream_root / "resource" / "base" / "pipeline"
    for rel, allowed_keys in FILTERED_PIPELINE_NODES.items():
        src = base_pipe_src / rel
        if not src.is_file():
            raise FileNotFoundError(f"Missing upstream base pipeline: {src}")
        filtered_bytes = _filter_pipeline_bytes(src, allowed_keys)
        if filtered_bytes is None:
            raise RuntimeError(f"Filtered pipeline produced empty output: {rel}")
        reachable_templates.update(_extract_templates_from_pipeline_bytes(filtered_bytes))
        items.append(
            SyncItem(
                rel_dest=f"resources/base/pipeline/{rel}",
                dest_path=resources_root / "base" / "pipeline" / rel,
                desired_bytes=filtered_bytes,
                source_desc=f"upstream-filtered:resource/base/pipeline/{rel}",
            )
        )

    for rel in WHOLE_BASE_PIPELINES:
        _assert_safe_rel(rel)
        src = base_pipe_src / rel
        if not src.is_file():
            raise FileNotFoundError(f"Missing upstream base pipeline: {src}")
        raw = src.read_bytes()
        reachable_templates.update(_extract_templates_from_pipeline_bytes(raw))
        items.append(
            SyncItem(
                rel_dest=f"resources/base/pipeline/{rel}",
                dest_path=resources_root / "base" / "pipeline" / rel,
                desired_bytes=raw,
                source_desc=f"upstream:resource/base/pipeline/{rel}",
            )
        )

    # Canonical universal650 pipeline from OUR repo (never overwritten from upstream)
    if not u650_pipe_src.is_file():
        raise FileNotFoundError(f"Canonical AutoTowerEX pipeline missing: {u650_pipe_src}")
    u650_bytes = u650_pipe_src.read_bytes()
    reachable_templates.update(_extract_templates_from_pipeline_bytes(u650_bytes))
    items.append(
        SyncItem(
            rel_dest="resources/base/pipeline/climb_tower/climb_tower_universal650.json",
            dest_path=resources_root / "base" / "pipeline" / "climb_tower" / "climb_tower_universal650.json",
            desired_bytes=u650_bytes,
            source_desc="repo-canonical:files/resource/base/pipeline/climb_tower/climb_tower_universal650.json",
        )
    )

    # 5. Multi-region overlay pipelines (en, jp, tw, kr, windows) filtered to climb_tower/base/talk
    for region in OVERLAY_REGIONS:
        region_pipe_src = upstream_root / "resource" / region / "pipeline"
        if not region_pipe_src.is_dir():
            continue
        for rel, allowed_keys in FILTERED_PIPELINE_NODES.items():
            src = region_pipe_src / rel
            if not src.is_file():
                continue
            filtered_bytes = _filter_pipeline_bytes(src, allowed_keys)
            if filtered_bytes is None:
                continue
            reachable_templates.update(_extract_templates_from_pipeline_bytes(filtered_bytes))
            items.append(
                SyncItem(
                    rel_dest=f"resources/{region}/pipeline/{rel}",
                    dest_path=resources_root / region / "pipeline" / rel,
                    desired_bytes=filtered_bytes,
                    source_desc=f"upstream-filtered:resource/{region}/pipeline/{rel}",
                )
            )

        ct_dir = region_pipe_src / "climb_tower"
        if ct_dir.is_dir():
            for pf in sorted(ct_dir.glob("*.json")):
                rel = f"climb_tower/{pf.name}"
                if rel in FILTERED_PIPELINE_NODES:
                    continue
                low = pf.name.lower()
                if any(pat in low for pat in FORBIDDEN_PATTERNS):
                    continue
                if not (pf.name.startswith("climb_tower_agent") or pf.name == "climb_tower_shop_agent.json"):
                    continue
                raw = pf.read_bytes()
                reachable_templates.update(_extract_templates_from_pipeline_bytes(raw))
                items.append(
                    SyncItem(
                        rel_dest=f"resources/{region}/pipeline/{rel}",
                        dest_path=resources_root / region / "pipeline" / rel,
                        desired_bytes=raw,
                        source_desc=f"upstream:resource/{region}/pipeline/{rel}",
                    )
                )

    # 6. Reachable template images (base + matching overlay overrides)
    base_img_root = upstream_root / "resource" / "base" / "image"
    valid_templates = sorted(
        t for t in reachable_templates if (base_img_root / t).is_file()
    )
    for rel_img in valid_templates:
        _assert_safe_rel(rel_img)
        src = base_img_root / rel_img
        items.append(
            SyncItem(
                rel_dest=f"resources/base/image/{rel_img}",
                dest_path=resources_root / "base" / "image" / rel_img,
                desired_bytes=src.read_bytes(),
                source_desc=f"upstream:resource/base/image/{rel_img}",
            )
        )
        for region in OVERLAY_REGIONS:
            ov_src = upstream_root / "resource" / region / "image" / rel_img
            if ov_src.is_file():
                items.append(
                    SyncItem(
                        rel_dest=f"resources/{region}/image/{rel_img}",
                        dest_path=resources_root / region / "image" / rel_img,
                        desired_bytes=ov_src.read_bytes(),
                        source_desc=f"upstream:resource/{region}/image/{rel_img}",
                    )
                )

    # 7. OCR models (base + kr)
    if include_ocr_models:
        for rel_model in OCR_MODEL_FILES:
            src = upstream_root / "resource" / rel_model
            if src.is_file():
                items.append(
                    SyncItem(
                        rel_dest=f"resources/{rel_model}",
                        dest_path=resources_root / rel_model,
                        desired_bytes=src.read_bytes(),
                        source_desc=f"upstream:resource/{rel_model}",
                    )
                )

    return items


def compute_diff(
    items: list[SyncItem],
    project_root: Path = PROJECT_ROOT,
    *,
    include_ocr_models: bool = True,
) -> dict[str, list[str]]:
    """Compute added, modified, unchanged, and extra/deleted managed files."""
    project_root = project_root.resolve()
    desired_by_rel = {item.rel_dest: item for item in items}
    added: list[str] = []
    modified: list[str] = []
    unchanged: list[str] = []

    for rel, item in sorted(desired_by_rel.items()):
        if not item.dest_path.is_file():
            added.append(rel)
        elif _sha256(item.dest_path.read_bytes()) != _sha256(item.desired_bytes):
            modified.append(rel)
        else:
            unchanged.append(rel)

    # Detect extraneous files inside managed roots (excluding resources/README.md and __pycache__)
    deleted: list[str] = []
    managed_roots = (project_root / "vendor" / "maastellasora_ct", project_root / "resources")
    for mroot in managed_roots:
        if not mroot.exists():
            continue
        for existing in sorted(mroot.rglob("*")):
            if not existing.is_file():
                continue
            if "__pycache__" in existing.parts:
                continue
            rel = existing.relative_to(project_root).as_posix()
            if rel == "resources/README.md":
                continue
            if not include_ocr_models and rel.endswith(".onnx"):
                continue
            if rel not in desired_by_rel:
                deleted.append(rel)

    return {
        "added": added,
        "modified": modified,
        "deleted": deleted,
        "unchanged": unchanged,
    }


def apply_sync(
    items: list[SyncItem],
    *,
    project_root: Path = PROJECT_ROOT,
    prune_extra: bool = True,
    include_ocr_models: bool = True,
) -> dict[str, list[str]]:
    """Apply the sync plan strictly inside vendor/maastellasora_ct/ and resources/."""
    project_root = project_root.resolve()
    allowed_roots = (
        (project_root / "vendor" / "maastellasora_ct").resolve(),
        (project_root / "resources").resolve(),
    )

    diff = compute_diff(items, project_root, include_ocr_models=include_ocr_models)
    for item in items:
        resolved = item.dest_path.resolve()
        if not any(resolved == r or r in resolved.parents for r in allowed_roots):
            raise RuntimeError(f"Refusing to write outside managed vendor/resources roots: {resolved}")
        if item.rel_dest in diff["added"] or item.rel_dest in diff["modified"]:
            item.dest_path.parent.mkdir(parents=True, exist_ok=True)
            item.dest_path.write_bytes(item.desired_bytes)

    if prune_extra:
        for rel in diff["deleted"]:
            target = (project_root / rel).resolve()
            if any(r in target.parents for r in allowed_roots) and target.is_file():
                target.unlink()

    return diff


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compare or sync MaaStellaSora upstream climb-tower vendor & resources."
    )
    parser.add_argument(
        "--upstream",
        type=Path,
        default=Path(os.environ["MAASTELLASORA_DIR"]) if os.environ.get("MAASTELLASORA_DIR") else None,
        help="Path to local MaaStellaSora root directory (or set MAASTELLASORA_DIR env var).",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply changes into vendor/maastellasora_ct/ and resources/.",
    )
    parser.add_argument(
        "--no-prune",
        action="store_true",
        help="With --apply, do not delete extra files in vendor/ or resources/.",
    )
    parser.add_argument(
        "--skip-ocr",
        action="store_true",
        help="Skip syncing OCR model binaries (.onnx / keys.txt).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print diff report as JSON.",
    )
    args = parser.parse_args(argv)

    if args.upstream is None:
        parser.error("--upstream <path_to_MaaStellaSora> is required (or set MAASTELLASORA_DIR).")

    include_ocr = not args.skip_ocr
    items = build_sync_plan(args.upstream, PROJECT_ROOT, include_ocr_models=include_ocr)

    if args.apply:
        diff = apply_sync(
            items,
            project_root=PROJECT_ROOT,
            prune_extra=not args.no_prune,
            include_ocr_models=include_ocr,
        )
        mode = "APPLIED"
    else:
        diff = compute_diff(items, PROJECT_ROOT, include_ocr_models=include_ocr)
        mode = "DIFF (dry-run)"

    if args.json:
        print(
            json.dumps(
                {
                    "mode": mode,
                    "managed_files": len(items),
                    "added": diff["added"],
                    "modified": diff["modified"],
                    "deleted": diff["deleted"],
                    "unchanged_count": len(diff["unchanged"]),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(f"[{mode}] Managed files: {len(items)} | "
          f"added={len(diff['added'])}, modified={len(diff['modified'])}, "
          f"deleted={len(diff['deleted'])}, unchanged={len(diff['unchanged'])}")
    for kind in ("added", "modified", "deleted"):
        if diff[kind]:
            print(f"\n  {kind.upper()} ({len(diff[kind])}):")
            for rel in diff[kind]:
                print(f"    - {rel}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
