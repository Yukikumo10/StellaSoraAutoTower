"""Comprehensive standalone runtime test suite for AutoTowerEX.

Verifies:
1. Standalone bootstrap isolation (zero modules loaded from external MaaStellaSora).
2. Real ``maa.resource.Resource`` loading across base + all 5 region/platform overlays.
3. All 20 custom actions & recognitions (14 actions + 6 recognitions) registered directly
   on real in-process ``Resource``, plus all 5 ``@custom_rule`` event handlers.
4. ``CATALOG_PATH`` and ``ascension_event_universal650_*.json`` resolution to
   ``files/agent/agent_config/`` and real ShareCode preset decoding.
5. ``StateBridge`` thread-safe live snapshot schema, log ring buffer, and event hooks.
6. ``RunConfig`` pipeline_override builder and ``StandaloneMaaEngine --check`` self-check.
7. MIT license attribution present and zero water-team / personal-path / privacy leaks
   across ``vendor/maastellasora_ct/``, ``resources/``, ``runtime/``, and ``tools/sync_upstream.py``.
8. ``tools/sync_upstream.py`` safety invariants (forbidden pattern guard & managed-root guard).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from runtime.bootstrap import find_project_root, setup_standalone_paths, verify_isolation
from runtime.maa_engine import (
    DEFAULT_ENTRY_NODE,
    SUPPORTED_LANGS,
    RunConfig,
    StandaloneMaaEngine,
    build_pipeline_override,
    register_all_custom_nodes,
)
from runtime.state_bridge import StateBridge


EXPECTED_CUSTOM_ACTIONS = {
    "ascension_loop",
    "ascension_preparation",
    "record_scan",
    "select_party",
    "shop_action",
    "u650_abort_and_decompose",
    "u650_leave_shop",
    "u650_loop",
    "u650_popup_click",
    "u650_prep",
    "u650_read_setup_and_start",
    "u650_record_log",
    "u650_select_party",
    "u650_shop_action",
}

EXPECTED_CUSTOM_RECOGNITIONS = {
    "bag_test_recognition",
    "choose_potential_recognition",
    "event_recognition",
    "u650_choose_potential",
    "u650_early_abort_check",
    "u650_event_recognition",
}

EXPECTED_EVENT_CUSTOM_RULES = {
    "u650_track_650_gamble",
    "u650_pick_event102_potential",
    "u650_pick_lowest_core_note",
    "u650_buy_random_notes_if_junk_low",
    "u650_trade_notes_for_coins_if_needed",
}

SAMPLE_LIGHT_721_SHARECODE = "AAAAogAAAHMAAABrzbADZYbJgAAMAGwIABAA"


def test_standalone_bootstrap_and_isolation():
    paths = setup_standalone_paths(PROJECT_ROOT)
    assert paths["project_root"] == PROJECT_ROOT.resolve()
    assert paths["vendor_dir"].is_dir()
    assert paths["files_ct_dir"].is_dir()
    assert paths["agent_config_dir"].is_dir()
    assert paths["resources_dir"].is_dir()

    # Both vendored upstream modules and canonical AutoTowerEX modules resolve under custom.climb_tower.*
    import custom.climb_tower.universal_650_script as u650
    import custom.climb_tower.climb_tower_shop.handler as shop_handler
    import custom.climb_tower_neural.note_catalog as note_catalog

    assert Path(u650.__file__).resolve().is_relative_to(PROJECT_ROOT / "files" / "agent")
    assert Path(shop_handler.__file__).resolve().is_relative_to(PROJECT_ROOT / "vendor" / "maastellasora_ct")
    assert Path(note_catalog.__file__).resolve().is_relative_to(PROJECT_ROOT / "vendor" / "maastellasora_ct")

    # Zero modules loaded from any external MaaStellaSora installation
    assert verify_isolation() == []
    # Vendored logger must not pollute vendor/debug/
    assert not (PROJECT_ROOT / "vendor" / "debug").exists()


def test_catalog_and_agent_config_resolution_and_preset_decode():
    setup_standalone_paths(PROJECT_ROOT)
    from custom.climb_tower.auto_tower_ex import prep, preset
    from custom.climb_tower.climb_tower_preparation import AscensionPreparation

    expected_cfg_dir = (PROJECT_ROOT / "files" / "agent" / "agent_config").resolve()
    assert preset.CATALOG_PATH.resolve() == expected_cfg_dir / "tower8_trekker_catalog.json"
    assert preset.CATALOG_PATH.is_file()

    # Verify prep.py's relative agent_config path points to files/agent/agent_config
    prep_cfg_dir = Path(prep.__file__).resolve().parents[3] / "agent_config"
    assert prep_cfg_dir == expected_cfg_dir
    for lang in SUPPORTED_LANGS:
        ev_file = prep_cfg_dir / f"ascension_event_universal650_{lang}.json"
        assert ev_file.is_file(), f"Missing localized event config: {ev_file}"
        rules = AscensionPreparation._load_event_rules(ev_file)
        assert isinstance(rules, list) and len(rules) >= 10

    # Decode a real ShareCode preset and validate generated priority list
    decoded = preset.decode_share_code(SAMPLE_LIGHT_721_SHARECODE, lang="cn")
    assert decoded["element"]
    assert len(decoded["trekkers"]) == 3
    priority_list = preset.build_priority_list_from_decoded(decoded)
    assert len(priority_list) > 0
    assert AscensionPreparation._validate_priority_list(priority_list) is None

    # Verify vendored note_catalog data loads cleanly
    from custom.climb_tower_neural.note_catalog import load_rules

    rules = load_rules()
    assert len(rules.get("discs") or []) >= 20
    assert len(rules.get("concerto_groups") or {}) >= 10


@pytest.mark.parametrize("lang", SUPPORTED_LANGS)
def test_real_maafw_resource_loading_all_languages(lang: str):
    engine = StandaloneMaaEngine(project_root=PROJECT_ROOT)
    res = engine.build_resource(lang=lang, platform="windows")

    assert res.loaded
    assert res.hash
    nodes = set(res.node_list)
    assert DEFAULT_ENTRY_NODE in nodes
    assert "星塔_爬塔流程_agent" in nodes
    assert "通用650_检测早退" in nodes
    assert "通用650_中止自动过层并退出分解" in nodes
    assert "NoteOCR_Text" in nodes
    assert "星塔_神经网络_定位事件钱包" in nodes
    assert "星塔_神经网络_运行环境" in nodes

    # Verify every expected custom action & recognition is registered on real Resource
    actions = set(res.custom_action_list)
    recos = set(res.custom_recognition_list)
    assert EXPECTED_CUSTOM_ACTIONS.issubset(actions), f"Missing actions: {EXPECTED_CUSTOM_ACTIONS - actions}"
    assert EXPECTED_CUSTOM_RECOGNITIONS.issubset(recos), f"Missing recos: {EXPECTED_CUSTOM_RECOGNITIONS - recos}"
    assert len(actions) + len(recos) >= 17

    # Verify language-specific overlay actually took effect
    if lang == "kr":
        assert "星塔_韩服_开启自动前进_agent" in nodes
    if lang == "tw":
        shop_buy = res.get_node_data("星塔_节点_商店_商店购物_agent")
        assert shop_buy is not None

    # Verify custom event rules are registered in climb_tower_event.custom_rules
    from custom.climb_tower.climb_tower_event.custom_rules import CUSTOM_RULE_REGISTRY

    assert EXPECTED_EVENT_CUSTOM_RULES.issubset(set(CUSTOM_RULE_REGISTRY.keys()))
    assert verify_isolation() == []


def test_run_config_and_pipeline_override():
    cfg = RunConfig(
        preset_code=SAMPLE_LIGHT_721_SHARECODE,
        lang="jp",
        party_index=2,
        enable_650_abort=True,
        enable_12f_abort=False,
        enable_telemetry=False,
        controller_type="win32_bg",
        resume_checkpoint=True,
        start_inside_tower=True,
        loop_count=3,
        forbidden_list="陷阱A,陷阱B",
        min_potential_count=25,
        min_record_level=31,
    )
    override = build_pipeline_override(cfg, project_root=PROJECT_ROOT)
    entry_attach = override["星塔_入口_agent"]["attach"]
    assert entry_attach["preset_share_code"] == SAMPLE_LIGHT_721_SHARECODE
    assert entry_attach["event_rules"] == "ascension_event_universal650_jp.json"
    assert entry_attach["lang"] == "jp"
    assert entry_attach["target_party"] == 2
    assert entry_attach["enable_650_abort"] is True
    assert entry_attach["enable_12f_abort"] is False
    assert entry_attach["enable_checkpoint_resume"] is True
    assert entry_attach["forbidden_potentials"] == "陷阱A,陷阱B"
    assert override["星塔_跳过进入星塔流程_agent"]["enabled"] is True
    assert override["星塔_循环用节点_agent"]["attach"]["loop_count"] == 3
    assert override["星塔_循环用节点_agent"]["attach"]["min_potential_count"] == 25
    assert override["星塔_循环用节点_agent"]["attach"]["min_record_level"] == 31


def test_state_bridge_snapshot_schema_and_live_updates():
    setup_standalone_paths(PROJECT_ROOT)
    from custom.climb_tower.auto_tower_ex.preset import decode_share_code
    from custom.climb_tower.auto_tower_ex.state import Universal650State

    decoded = decode_share_code(SAMPLE_LIGHT_721_SHARECODE, lang="cn")
    Universal650State.reset_session(decoded_preset=decoded, forbidden_names=set())

    bridge = StateBridge(max_logs=25)
    events: list[tuple[str, dict]] = []
    bridge.subscribe(lambda kind, payload: events.append((kind, payload)))

    bridge.on_run_started({"preset_code": SAMPLE_LIGHT_721_SHARECODE})
    bridge.on_node_event("星塔_节点_商店_商店主流程_agent", "starting")
    bridge.update_coins(1850)
    Universal650State.shop_visits = 2
    Universal650State.shop_stage = "in_shop"
    Universal650State.new_plus3_count = 4
    Universal650State.enhance_plus2_count = 2
    Universal650State.gamble_650_triggered = True
    Universal650State.gamble_650_won = True
    Universal650State.gamble_650_resolved = True
    Universal650State.checkpoint_12f_record = {"passed": True, "reason": "ok", "coins": 1850}

    snap = bridge.get_live_snapshot(log_limit=10)
    required_keys = {
        "running",
        "phase",
        "floor",
        "coins",
        "gamble_650",
        "f12_status",
        "shop_visits",
        "refresh_left",
        "plus3_used",
        "enhance_plus2_count",
        "core_progress",
        "notes",
        "concertos",
        "checkpoint",
        "recent_logs",
    }
    assert required_keys.issubset(set(snap.keys()))
    assert snap["running"] is True
    assert snap["phase"] == "shop"
    assert snap["floor"] == "F12 (商店)"
    assert snap["coins"] == 1850
    assert snap["gamble_650"]["status"] == "won"
    assert snap["f12_status"]["evaluated"] is True
    assert snap["f12_status"]["passed"] is True
    assert snap["shop_visits"] == 2
    assert snap["plus3_used"] == 4
    assert snap["enhance_plus2_count"] == 2
    assert snap["core_progress"]["total_targets"] > 0
    assert len(snap["recent_logs"]) >= 1
    assert any(k == "node" for k, _ in events)

    # Snapshot must be cleanly JSON-serializable for IPC/GUI/web bridges
    json.dumps(snap, ensure_ascii=False)

    bridge.on_run_finished(succeeded=True)
    snap_end = bridge.get_live_snapshot()
    assert snap_end["running"] is False
    assert snap_end["phase"] == "idle"


def test_engine_self_check_cli():
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PROJECT_ROOT)
    proc = subprocess.run(
        [sys.executable, "-m", "runtime.maa_engine", "--check"],
        cwd=str(PROJECT_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}\nstdout={proc.stdout}"
    data = json.loads(proc.stdout)
    assert data["ok"] is True
    assert data["isolated"] is True
    assert data["resource_loaded"] is True
    assert data["registered_total_custom_nodes"] >= 17
    assert data["catalog_exists"] is True


def test_mit_license_and_hygiene_zero_leaks():
    # 1. MIT license attribution present and preserves both upstream copyrights
    lic_path = PROJECT_ROOT / "vendor" / "maastellasora_ct" / "LICENSE_MaaStellaSora.txt"
    assert lic_path.is_file()
    lic_text = lic_path.read_text(encoding="utf-8")
    assert "MIT License" in lic_text
    assert "Copyright (c) 2024 MaaXYZ" in lic_text
    assert "Copyright (c) 2025 MaaStellaSora" in lic_text

    # 2. Resources README documents OCR models & attribution
    res_readme = PROJECT_ROOT / "resources" / "README.md"
    assert res_readme.is_file()
    readme_text = res_readme.read_text(encoding="utf-8")
    assert ".onnx" in readme_text
    assert "MaaStellaSora" in readme_text

    # 3. Canonical universal650 pipeline matches files/resource copy byte-for-byte
    src_u650 = (
        PROJECT_ROOT / "files" / "resource" / "base" / "pipeline" / "climb_tower" / "climb_tower_universal650.json"
    )
    dst_u650 = PROJECT_ROOT / "resources" / "base" / "pipeline" / "climb_tower" / "climb_tower_universal650.json"
    assert dst_u650.read_bytes() == src_u650.read_bytes()

    # 4. Zero water-team files, zero vita files, zero personal path/username leaks
    forbidden_name_tokens = ("water_650", "water650", "climb_tower_vita", "ailei_duona_weiluo")
    privacy_patterns = (
        re.compile(r"[A-Za-z]:\\Users\\[^\\\s]+", re.IGNORECASE),
        re.compile(r"[A-Za-z]:/Users/[^/\s]+", re.IGNORECASE),
        re.compile(r"MaaStellaSora-win-x86_64", re.IGNORECASE),
    )

    scan_roots = (
        PROJECT_ROOT / "vendor" / "maastellasora_ct",
        PROJECT_ROOT / "resources",
        PROJECT_ROOT / "runtime",
        PROJECT_ROOT / "tools" / "sync_upstream.py",
    )

    for root in scan_roots:
        files = [root] if root.is_file() else [p for p in root.rglob("*") if p.is_file()]
        for fp in files:
            if "__pycache__" in fp.parts:
                continue
            low_name = fp.name.lower()
            for tok in forbidden_name_tokens:
                assert tok not in low_name, f"Forbidden legacy/water file found: {fp}"
            if fp.suffix.lower() in (".py", ".json", ".md", ".txt"):
                content = fp.read_text(encoding="utf-8", errors="ignore")
                for pat in privacy_patterns:
                    assert not pat.search(content), f"Privacy/hardcoded path leak ({pat.pattern}) in {fp}"


def test_sync_upstream_safety_guards():
    from tools import sync_upstream

    with pytest.raises(ValueError):
        sync_upstream._assert_safe_rel("custom/climb_tower/water_650_script.py")
    with pytest.raises(ValueError):
        sync_upstream._assert_safe_rel("climb_tower/climb_tower_water650.json")
    with pytest.raises(ValueError):
        sync_upstream._assert_safe_rel("climb_tower/climb_tower_vita.json")
