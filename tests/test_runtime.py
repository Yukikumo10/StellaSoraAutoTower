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
    "u650_ceiling_choose_event",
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
    assert override["星塔_节点_选择潜能_agent"]["attach"]["max_refresh_count"] == 8
    assert override["星塔_节点_选择潜能_agent"]["attach"]["reserved_coin"] == 0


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


def test_ceiling_core_pink_core_filters_wrong_stream_and_preserves_reliability(monkeypatch):
    setup_standalone_paths(PROJECT_ROOT)
    from custom.climb_tower.auto_tower_ex.ceiling_core import (
        build_ledger_from_runtime_state,
        build_screen_offers,
    )
    from custom.climb_tower.auto_tower_ex.potential_handler import Universal650PriorityHandler
    from custom.climb_tower.auto_tower_ex.preset import decode_share_code
    from custom.climb_tower.auto_tower_ex.state import Universal650State
    from custom.climb_tower.climb_tower_potential.context import (
        DEFAULT_POTENTIAL_LAYOUTS,
        Parameters,
        Potential,
        PotentialContext,
        PotentialLayout,
    )
    from custom.climb_tower.climb_tower_potential.state import State

    monkeypatch.setattr(Universal650State, "save_checkpoint", classmethod(lambda cls: True))

    fire_code = "AAAAcgAAAHkAAAB+MAbA7ADNsAMAAMwGGAGBtwAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAADFG44glEA="
    decoded = decode_share_code(fire_code, lang="cn")
    State.reset()
    Universal650State.reset_session(decoded_preset=decoded, forbidden_names=set(), enable_ceiling_core=True)

    def _make_handler(names: list[str]) -> Universal650PriorityHandler:
        params = Parameters(
            potential_source="default",
            max_refresh_count=8,
            reserved_coin=0,
            priority_list=[],
            handler="json",
            environment="default",
            threshold_coef_str="1.0",
            threshold_decay_str="0.8",
            last_consequence="",
            lang="cn",
        )
        data = PotentialContext(params=params, core_potential=True, potential_rarities=["core"] * len(names))
        layouts = [PotentialLayout(**l) for l in DEFAULT_POTENTIAL_LAYOUTS[len(names)]]
        pots = []
        for idx, nm in enumerate(names):
            p = Potential(layout=layouts[idx], index=idx, rarity="core", name=nm, old_level=0, new_level=1)
            pots.append(p)
        data.potentials = pots
        return Universal650PriorityHandler(None, data)

    # 1. Exact live repro: wrong-stream pink cores at slots 0 & 2, preset pink core at slot 1
    handler = _make_handler(["飞火连携", "轮转不息", "绯红交错"])
    chosen = handler.choose_potential()
    assert chosen is not None
    assert chosen.index == 1
    assert chosen.name == "轮转不息"
    assert chosen.trekker.name == "枫"
    assert chosen.in_preset is True

    # Caching the chosen preset pink core must keep potentials_reliable=True
    handler.cache_potential_data(chosen)
    assert Universal650State.potentials_reliable is True
    assert State.owned_potentials.find("轮转不息", mode="EXACT", trekker_name="枫", core=True) is not None

    # 2. Owned preset pink core at slot 0 vs unowned preset pink core at slot 1 vs wrong-stream at slot 2
    handler2 = _make_handler(["轮转不息", "回旋激荡", "飞火连携"])
    chosen2 = handler2.choose_potential()
    assert chosen2 is not None
    assert chosen2.index == 1
    assert chosen2.name == "回旋激荡"
    assert chosen2.trekker.name == "枫"

    # 3. OCR truncated or noisy preset pink core at slot 2 still beats wrong-stream pink cores at slots 0 & 1
    State.reset()
    Universal650State.reset_session(decoded_preset=decoded, forbidden_names=set(), enable_ceiling_core=True)
    for noisy_name in ("转不息", "一轮转不息"):
        h_ocr = _make_handler(["飞火连携", "绯红交错", noisy_name])
        picked_ocr = h_ocr.choose_potential()
        assert picked_ocr is not None
        assert picked_ocr.index == 2
        assert picked_ocr.name == "轮转不息"
        assert picked_ocr.trekker.name == "枫"

    # 4. Direct CeilingLedger.classify_card & PotentialEngine.choose_on_screen must never score wrong-stream pink as "pink"
    ledger = build_ledger_from_runtime_state(coins=500, in_shop=False)
    r_bad, k_bad = ledger.classify_card("", "飞火连携", is_core_pink=True)
    assert r_bad is None and k_bad == "junk"
    r_ok, k_ok = ledger.classify_card("", "轮转不息", is_core_pink=True)
    assert r_ok is not None and r_ok.name == "枫" and k_ok == "pink"

    h_eng = _make_handler(["飞火连携", "轮转不息", "绯红交错"])
    offers = build_screen_offers(ledger, list(h_eng.data.potentials), is_core_screen=True)
    picked_off, score, reason = ledger.pot_engine.choose_on_screen(
        offers,
        source="default",
        can_refresh=False,
        refresh_cost=-1,
        coins_now=500,
    )
    assert picked_off is not None
    assert picked_off.index == 1
    assert picked_off.name == "轮转不息"
    assert picked_off.kind == "pink"
    assert score == 50.0
    assert reason == "粉核必拿"


def test_build_ledger_reads_owned_potentials_with_negative_trekker_index():
    """Live JSON-mode OwnedPotential objects carry Trekker(index=-1), whose __bool__ is False.

    Verify build_ledger_from_runtime_state still loads every owned regular potential so
    F5/F12/F19/F20 enhance_all() and 12F Pruner never see an empty inventory.
    """
    setup_standalone_paths(PROJECT_ROOT)
    import numpy as np

    from custom.climb_tower.auto_tower_ex.ceiling_core import (
        EconomyEngine,
        Pruner,
        build_ledger_from_runtime_state,
    )
    from custom.climb_tower.auto_tower_ex.preset import decode_share_code
    from custom.climb_tower.auto_tower_ex.state import Universal650State
    from custom.climb_tower.climb_tower_potential.context import Trekker
    from custom.climb_tower.climb_tower_potential.state import OwnedPotential, State

    fire_code = "AAAAcgAAAHkAAAB+MAbA7ADNsAMAAMwGGAGBtwAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAADFG44glEA="
    decoded = decode_share_code(fire_code, lang="cn")
    State.reset()
    Universal650State.reset_session(decoded_preset=decoded, forbidden_names=set(), enable_ceiling_core=True)
    Universal650State.shop_visits = 1

    # Exact live F5 inventory from u650_checkpoint.json with real Trekker(index=-1)
    live_rows = [
        ("轮转不息", 1, "枫", "core"),
        ("伏笔验证", 3, "紫槿", "common"),
        ("转幅提升", 3, "枫", "common"),
        ("幸运子弹", 3, "猫眼", "common"),
        ("魔刃溢出", 2, "枫", "common"),
        ("强敌断灭", 3, "猫眼", "common"),
    ]
    for nm, lv, tk_name, rar in live_rows:
        tk = Trekker(index=-1, image=np.array([]), name=tk_name, is_main=False)
        assert not bool(tk), "Sanity check: real Trekker(index=-1) must be falsy"
        State.owned_potentials.potentials.append(
            OwnedPotential(name=nm, level=lv, recommended_level=-1, trekker=tk, rarity=rar)
        )

    ledger = build_ledger_from_runtime_state(coins=658, in_shop=True, shop_type="regular", shop_refresh_remaining=0)
    assert ledger.pink_core_count == 1
    assert len(ledger.owned_levels) == 5
    assert ledger.owned_levels[("猫眼", "幸运子弹")] == 3
    assert ledger.owned_levels[("枫", "魔刃溢出")] == 2
    assert ledger.unmaxed_core_count == 5

    econ = EconomyEngine(ledger)
    assert econ.expected_enhance_value() > 1.0
    assert econ.should_buy_enhance_step(0, 658) is True
    assert econ.should_buy_enhance_step(60, 658) is True
    assert econ.should_buy_enhance_step(120, 598) is True

    _, _, metrics = Pruner(ledger).evaluate_12f(strictness=1.0, god_roll_mode=True)
    assert metrics["core_grabs"] == 1 + 3 + 3 + 3 + 2 + 3

    # Cold-start mid-tower resume (unreliable & empty tracked inventory) still allows free/cheap enhance
    State.reset()
    Universal650State.reset_session(decoded_preset=decoded, forbidden_names=set(), enable_ceiling_core=True)
    Universal650State.shop_visits = 1
    Universal650State.potentials_reliable = False
    cold_ledger = build_ledger_from_runtime_state(coins=500, in_shop=True, shop_type="regular", shop_refresh_remaining=0)
    cold_econ = EconomyEngine(cold_ledger)
    assert cold_econ.should_buy_enhance_step(0, 500) is True
    assert cold_econ.should_buy_enhance_step(60, 500) is True
    assert cold_econ.should_buy_enhance_step(180, 500) is True
    assert cold_econ.should_buy_enhance_step(260, 500) is False


def test_ceiling_event_parser_edge_cases():
    """Guard against subtle event consequence parsing traps across CN/EN OCR variants."""
    setup_standalone_paths(PROJECT_ROOT)
    from custom.climb_tower.auto_tower_ex.ceiling_core import (
        EconomyEngine,
        Pruner,
        build_ledger_from_runtime_state,
    )
    from custom.climb_tower.auto_tower_ex.preset import decode_share_code
    from custom.climb_tower.auto_tower_ex.state import Universal650State
    from custom.climb_tower.climb_tower_event.models import Choice
    from custom.climb_tower.climb_tower_potential.state import State

    fire_code = "AAAAcgAAAHkAAAB+MAbA7ADNsAMAAMwGGAGBtwADRDYAA0QNAANEAwAAAAAAAAAAAAAAAADFG44glEA="
    decoded = decode_share_code(fire_code, lang="cn")
    State.reset()
    Universal650State.reset_session(decoded_preset=decoded, forbidden_names=set(), enable_ceiling_core=True)
    Universal650State.shop_visits = 1
    Universal650State.note_counts = {
        "melody_of_ignis": 15,
        "melody_of_skill": 15,
        "melody_of_ultimate": 10,
        "melody_of_pummel": 10,
        "melody_of_luck": 10,
    }
    ledger = build_ledger_from_runtime_state(coins=1200, in_shop=False)
    econ = EconomyEngine(ledger)
    lam = ledger.lambda_coin

    # 1. Free 50% potential + 50% nothing happens must NEVER short-circuit to 0.0 (must beat +30 coins)
    v_gamble, ok_g = econ._score_single_event_consequence("50%概率获得1个潜能，50%概率无事发生", "赌", 1200, lam, 0.28)
    v_coin30, _ = econ._score_single_event_consequence("获得30", "拿币", 1200, lam, 0.28)
    assert ok_g is True and v_gamble > v_coin30 + 0.8
    picked = econ.evaluate_event_choices(
        [
            Choice(text="拿币", consequence="获得30"),
            Choice(text="赌潜能", consequence="50%概率获得1个潜能，50%概率无事发生"),
        ],
        1200,
    )
    assert picked is not None and picked.text == "赌潜能"

    # 2. HP-cost without comma (EN or CN OCR drop) must NOT misparse 50% HP as 50% probability
    v_cn_hp, _ = econ._score_single_event_consequence("消耗50%最大生命，获得1个随机稀有潜能", "A", 1200, lam, 0.28)
    v_cn_nocomma, _ = econ._score_single_event_consequence("消耗50%最大生命获得1个随机稀有潜能", "A", 1200, lam, 0.28)
    v_en_hp, _ = econ._score_single_event_consequence("Spend 50% Max HP to obtain 1 Rare Potential", "A", 1200, lam, 0.28)
    assert abs(v_cn_hp - v_cn_nocomma) < 1e-6
    assert abs(v_cn_hp - v_en_hp) < 1e-6

    # 3. Spend-notes without word "随机" must match _RE_SPEND_NOTES identically, not _RE_SPEND_COIN
    v_n10_full, _ = econ._score_single_event_consequence("消耗10个随机音符，获得1个稀有潜能", "A", 1200, lam, 0.28)
    v_n10_short, _ = econ._score_single_event_consequence("消耗10个音符，获得1个稀有潜能", "A", 1200, lam, 0.28)
    assert abs(v_n10_full - v_n10_short) < 1e-6
    v_n5_full, _ = econ._score_single_event_consequence("消耗5个随机音符，获得150", "A", 1200, lam, 0.28)
    v_n5_short, _ = econ._score_single_event_consequence("消耗5个音符，获得150", "A", 1200, lam, 0.28)
    assert abs(v_n5_full - v_n5_short) < 1e-6

    # 4. Coin-loss-on-miss branch must strictly reduce value vs zero-loss miss branch
    v_lose50, _ = econ._score_single_event_consequence("50%概率获得1个潜能，50%概率失去50辉光币", "A", 1200, lam, 0.28)
    assert v_lose50 < v_gamble - 0.1

    # 5. 12F Pruner must never false-abort when regular owned_levels is empty (even if pink_core_count > 0)
    State.reset()
    Universal650State.reset_session(decoded_preset=decoded, forbidden_names=set(), enable_ceiling_core=True)
    Universal650State.shop_visits = 2
    ledger_empty = build_ledger_from_runtime_state(coins=2300, in_shop=True, shop_type="regular")
    ledger_empty.pink_core_count = 4
    abort_flag, _, _ = Pruner(ledger_empty).evaluate_12f(strictness=1.0, god_roll_mode=True)
    assert abort_flag is False


def test_inspect_game_aspect_ratio_classification():
    """16:9 (including 1366x768) passes; 16:10, ultrawide, 4:3, and minimized are flagged."""
    from runtime.maa_engine import UNITY_16_9_LAUNCH_ARGS, inspect_game_aspect_ratio

    assert UNITY_16_9_LAUNCH_ARGS == "-screen-fullscreen 0 -screen-width 1280 -screen-height 720"

    for w, h in ((1280, 720), (1920, 1080), (2560, 1440), (1366, 768)):
        info = inspect_game_aspect_ratio(w, h)
        assert info["ok"] is True
        assert info["issue"] == ""
        assert info["ratio_label"] == "16:9"

    for w, h, expected_lbl in (
        (2560, 1600, "16:10"),
        (1920, 1200, "16:10"),
        (1280, 800, "16:10"),
        (2560, 1080, "21:9"),
        (1024, 768, "4:3"),
        (1440, 960, "3:2"),
    ):
        info = inspect_game_aspect_ratio(w, h)
        assert info["ok"] is False
        assert info["issue"] == "non_16_9"
        assert info["ratio_label"] == expected_lbl

    mini = inspect_game_aspect_ratio(0, 0)
    assert mini["ok"] is False
    assert mini["issue"] == "minimized"
    assert mini["ratio_label"] == "已最小化"


def test_admin_elevation_launch_spec_and_controller_helper(tmp_path: Path):
    """Win32 controller check & UAC elevation launch spec prefer SuperVita.exe and strip screenshot-dir."""
    from runtime.maa_engine import build_elevation_launch_spec, is_win32_controller

    assert is_win32_controller("win32_bg") is True
    assert is_win32_controller("win32_fg") is True
    assert is_win32_controller("adb") is False
    assert is_win32_controller("playcover") is False

    (tmp_path / "app.py").write_text("# stub\n", encoding="utf-8")

    # Source checkout without SuperVita.exe -> launches python/pythonw with app.py
    exe_src, params_src, cwd_src = build_elevation_launch_spec(
        tmp_path, argv=["--theme", "dark", "--screenshot-dir", "C:/tmp/shots"]
    )
    assert Path(cwd_src) == tmp_path.resolve()
    assert Path(exe_src).name.lower().startswith("python")
    assert "app.py" in params_src
    assert "--theme dark" in params_src
    assert "--screenshot-dir" not in params_src

    # Portable build with SuperVita.exe -> launches SuperVita.exe directly
    fake_exe = tmp_path / "SuperVita.exe"
    fake_exe.write_bytes(b"MZ")
    exe_bin, params_bin, cwd_bin = build_elevation_launch_spec(
        tmp_path, argv=["--page", "launch", "--screenshot-dir=C:/tmp/shots"]
    )
    assert Path(exe_bin) == fake_exe.resolve()
    assert Path(cwd_bin) == tmp_path.resolve()
    assert "--page launch" in params_bin
    assert "--screenshot-dir" not in params_bin


def test_three_tier_harmony_overrides_parsing_shop_pull_and_f20_dp(tmp_path: Path):
    """Verify 3-tier manual concerto overrides (default / boost=4 / suppress=-2) end-to-end."""
    setup_standalone_paths(PROJECT_ROOT)
    from custom.climb_tower.auto_tower_ex.ceiling_core import (
        EconomyEngine,
        _get_compiled_harmony_melody_rows,
        build_ledger_from_runtime_state,
    )
    from custom.climb_tower.auto_tower_ex.discs import (
        HARMONY_WEIGHT_BOOST,
        HARMONY_WEIGHT_SUPPRESS,
        apply_harmony_overrides,
        format_harmony_overrides_text,
        parse_harmony_overrides,
    )
    from custom.climb_tower.auto_tower_ex.preset import decode_share_code
    from custom.climb_tower.auto_tower_ex.state import Universal650State
    from custom.climb_tower.climb_tower_potential.state import State
    from runtime.maa_engine import RunConfig, build_pipeline_override
    from sim.adapter import PolicyOverrides, ProductionPolicyAdapter
    from sim.data_loader import BENCHMARK_PRESETS, load_team_from_share_code

    # 1. Text & dict parser + punctuation normalization round-trip
    parsed = parse_harmony_overrides("+红枫漫舞, -开始「对话」; 优雅舞姿:boost, 只开1级：鬼魅香氛")
    assert parsed == {
        "红枫漫舞": "boost",
        "开始「对话」": "suppress",
        "优雅舞姿": "boost",
        "鬼魅香氛": "suppress",
    }
    formatted = format_harmony_overrides_text(parsed)
    assert parse_harmony_overrides(formatted) == parsed

    # 2. Concerto-level override takes precedence over parent Main Disc override
    fire_code = str(BENCHMARK_PRESETS["balanced_444"]["code"])
    decoded_59b = decode_share_code(fire_code, lang="cn")
    State.reset()
    Universal650State.reset_session(
        decoded_preset=decoded_59b,
        forbidden_names=set(),
        enable_ceiling_core=True,
        harmony_overrides={
            "猫之珍藏": "boost",   # Parent disc #2 (covers 喵神诅咒 & 灭世烈焰)
            "灭世烈焰": "suppress",  # Specific concerto inside disc #2 -> overrides to -2
        },
    )
    assert len(Universal650State.harmonies_spec) == 6
    names_59b = [nm for nm, _ in Universal650State.harmonies_spec]
    p_idx = names_59b.index("灭世烈焰")
    m_idx = names_59b.index("喵神诅咒")
    assert Universal650State.harmony_weights[m_idx] == HARMONY_WEIGHT_BOOST
    assert Universal650State.harmony_weights[p_idx] == HARMONY_WEIGHT_SUPPRESS

    # 3. 27B discless ShareCode applies overrides automatically when discs are discovered later + checkpoint update
    light_code = str(BENCHMARK_PRESETS["light_721"]["code"])
    decoded_27b = decode_share_code(light_code, lang="cn")
    cp_log = tmp_path / "record.txt"
    Universal650State.reset_session(
        decoded_preset=decoded_27b,
        forbidden_names=set(),
        log_file_path=str(cp_log),
        harmony_overrides="+开拓明日, -开始对话",
    )
    assert Universal650State.concertos_discovered is False
    light_team = load_team_from_share_code(light_code, lang="cn")
    Universal650State.set_discovered_concertos(
        list(light_team.main_disc_names),
        light_team.harmonies_spec,
        disc_ids=light_team.main_disc_ids,
    )
    light_h_names = [nm for nm, _ in Universal650State.harmonies_spec]
    assert Universal650State.harmony_weights[light_h_names.index("开拓明日")] == HARMONY_WEIGHT_BOOST
    assert Universal650State.harmony_weights[light_h_names.index("开始「对话」")] == HARMONY_WEIGHT_SUPPRESS
    assert Universal650State.save_checkpoint() is True

    # Resume checkpoint after user flips override mid-run -> keeps run progress AND recomputes new weights
    Universal650State.reset_session(
        decoded_preset=decoded_27b,
        forbidden_names=set(),
        log_file_path=str(cp_log),
        harmony_overrides={"开始「对话」": "boost"},
    )
    assert Universal650State.try_restore_checkpoint() is True
    assert Universal650State.harmony_weights[light_h_names.index("开始「对话」")] == HARMONY_WEIGHT_BOOST
    assert Universal650State.harmony_weights[light_h_names.index("开拓明日")] != HARMONY_WEIGHT_BOOST

    # 4. Compiled F1-F19 rows: suppress (-2) compiles ONLY Lv.1 (zero Lv.2..5 pull), boost (4) > tier 3
    synthetic_spec = [
        (
            "协奏甲",
            [(1, {"melody_of_skill": 10}), (2, {"melody_of_skill": 25}), (3, {"melody_of_skill": 40})],
        ),
        (
            "协奏乙",
            [(1, {"melody_of_luck": 10}), (2, {"melody_of_luck": 25}), (3, {"melody_of_luck": 40})],
        ),
    ]
    rows_suppressed = _get_compiled_harmony_melody_rows(synthetic_spec, [-2, 3], [3, 3])
    assert len(rows_suppressed["melody_of_skill"]) == 1
    assert rows_suppressed["melody_of_skill"][0][2] == 10.0  # Exclusive melody: only Lv.1 threshold (10) exists!
    assert len(rows_suppressed["melody_of_luck"]) == 3

    # Shared-melody protection (Mode A): when suppressed concerto shares melody_of_lux with active concerto,
    # exclusive melody_of_ultimate is cut to Lv.1-only, while shared melody_of_lux keeps full Lv.1..3 base pull!
    shared_spec = [
        (
            "降权协奏",
            [
                (1, {"melody_of_lux": 10, "melody_of_ultimate": 10}),
                (2, {"melody_of_lux": 25, "melody_of_ultimate": 25}),
                (3, {"melody_of_lux": 40, "melody_of_ultimate": 40}),
            ],
        ),
        (
            "主力协奏",
            [
                (1, {"melody_of_lux": 10, "melody_of_skill": 10}),
                (2, {"melody_of_lux": 25, "melody_of_skill": 25}),
                (3, {"melody_of_lux": 40, "melody_of_skill": 40}),
            ],
        ),
    ]
    rows_shared = _get_compiled_harmony_melody_rows(shared_spec, [-2, 4], [3, 3])
    assert len(rows_shared["melody_of_ultimate"]) == 1  # Exclusive waste note cut above Lv.1!
    assert len(rows_shared["melody_of_lux"]) == 6       # Shared main note keeps all 3+3 rows!
    assert len(rows_shared["melody_of_skill"]) == 3

    # F1-F19 marginal note value: already at 12 notes (Lv.1 unlocked), suppressed concerto gets 0 threshold pull
    Universal650State.set_discovered_concertos(["测试秘纹"], synthetic_spec, harmony_weights=[-2, 3])
    Universal650State.shop_visits = 2
    Universal650State.note_counts = {"melody_of_skill": 15, "melody_of_luck": 15}
    ledger_sup = build_ledger_from_runtime_state(coins=1000, in_shop=True, shop_type="regular")
    econ_sup = EconomyEngine(ledger_sup)
    v_sup_pack = econ_sup.note_pack_value("melody_of_skill", 5)
    v_t3_pack = econ_sup.note_pack_value("melody_of_luck", 5)

    Universal650State.set_discovered_concertos(["测试秘纹"], synthetic_spec, harmony_weights=[3, 4])
    ledger_bst = build_ledger_from_runtime_state(coins=1000, in_shop=True, shop_type="regular")
    econ_bst = EconomyEngine(ledger_bst)
    v_t3_pack_b = econ_bst.note_pack_value("melody_of_skill", 5)
    v_bst_pack = econ_bst.note_pack_value("melody_of_luck", 5)
    assert v_bst_pack > v_t3_pack_b > v_sup_pack + 0.15

    # 5. F20 15-note 万籁之音 DP: boost (4) beats normal limited (3); activity (1) beats Lv.2+ on suppress (-2)
    stock_tie = {"melody_of_skill": 25, "melody_of_luck": 25, "melody_of_stamina": 15}
    _plan_b, _, lvs_boost_b = EconomyEngine.plan_ceiling_note_edit(
        stock_tie, synthetic_spec, harmony_weights=[3, 4], base_score_no_h=9200
    )
    assert lvs_boost_b == (2, 3)

    _plan_s, _, lvs_sup_a = EconomyEngine.plan_ceiling_note_edit(
        {"melody_of_skill": 10, "melody_of_luck": 10, "melody_of_stamina": 15},
        synthetic_spec,
        harmony_weights=[-2, 1],
        base_score_no_h=9200,
    )
    assert lvs_sup_a == (1, 2)

    # 6. RunConfig -> pipeline_override & Simulator PolicyOverrides propagation
    cfg = RunConfig(preset_code=fire_code, harmony_overrides={"红枫漫舞": "boost", "灭世烈焰": "suppress"})
    po = build_pipeline_override(cfg, PROJECT_ROOT)
    assert po["星塔_入口_agent"]["attach"]["harmony_overrides"] == {
        "红枫漫舞": "boost",
        "灭世烈焰": "suppress",
    }

    fire_team = load_team_from_share_code(fire_code, lang="cn")
    adapter = ProductionPolicyAdapter()
    ov = PolicyOverrides().with_updates(harmony_overrides={"红枫漫舞": "boost", "灭世烈焰": "suppress"})
    with adapter.simulation_scope():
        adapter.start_run(fire_team, ov, dict(fire_team.starting_notes), ocr_seed=1)
        sim_names = [nm for nm, _ in adapter.u650_state.harmonies_spec]
        assert adapter.u650_state.harmony_weights[sim_names.index("红枫漫舞")] == HARMONY_WEIGHT_BOOST
        assert adapter.u650_state.harmony_weights[sim_names.index("灭世烈焰")] == HARMONY_WEIGHT_SUPPRESS
        assert apply_harmony_overrides(fire_team.harmonies_spec, list(fire_team.harmony_weights), {}) == list(
            fire_team.harmony_weights
        )


def test_harmony_overrides_edge_cases_delimiters_alignment_checkpoint_and_lru(tmp_path: Path):
    """Regression coverage for comma/star names, unknown disc_id alignment, checkpoint base_weights, and LRU key."""
    setup_standalone_paths(PROJECT_ROOT)
    from custom.climb_tower.auto_tower_ex.ceiling_core import CeilingLedger, _LAMBDA_COIN_LRU
    from custom.climb_tower.auto_tower_ex.discs import (
        HARMONY_WEIGHT_BOOST,
        HARMONY_WEIGHT_SUPPRESS,
        _build_harmonies_spec_from_disc_ids,
        _infer_harmony_weights,
        apply_harmony_overrides,
        format_harmony_overrides_text,
        parse_harmony_overrides,
    )
    from custom.climb_tower.auto_tower_ex.state import Universal650State
    from gui.settings_store import format_harmony_overrides, sanitize_harmony_overrides
    from sim.data_loader import BENCHMARK_PRESETS, load_team_from_share_code

    # 1. Official names with embedded commas & leading stars must parse and match cleanly
    d_wind, h_wind = _build_harmonies_spec_from_disc_ids([214059, 214007, 214062], lang="cn")
    bw_wind = _infer_harmony_weights(d_wind, h_wind, disc_ids=[214059, 214007, 214062])
    ov_str = "+飞吧，笼中鸟, -午夜，堕天使, 美好，尽在昨日:suppress"
    parsed_w = parse_harmony_overrides(ov_str)
    assert parsed_w == {
        "飞吧，笼中鸟": "boost",
        "午夜，堕天使": "suppress",
        "美好，尽在昨日": "suppress",
    }
    assert sanitize_harmony_overrides(format_harmony_overrides(parsed_w)) == parsed_w
    applied_w = apply_harmony_overrides(h_wind, bw_wind, ov_str, disc_names=d_wind, disc_ids=[214059, 214007, 214062])
    assert applied_w == [
        HARMONY_WEIGHT_BOOST,
        HARMONY_WEIGHT_BOOST,
        HARMONY_WEIGHT_SUPPRESS,
        HARMONY_WEIGHT_SUPPRESS,
        HARMONY_WEIGHT_SUPPRESS,
        HARMONY_WEIGHT_SUPPRESS,
    ]

    # Leading-star 4-star disc names (dict, prefixed text, and colon syntax)
    d_star, h_star = _build_harmonies_spec_from_disc_ids([213005, 213017, 214053], lang="cn")
    bw_star = _infer_harmony_weights(d_star, h_star, disc_ids=[213005, 213017, 214053])
    for raw_star in (
        {"★~嘭嘭少女~★": "suppress", "★~转转人生~★": "boost"},
        "-★~嘭嘭少女~★, +★~转转人生~★",
        "★~嘭嘭少女~★:suppress, ★~转转人生~★:boost",
    ):
        ap_star = apply_harmony_overrides(h_star, bw_star, raw_star, disc_names=d_star, disc_ids=[213005, 213017, 214053])
        assert ap_star[0] == HARMONY_WEIGHT_SUPPRESS
        assert ap_star[1] == HARMONY_WEIGHT_BOOST

    # KR comma-containing concerto name survives format -> sanitize roundtrip cleanly
    d_kr, h_kr = _build_harmonies_spec_from_disc_ids([214072, 214073, 214063], lang="kr")
    kr_c0, kr_c1 = h_kr[0][0], h_kr[1][0]
    kr_fmt = format_harmony_overrides_text({kr_c0: "boost", kr_c1: "suppress"})
    kr_reparsed = sanitize_harmony_overrides(kr_fmt)
    assert kr_reparsed == {kr_c0: "boost", kr_c1: "suppress"}

    # 2. Unknown disc_id in slot 0 keeps slots 1 and 2 aligned (no left-shift)
    d_ok, h_ok = _build_harmonies_spec_from_disc_ids([214054, 214053, 214041], lang="cn")
    bw_al = _infer_harmony_weights(["未知秘纹", d_ok[1], d_ok[2]], h_ok, disc_ids=[999999, 214053, 214041])
    assert bw_al[:2] == [1, 1]
    assert bw_al[2:4] == _infer_harmony_weights([d_ok[1]], h_ok[2:4], disc_ids=[214053])
    assert bw_al[4:6] == _infer_harmony_weights([d_ok[2]], h_ok[4:6], disc_ids=[214041])
    ap_al = apply_harmony_overrides(
        h_ok,
        [1, 1, 3, 3, 2, 2],
        {d_ok[2]: "boost"},
        disc_names=["未知秘纹", d_ok[1], d_ok[2]],
        disc_ids=[999999, 214053, 214041],
    )
    assert ap_al == [1, 1, 3, 3, HARMONY_WEIGHT_BOOST, HARMONY_WEIGHT_BOOST]

    # 3. Checkpoint restore preserves saved base_harmony_weights even when disc 0 is unrecognized & suppressed
    fire_team = load_team_from_share_code(BENCHMARK_PRESETS["balanced_444"]["code"], lang="cn")
    cp_log = tmp_path / "cp_bw.txt"
    Universal650State.reset_session(
        decoded_preset=fire_team.decoded_preset,
        forbidden_names=set(),
        log_file_path=str(cp_log),
        harmony_overrides={"红枫漫舞": "suppress"},
    )
    Universal650State.set_discovered_concertos(
        ["未知秘纹", fire_team.main_disc_names[1], fire_team.main_disc_names[2]],
        fire_team.harmonies_spec,
        harmony_weights=[-2, 3, 3, 3, 2, 2],
        base_harmony_weights=[3, 3, 3, 3, 2, 2],
    )
    assert Universal650State.save_checkpoint() is True

    Universal650State.concertos_discovered = False
    Universal650State.harmonies_spec = []
    Universal650State.base_harmony_weights = []
    Universal650State.harmony_weights = []
    assert Universal650State.try_restore_checkpoint() is True
    assert Universal650State.base_harmony_weights == [3, 3, 3, 3, 2, 2]
    assert Universal650State.harmony_weights == [-2, 3, 3, 3, 2, 2]

    # 4. _LAMBDA_COIN_LRU cache key includes base_harmony_weights (no cross-tier collision)
    full_owned = {(t.name, nm): 6 for t in fire_team.trekkers for nm in t.lv6_cores}
    _LAMBDA_COIN_LRU.clear()
    l_hi = CeilingLedger(
        decoded_preset=fire_team.decoded_preset,
        forbidden_names=set(),
        harmonies_spec=fire_team.harmonies_spec,
        harmony_weights=[-2, -2, 3, 3, 3, 3],
        base_harmony_weights=[3, 3, 3, 3, 3, 3],
        master_note=fire_team.master_melody,
        core_note_ids=list(fire_team.core_note_ids),
        core_note_freq=dict(fire_team.core_note_freq),
        owned_levels=full_owned,
        pink_core_count=6,
        note_counts={m: 20 for m in fire_team.core_note_ids},
        coins=100,
        shop_visits=3,
        in_shop=True,
        shop_type="regular",
        shop_refresh_remaining=1,
        plus3_used=4,
        plus3_reliable=True,
        enhance_plus2_used=3,
        enhance_streak_f=0,
        obs_p=False,
        obs_q=False,
    )
    lam_hi = l_hi.lambda_coin
    l_lo = CeilingLedger(
        decoded_preset=fire_team.decoded_preset,
        forbidden_names=set(),
        harmonies_spec=fire_team.harmonies_spec,
        harmony_weights=[-2, -2, 3, 3, 3, 3],
        base_harmony_weights=[0, 0, 3, 3, 3, 3],
        master_note=fire_team.master_melody,
        core_note_ids=list(fire_team.core_note_ids),
        core_note_freq=dict(fire_team.core_note_freq),
        owned_levels=full_owned,
        pink_core_count=6,
        note_counts={m: 20 for m in fire_team.core_note_ids},
        coins=100,
        shop_visits=3,
        in_shop=True,
        shop_type="regular",
        shop_refresh_remaining=1,
        plus3_used=4,
        plus3_reliable=True,
        enhance_plus2_used=3,
        enhance_streak_f=0,
        obs_p=False,
        obs_q=False,
    )
    lam_lo_cached = l_lo.lambda_coin
    _LAMBDA_COIN_LRU.clear()
    lam_lo_fresh = l_lo._compute_coin_shadow_price()
    assert abs(lam_lo_cached - lam_lo_fresh) < 1e-9
    assert abs(lam_hi - lam_lo_fresh) > 1e-5


def test_share_code_with_concerto_note_targets_preserves_heart_marks():
    """ShareCodes with N>=1 preset concerto note targets (e.g. 74B) shift 0xC5 by 5*N and must decode ♥ marks."""
    setup_standalone_paths(PROJECT_ROOT)
    from custom.climb_tower.auto_tower_ex.preset import decode_share_code
    from sim.data_loader import encode_share_code

    # Real 74-byte ShareCode exported with 3 note targets (强攻45 / 技巧45 / 水45) + ♥ on 晶霜结界 (Lv.1) & T0 Lv.6s
    real_74b = "AAAAfQAAAKAAAABrMDAYGYBdhsAABsGGGGAAtwADRAoAA0QnAANELgADRCgAA0QFAANEDwMAAV+bLQABX6AtAAFfoi3FJUyAQAA="
    dec = decode_share_code(real_74b, lang="cn")
    assert dec["preset_note_targets"] == {
        "melody_of_pummel": 45,
        "melody_of_skill": 45,
        "melody_of_aqua": 45,
    }
    assert dec["has_lv6_tier_split"] is True

    t0, t1, t2 = dec["trekkers"]
    assert t0["name"] == "苍兰"
    assert t0["lv1_must_have"] == ["晶霜结界"]
    assert t0["optionals"] == [("针锋相对", 4)]
    assert t0["lv6_t0"] == ["灵魂萃取", "乘胜追击", "冰蚀漩涡"]
    assert t1["lv6_t0"] == ["劝诫依旧", "海风低徊", "异色水泡"]
    assert t1["lv6_t1"] == ["巨浪吞城", "海风执纪"]
    assert t2["lv6_t0"] == ["强光致盲"]
    assert t2["lv6_t1"] == ["绝妙接力", "护卫决心", "奇招馈能"]

    # Synthetic 79-byte ShareCode with 4 note targets round-trips heart marks identically
    syn_79b = encode_share_code(
        [125, 160, 107],
        [
            ([0, 1], [0, 0, 6, 0, 0, 6, 0, 1, 4, 6, 0, 0]),
            ([0, 1], [6, 6, 0, 6, 6, 0, 0, 0, 0, 0, 0, 6]),
            ([0, 1], [0, 6, 0, 6, 0, 6, 0, 6, 0, 0, 0, 0]),
        ],
        main_disc_ids=[214026, 214055, 214062],
        assist_disc_ids=[214056, 214021, 214031],
        note_targets=[(90011, 45), (90016, 45), (90018, 45), (90012, 30)],
        heart_marks=[[2, 5, 7, 9], [0, 1, 4], [1]],
    )
    dec_syn = decode_share_code(syn_79b, lang="cn")
    assert dec_syn["trekkers"][0]["lv1_must_have"] == ["晶霜结界"]
    assert dec_syn["preset_note_targets"]["melody_of_luck"] == 30


def test_settlement_quality_topk_arena_and_safety_valve():
    """Verify universal post-edit quality scorer, JP locked_active safety, Top-K arena, and anti-false-delete valve."""
    setup_standalone_paths(PROJECT_ROOT)
    import numpy as np

    from custom.climb_tower.auto_tower_ex.ceiling_core import evaluate_completed_record_quality
    from custom.climb_tower.auto_tower_ex.preset import decode_share_code, lang_ocr
    from custom.climb_tower.auto_tower_ex.state import Universal650State
    from custom.climb_tower.climb_tower_potential.context import Trekker
    from custom.climb_tower.climb_tower_potential.state import OwnedPotential
    from runtime.maa_engine import RunConfig, build_pipeline_override
    from sim.data_loader import BENCHMARK_PRESETS

    # 1. All 3 switches default OFF in RunConfig & propagate through build_pipeline_override
    cfg_default = RunConfig(preset_code=str(BENCHMARK_PRESETS["balanced_444"]["code"]))
    assert cfg_default.enable_auto_decompose is False
    assert cfg_default.keep_top_k == 5
    assert cfg_default.enable_auto_favorite is False
    assert cfg_default.enable_auto_unlock_ordinary is False
    ov_default = build_pipeline_override(cfg_default, PROJECT_ROOT)
    att_default = ov_default["星塔_入口_agent"]["attach"]
    assert att_default["enable_auto_decompose"] is False
    assert att_default["keep_top_k"] == 5
    assert att_default["enable_auto_favorite"] is False
    assert att_default["enable_auto_unlock_ordinary"] is False

    # 2. 5-language strict locked_active regex: JP matches ロック済 only, NEVER unlocked ロック
    import re

    jp_pats = lang_ocr("locked_active", "jp")
    assert any(re.search(p, "ロック済") for p in jp_pats)
    assert not any(re.search(p, "ロック") for p in jp_pats)
    for lg, sample in (("cn", "已锁定"), ("tw", "已鎖定"), ("en", "Locked"), ("kr", "잠김")):
        assert any(re.search(p, sample) for p in lang_ocr("locked_active", lg))

    # 3. Evaluate completed record hierarchy on 74B 3-note-target preset (has T0, Lv.1+♥, optional, 3 discs)
    real_74b = "AAAAfQAAAKAAAABrMDAYGYBdhsAABsGGGGAAtwADRAoAA0QnAANELgADRCgAA0QFAANEDwMAAV+bLQABX6AtAAFfoi3FJUyAQAA="
    dec = decode_share_code(real_74b, lang="cn")
    Universal650State.reset_session(
        decoded_preset=dec,
        forbidden_names=set(),
        enable_auto_decompose=True,
        keep_top_k=3,
        enable_auto_favorite=True,
        enable_auto_unlock_ordinary=True,
    )

    def _make_pots(*, core_lv: int = 6, opt_lv: int = 0, drop_pink: bool = False, drop_lv6_card: bool = False):
        pots = []
        for idx, t in enumerate(dec["trekkers"]):
            tk = Trekker(index=idx, image=np.array([]), name=t["name"], is_main=(idx == 0))
            pinks = list(t["pink_cores"])
            if drop_pink and idx == 0 and pinks:
                pinks = pinks[1:]
            for p_nm in pinks:
                pots.append(OwnedPotential(name=p_nm, level=1, recommended_level=-1, trekker=tk, rarity="core"))
            for c_i, c_nm in enumerate(t["lv6_cores"]):
                if drop_lv6_card and idx == 2 and c_i == 0:
                    continue
                pots.append(OwnedPotential(name=c_nm, level=core_lv, recommended_level=6, trekker=tk, rarity="common"))
            for m_nm in t["lv1_must_have"]:
                pots.append(OwnedPotential(name=m_nm, level=1, recommended_level=1, trekker=tk, rarity="common"))
            for o_nm, o_mark in t["optionals"]:
                if opt_lv > 0:
                    pots.append(OwnedPotential(name=o_nm, level=opt_lv, recommended_level=o_mark, trekker=tk, rarity="common"))
        return pots

    base_notes = {m: 45 for m in Universal650State.core_note_ids}
    base_notes["melody_of_stamina"] = 15

    q_god = evaluate_completed_record_quality(
        decoded_preset=dec,
        forbidden_names=set(),
        harmonies_spec=Universal650State.harmonies_spec,
        harmony_weights=Universal650State.harmony_weights,
        base_harmony_weights=Universal650State.base_harmony_weights,
        master_note=Universal650State.master_note,
        core_note_ids=Universal650State.core_note_ids,
        core_note_freq=Universal650State.core_note_freq,
        owned_potentials=_make_pots(core_lv=6, opt_lv=5),
        note_counts={m: 65 for m in Universal650State.core_note_ids},
        panel_score=9820,
        rec_level=33,
        potentials_reliable=True,
        resumed_without_checkpoint=False,
        settlement_notes_read=True,
    )
    q_std = evaluate_completed_record_quality(
        decoded_preset=dec,
        forbidden_names=set(),
        harmonies_spec=Universal650State.harmonies_spec,
        harmony_weights=Universal650State.harmony_weights,
        base_harmony_weights=Universal650State.base_harmony_weights,
        master_note=Universal650State.master_note,
        core_note_ids=Universal650State.core_note_ids,
        core_note_freq=Universal650State.core_note_freq,
        owned_potentials=_make_pots(core_lv=6, opt_lv=0),
        note_counts=base_notes,
        panel_score=9120,
        rec_level=31,
        potentials_reliable=True,
        resumed_without_checkpoint=False,
        settlement_notes_read=True,
    )
    q_low_spec = evaluate_completed_record_quality(
        decoded_preset=dec,
        forbidden_names=set(),
        harmonies_spec=Universal650State.harmonies_spec,
        harmony_weights=Universal650State.harmony_weights,
        base_harmony_weights=Universal650State.base_harmony_weights,
        master_note=Universal650State.master_note,
        core_note_ids=Universal650State.core_note_ids,
        core_note_freq=Universal650State.core_note_freq,
        owned_potentials=_make_pots(core_lv=5, opt_lv=3),  # 12 cores at Lv.5 (-12) + 2 movable donor pts -> post-edit gap 10
        note_counts={m: 32 for m in Universal650State.core_note_ids},
        panel_score=8420,
        rec_level=29,
        potentials_reliable=True,
        resumed_without_checkpoint=False,
        settlement_notes_read=True,
    )
    q_unopened = evaluate_completed_record_quality(
        decoded_preset=dec,
        forbidden_names=set(),
        harmonies_spec=Universal650State.harmonies_spec,
        harmony_weights=Universal650State.harmony_weights,
        base_harmony_weights=Universal650State.base_harmony_weights,
        master_note=Universal650State.master_note,
        core_note_ids=Universal650State.core_note_ids,
        core_note_freq=Universal650State.core_note_freq,
        owned_potentials=_make_pots(core_lv=5, opt_lv=0, drop_lv6_card=True),
        note_counts={m: 32 for m in Universal650State.core_note_ids},
        panel_score=8420,
        rec_level=29,
        potentials_reliable=True,
        resumed_without_checkpoint=False,
        settlement_notes_read=True,
    )
    q_missing_pink = evaluate_completed_record_quality(
        decoded_preset=dec,
        forbidden_names=set(),
        harmonies_spec=Universal650State.harmonies_spec,
        harmony_weights=Universal650State.harmony_weights,
        base_harmony_weights=Universal650State.base_harmony_weights,
        master_note=Universal650State.master_note,
        core_note_ids=Universal650State.core_note_ids,
        core_note_freq=Universal650State.core_note_freq,
        owned_potentials=_make_pots(core_lv=6, opt_lv=0, drop_pink=True),
        note_counts=base_notes,
        panel_score=9050,
        rec_level=31,
        potentials_reliable=True,
        resumed_without_checkpoint=False,
        settlement_notes_read=True,
    )

    assert q_god["reliable_for_cull"] is True
    assert len(q_god["per_trekker_grabs"]) == 3
    assert sum(q_god["per_trekker_grabs"]) == q_god["total_grabs"]
    assert q_god["post_edit_core_gap"] == 0 and q_god["retained_opt_levels"] == 5
    assert q_low_spec["pot_edit_moved"] == 2 and q_low_spec["post_edit_core_gap"] == 10
    assert q_missing_pink["missing_pinks"] == 1
    assert (
        q_god["post_edit_utility"]
        > q_std["post_edit_utility"]
        > q_low_spec["post_edit_utility"]
        > q_unopened["post_edit_utility"]
        > q_missing_pink["post_edit_utility"]
    )

    # 4. Anti-false-delete reliability checks
    q_unreliable_ocr = evaluate_completed_record_quality(
        decoded_preset=dec,
        forbidden_names=set(),
        harmonies_spec=Universal650State.harmonies_spec,
        harmony_weights=Universal650State.harmony_weights,
        master_note=Universal650State.master_note,
        core_note_ids=Universal650State.core_note_ids,
        owned_potentials=_make_pots(core_lv=5, opt_lv=0, drop_lv6_card=True),
        note_counts=base_notes,
        panel_score=None,
        rec_level=-1,
        potentials_reliable=True,
        settlement_notes_read=True,
    )
    assert q_unreliable_ocr["reliable_for_cull"] is False
    d_unrel = Universal650State.decide_settlement_action(q_unreliable_ocr)
    assert d_unrel["action"] == "keep"
    assert d_unrel["should_favorite"] is False
    assert d_unrel["should_unlock"] is False
    Universal650State.commit_kept_settlement(q_unreliable_ocr)
    assert Universal650State.session_kept_utilities == []

    # 5. Sliding Top-K=3 Arena across low-spec -> mid -> god-roll progression
    # Run 1 (low-spec): unconditionally kept as #1 & favorited!
    d1 = Universal650State.decide_settlement_action(q_low_spec)
    assert d1["action"] == "keep" and d1["is_new_best"] is True
    assert d1["should_favorite"] is True and d1["should_unlock"] is False
    Universal650State.commit_kept_settlement(q_low_spec)

    # Run 2 (even weaker unopened-core run): STILL kept because n_kept=1 < K=3! Unlocked as non-#1!
    d2 = Universal650State.decide_settlement_action(q_unopened)
    assert d2["action"] == "keep" and d2["is_new_best"] is False
    assert d2["should_favorite"] is False and d2["should_unlock"] is True
    Universal650State.commit_kept_settlement(q_unopened)

    # Missing-pink run: physically impossible in a clean 20F run -> treated as tracking/OCR anomaly,
    # NEVER auto-decomposed, NEVER auto-unlocked, and NEVER inserted into Top-K arena!
    assert q_missing_pink["reliable_for_cull"] is False
    d_pink = Universal650State.decide_settlement_action(q_missing_pink)
    assert d_pink["action"] == "keep"
    assert d_pink["should_favorite"] is False
    assert d_pink["should_unlock"] is False
    assert "漏记粉核" in d_pink["reason"]
    Universal650State.commit_kept_settlement(q_missing_pink)
    assert len(Universal650State.session_kept_utilities) == 2

    # Run 3 (god-roll): kept as new #1 & favorited! Arena now has 3 items [god, low_spec, unopened]
    d3 = Universal650State.decide_settlement_action(q_god)
    assert d3["action"] == "keep" and d3["is_new_best"] is True
    assert d3["should_favorite"] is True and d3["should_unlock"] is False
    Universal650State.commit_kept_settlement(q_god)
    assert len(Universal650State.session_kept_utilities) == 3

    # Run 4 (ties or loses to 3rd-place unopened): decomposed!
    d4 = Universal650State.decide_settlement_action(q_unopened)
    assert d4["action"] == "decompose"

    # Run 5 (standard full-core: beats 3rd-place unopened, below #1 god-roll): kept & unlocked, raises floor!
    d5 = Universal650State.decide_settlement_action(q_std)
    assert d5["action"] == "keep" and d5["is_new_best"] is False
    assert d5["should_favorite"] is False and d5["should_unlock"] is True
    Universal650State.commit_kept_settlement(q_std)
    assert Universal650State.session_kept_utilities[-1] == q_low_spec["post_edit_utility"]


def test_settlement_auto_decompose_skips_save_node_and_decrements_loop_count(
    tmp_path: Path, monkeypatch
):
    """Auto-decomposed F20 run must route directly to u650_loop and decrement loop_count normally."""
    setup_standalone_paths(PROJECT_ROOT)
    from types import SimpleNamespace

    import numpy as np

    from custom.climb_tower.auto_tower_ex import abort as abort_mod
    from custom.climb_tower.auto_tower_ex import settlement as settle_mod
    from custom.climb_tower.auto_tower_ex.abort import Universal650LoopAction
    from custom.climb_tower.auto_tower_ex.preset import decode_share_code
    from custom.climb_tower.auto_tower_ex.settlement import Universal650RecordLogAction
    from custom.climb_tower.auto_tower_ex.state import Universal650State
    from custom.climb_tower.climb_tower_potential.context import Trekker
    from custom.climb_tower.climb_tower_potential.state import OwnedPotential, State
    from sim.data_loader import BENCHMARK_PRESETS

    fire_code = str(BENCHMARK_PRESETS["balanced_444"]["code"])
    dec = decode_share_code(fire_code, lang="cn")
    log_file = tmp_path / "records.txt"

    State.reset()
    Universal650State.reset_session(
        decoded_preset=dec,
        forbidden_names=set(),
        log_file_path=str(log_file),
        enable_auto_decompose=True,
        keep_top_k=2,
        enable_auto_favorite=True,
        enable_auto_unlock_ordinary=True,
    )
    # Pre-seed Top-2 arena with higher utilities so this run triggers auto-decompose
    Universal650State.session_kept_utilities = [115.0, 112.0]
    Universal650State.session_best_utility = 115.0

    for idx, t in enumerate(dec["trekkers"]):
        tk = Trekker(index=idx, image=np.array([]), name=t["name"], is_main=(idx == 0))
        for p_nm in t["pink_cores"]:
            State.owned_potentials.potentials.append(
                OwnedPotential(name=p_nm, level=1, recommended_level=-1, trekker=tk, rarity="core")
            )
        for c_nm in t["lv6_cores"]:
            State.owned_potentials.potentials.append(
                OwnedPotential(name=c_nm, level=5, recommended_level=6, trekker=tk, rarity="common")
            )

    class _FakeContext:
        def __init__(self) -> None:
            self.tasker = SimpleNamespace(stopping=False)
            self.nodes: dict[str, dict] = {
                "星塔_循环用节点_agent": {
                    "attach": {
                        "loop_count": 3,
                        "min_record_level": 0,
                        "min_potential_count": 0,
                        "record_level": 0,
                        "potential_count": 0,
                    }
                }
            }
            self.overrides: list[dict] = []

        def get_node_data(self, name: str) -> dict:
            return self.nodes.get(name, {})

        def override_pipeline(self, data: dict) -> None:
            self.overrides.append(data)
            for k, v in data.items():
                cur = self.nodes.setdefault(k, {})
                for sk, sv in v.items():
                    if sk == "attach" and isinstance(cur.get("attach"), dict):
                        cur["attach"] = {**cur["attach"], **sv}
                    else:
                        cur[sk] = sv

        def run_recognition(self, node_name: str, image, override=None):
            return SimpleNamespace(hit=False, best_result=None, filtered_results=[])

    fake_ctx = _FakeContext()
    dummy_img = np.zeros((720, 1280, 3), dtype=np.uint8)
    fake_notes = {m: 42 for m in Universal650State.core_note_ids}

    monkeypatch.setattr(settle_mod, "capture", lambda _ctx: dummy_img)
    monkeypatch.setattr(settle_mod, "_ocr_region", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        settle_mod.RecordScanAction, "_read_record_level", staticmethod(lambda *_a: 30)
    )
    monkeypatch.setattr(
        settle_mod.RecordScanAction, "_read_potential_counts", staticmethod(lambda *_a: [22, 22, 22])
    )
    monkeypatch.setattr(
        Universal650RecordLogAction,
        "_read_settlement_notes_and_concertos",
        staticmethod(lambda *_a, **_kw: (fake_notes, [], 8820)),
    )
    monkeypatch.setattr(abort_mod, "decompose_settlement_record", lambda _ctx, max_steps=25: True)

    ok = Universal650RecordLogAction().run(fake_ctx, SimpleNamespace(node_name="星塔_记录界面_读取数值_agent"))
    assert ok is True
    assert Universal650State.decomposed_runs == 1
    assert Universal650State.aborted_this_run is False
    assert fake_ctx.nodes["星塔_记录界面_读取数值_agent"]["next"] == ["星塔_循环用节点_agent"]

    written = log_file.read_text(encoding="utf-8")
    assert "总抓 66 (22/22/22) | 已自动销毁" in written
    assert "【冲顶评估】战力指数" in written

    # Entering u650_loop MUST decrement loop_count (3 -> 2) rather than treating it as an early abort!
    loop_ok = Universal650LoopAction().run(fake_ctx, SimpleNamespace(node_name="星塔_循环用节点_agent"))
    assert loop_ok is True
    assert fake_ctx.nodes["星塔_循环用节点_agent"]["attach"]["loop_count"] == 2


def test_settlement_audit_fixes_safety_valve_and_stop_handling(tmp_path: Path, monkeypatch):
    """Regression suite for all runtime/evaluator audit fixes (#1..#5)."""
    setup_standalone_paths(PROJECT_ROOT)
    from types import SimpleNamespace

    import numpy as np

    from custom.climb_tower.auto_tower_ex import abort as abort_mod
    from custom.climb_tower.auto_tower_ex import settlement as settle_mod
    from custom.climb_tower.auto_tower_ex.abort import Universal650AbortAndDecomposeAction
    from custom.climb_tower.auto_tower_ex.ceiling_core import evaluate_completed_record_quality
    from custom.climb_tower.auto_tower_ex.preset import decode_share_code
    from custom.climb_tower.auto_tower_ex.settlement import Universal650RecordLogAction
    from custom.climb_tower.auto_tower_ex.state import Universal650State
    from custom.climb_tower.climb_tower_potential.context import Trekker
    from custom.climb_tower.climb_tower_potential.state import OwnedPotential, State

    real_74b = "AAAAfQAAAKAAAABrMDAYGYBdhsAABsGGGGAAtwADRAoAA0QnAANELgADRCgAA0QFAANEDwMAAV+bLQABX6AtAAFfoi3FJUyAQAA="
    dec = decode_share_code(real_74b, lang="cn")
    Universal650State.reset_session(decoded_preset=dec, forbidden_names=set())

    def _build_full_pots():
        pots = []
        for idx, t in enumerate(dec["trekkers"]):
            tk = Trekker(index=idx, image=np.array([]), name=t["name"], is_main=(idx == 0))
            for p_nm in t["pink_cores"]:
                pots.append(OwnedPotential(name=p_nm, level=1, recommended_level=-1, trekker=tk, rarity="core"))
            for c_nm in t["lv6_cores"]:
                pots.append(OwnedPotential(name=c_nm, level=6, recommended_level=6, trekker=tk, rarity="common"))
            for m_nm in t["lv1_must_have"]:
                pots.append(OwnedPotential(name=m_nm, level=1, recommended_level=1, trekker=tk, rarity="common"))
        return pots

    full_notes = {m: 45 for m in Universal650State.core_note_ids}
    full_notes["melody_of_stamina"] = 15

    # Fix #1a: Minor OCR truncation ('灵魂萃' -> '灵魂萃取') normalizes cleanly without false core gap
    pots_trunc = _build_full_pots()
    for p in pots_trunc:
        if p.name == "灵魂萃取":
            p.name = "灵魂萃"
    # Also inject duplicate regular & pink entries to verify grabs are NOT double-counted
    tk0 = Trekker(index=0, image=np.array([]), name=dec["trekkers"][0]["name"], is_main=True)
    pots_trunc.append(OwnedPotential(name="灵魂萃取", level=3, recommended_level=6, trekker=tk0, rarity="common"))
    pots_trunc.append(OwnedPotential(name=dec["trekkers"][0]["pink_cores"][0], level=1, recommended_level=-1, trekker=tk0, rarity="core"))
    q_trunc = evaluate_completed_record_quality(
        decoded_preset=dec,
        forbidden_names=set(),
        harmonies_spec=Universal650State.harmonies_spec,
        harmony_weights=Universal650State.harmony_weights,
        master_note=Universal650State.master_note,
        core_note_ids=Universal650State.core_note_ids,
        owned_potentials=pots_trunc,
        note_counts=full_notes,
        panel_score=9600,
        rec_level=32,
        settlement_notes_read=True,
    )
    assert q_trunc["reliable_for_cull"] is True
    assert q_trunc["post_edit_core_gap"] == 0
    # 苍兰: 2 pinks + 3*6 Lv.6 + 1 Lv.1♥ = 21 grabs (duplicates must NOT inflate to 25!)
    assert q_trunc["per_trekker_grabs"][0] == 21

    # Fix #1b: Garbled unknown card name on valid trekker MUST mark reliable_for_cull=False (never demote to junk!)
    pots_garbled = _build_full_pots()
    for p in pots_garbled:
        if p.name == "灵魂萃取":
            p.name = "乱码噪点卡"
    q_garbled = evaluate_completed_record_quality(
        decoded_preset=dec,
        forbidden_names=set(),
        harmonies_spec=Universal650State.harmonies_spec,
        harmony_weights=Universal650State.harmony_weights,
        master_note=Universal650State.master_note,
        core_note_ids=Universal650State.core_note_ids,
        owned_potentials=pots_garbled,
        note_counts=full_notes,
        panel_score=9600,
        rec_level=32,
        settlement_notes_read=True,
    )
    assert q_garbled["reliable_for_cull"] is False

    # Fix #2a: panel_score vs rec_level contradiction (Lv.33 with bogus 1720) -> unreliable AND ignores bogus 1720
    q_bad_score = evaluate_completed_record_quality(
        decoded_preset=dec,
        forbidden_names=set(),
        harmonies_spec=Universal650State.harmonies_spec,
        harmony_weights=Universal650State.harmony_weights,
        master_note=Universal650State.master_note,
        core_note_ids=Universal650State.core_note_ids,
        owned_potentials=_build_full_pots(),
        note_counts=full_notes,
        panel_score=1720,
        rec_level=33,
        settlement_notes_read=True,
    )
    assert q_bad_score["reliable_for_cull"] is False
    assert q_bad_score["edited_score"] >= 9000

    # Fix #2b: Exact BuildScore checksum when settlement_notes_complete=True catches tracking drift (>=60 pts)
    raw_h_sum = sum(q_trunc["raw_harmony_levels"])
    exact_score = sum(full_notes.values()) * 15 + raw_h_sum * 120 + (12 * 6 + 1) * 60 + 6 * 180
    # exact_score corresponds to some BuildRank level; look up matching rec_level cleanly
    from custom.climb_tower.auto_tower_ex.ceiling_core import BUILD_RANK_TABLE
    match_lv = next(lv for lv, lo, _ in reversed(BUILD_RANK_TABLE) if exact_score >= lo)
    q_chk_ok = evaluate_completed_record_quality(
        decoded_preset=dec,
        forbidden_names=set(),
        harmonies_spec=Universal650State.harmonies_spec,
        harmony_weights=Universal650State.harmony_weights,
        master_note=Universal650State.master_note,
        core_note_ids=Universal650State.core_note_ids,
        owned_potentials=_build_full_pots(),
        note_counts=full_notes,
        panel_score=exact_score,
        rec_level=match_lv,
        settlement_notes_read=True,
        settlement_notes_complete=True,
    )
    assert q_chk_ok["reliable_for_cull"] is True
    q_chk_drift = evaluate_completed_record_quality(
        decoded_preset=dec,
        forbidden_names=set(),
        harmonies_spec=Universal650State.harmonies_spec,
        harmony_weights=Universal650State.harmony_weights,
        master_note=Universal650State.master_note,
        core_note_ids=Universal650State.core_note_ids,
        owned_potentials=_build_full_pots(),
        note_counts=full_notes,
        panel_score=exact_score - 120,
        rec_level=match_lv,
        settlement_notes_read=True,
        settlement_notes_complete=True,
    )
    assert q_chk_drift["reliable_for_cull"] is False

    # Fix #3a & #3b: settlement_notes_complete=False OR empty harmonies_spec MUST disable auto-cull
    q_notes_incomp = evaluate_completed_record_quality(
        decoded_preset=dec,
        forbidden_names=set(),
        harmonies_spec=Universal650State.harmonies_spec,
        harmony_weights=Universal650State.harmony_weights,
        master_note=Universal650State.master_note,
        core_note_ids=Universal650State.core_note_ids,
        owned_potentials=_build_full_pots(),
        note_counts=full_notes,
        panel_score=exact_score,
        rec_level=match_lv,
        settlement_notes_read=True,
        settlement_notes_complete=False,
    )
    assert q_notes_incomp["reliable_for_cull"] is False
    q_no_discs = evaluate_completed_record_quality(
        decoded_preset=dec,
        forbidden_names=set(),
        harmonies_spec=[],
        harmony_weights=[],
        master_note=Universal650State.master_note,
        core_note_ids=Universal650State.core_note_ids,
        owned_potentials=_build_full_pots(),
        note_counts=full_notes,
        panel_score=exact_score,
        rec_level=match_lv,
        settlement_notes_read=True,
    )
    assert q_no_discs["reliable_for_cull"] is False

    # Fix #5: Trading 2 suppressed Lv.1 concertos (-2 lv) for 1 ★Boost concerto (+1 lv, net -1) deducts -120 score
    trade_spec = [
        ("提权核", [(1, {"melody_of_aqua": 10}), (2, {"melody_of_aqua": 25})]),
        ("废协奏甲", [(1, {"melody_of_skill": 10})]),
        ("废协奏乙", [(1, {"melody_of_luck": 10})]),
    ]
    trade_notes = {"melody_of_aqua": 10, "melody_of_skill": 10, "melody_of_luck": 10}
    q_trade = evaluate_completed_record_quality(
        decoded_preset=dec,
        forbidden_names=set(),
        harmonies_spec=trade_spec,
        harmony_weights=[4, -2, -2],
        base_harmony_weights=[3, 1, 1],
        master_note="melody_of_aqua",
        core_note_ids=["melody_of_aqua", "melody_of_skill", "melody_of_luck"],
        owned_potentials=_build_full_pots(),
        note_counts=trade_notes,
        panel_score=9060,
        rec_level=31,
        settlement_notes_read=True,
    )
    assert q_trade["raw_harmony_levels"] == (1, 1, 1)
    assert q_trade["edited_harmony_levels"] == (2, 0, 0)
    assert q_trade["edited_score"] == 8940  # 9060 + (2 - 3) * 120

    # Fix #4a: Abort action respects context.tasker.stopping during Phase B without mutating abort counters
    Universal650State.reset_session(decoded_preset=dec, forbidden_names=set())
    dummy_img = np.zeros((720, 1280, 3), dtype=np.uint8)

    class _StopAbortCtx:
        def __init__(self) -> None:
            self.tasker = SimpleNamespace(stopping=False)
            self.nodes: dict[str, dict] = {}

        def override_pipeline(self, data: dict) -> None:
            self.nodes.update(data)

        def run_recognition(self, node_name: str, image, override=None):
            if node_name == "星塔_保存记录_agent":
                return SimpleNamespace(hit=True, best_result=None, filtered_results=[])
            return SimpleNamespace(hit=False, best_result=None, filtered_results=[])

    stop_ctx = _StopAbortCtx()
    monkeypatch.setattr(abort_mod, "capture", lambda _c: dummy_img)

    def _stop_mid_decompose(ctx, max_steps=25):
        ctx.tasker.stopping = True
        return False

    monkeypatch.setattr(abort_mod, "decompose_settlement_record", _stop_mid_decompose)
    res_abort = Universal650AbortAndDecomposeAction().run(stop_ctx, SimpleNamespace(node_name="n"))
    assert res_abort is False
    assert Universal650State.aborted_this_run is False
    assert Universal650State.aborted_runs == 0

    # Fix #4b & #4c: Settlement decompose_settlement_record=False -> stopping halts cleanly;
    # non-stopping with save button ALREADY gone treats as decomposed & routes to u650_loop without polluting Top-K!
    log_file = tmp_path / "settle_audit.txt"
    State.reset()
    Universal650State.reset_session(
        decoded_preset=dec,
        forbidden_names=set(),
        log_file_path=str(log_file),
        enable_auto_decompose=True,
        keep_top_k=2,
    )
    Universal650State.session_kept_utilities = [130.0, 125.0]
    Universal650State.session_best_utility = 130.0
    State.owned_potentials.potentials.extend(_build_full_pots())

    class _SettleCtx:
        def __init__(self, *, save_still_visible: bool) -> None:
            self.tasker = SimpleNamespace(stopping=False)
            self.save_still_visible = save_still_visible
            self.nodes: dict[str, dict] = {
                "星塔_循环用节点_agent": {"attach": {"loop_count": 2, "min_record_level": 0, "min_potential_count": 0}}
            }

        def get_node_data(self, name: str) -> dict:
            return self.nodes.get(name, {})

        def override_pipeline(self, data: dict) -> None:
            for k, v in data.items():
                self.nodes.setdefault(k, {}).update(v)

        def run_recognition(self, node_name: str, image, override=None):
            hit = self.save_still_visible and node_name == "星塔_保存记录_agent"
            return SimpleNamespace(hit=hit, best_result=None, filtered_results=[])

    monkeypatch.setattr(settle_mod, "capture", lambda _c: dummy_img)
    monkeypatch.setattr(settle_mod, "_ocr_region", lambda *_a, **_kw: [])
    monkeypatch.setattr(settle_mod.RecordScanAction, "_read_record_level", staticmethod(lambda *_a: match_lv))
    monkeypatch.setattr(settle_mod.RecordScanAction, "_read_potential_counts", staticmethod(lambda *_a: [21, 32, 26]))
    monkeypatch.setattr(
        Universal650RecordLogAction,
        "_read_settlement_notes_and_concertos",
        staticmethod(lambda *_a, **_kw: (full_notes, [], exact_score)),
    )

    # Case 4b: user hits stop during decompose -> returns False, no watermark mutation, no log written
    ctx_stop = _SettleCtx(save_still_visible=True)
    monkeypatch.setattr(abort_mod, "decompose_settlement_record", _stop_mid_decompose)
    assert Universal650RecordLogAction().run(ctx_stop, SimpleNamespace(node_name="星塔_记录界面_读取数值_agent")) is False
    assert Universal650State.session_kept_utilities == [130.0, 125.0]
    assert not log_file.exists()

    # Case 4c: decompose timed out outside-tower check, save button ALREADY gone -> routes to LOOP_NODE, no phantom keep!
    ctx_gone = _SettleCtx(save_still_visible=False)
    monkeypatch.setattr(abort_mod, "decompose_settlement_record", lambda _c, max_steps=25: False)
    assert Universal650RecordLogAction().run(ctx_gone, SimpleNamespace(node_name="星塔_记录界面_读取数值_agent")) is True
    assert ctx_gone.nodes["星塔_记录界面_读取数值_agent"]["next"] == ["星塔_循环用节点_agent"]
    assert Universal650State.decomposed_runs == 1
    assert Universal650State.session_kept_utilities == [130.0, 125.0]


