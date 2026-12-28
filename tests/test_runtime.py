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


def test_ceiling_core_m1_to_m5_universal_math_ground_truth():
    """Locked ground-truth regression tests for M1..M5 pure mathematical fixes in ceiling_core."""
    setup_standalone_paths(PROJECT_ROOT)
    import time
    from dataclasses import dataclass

    from custom.climb_tower.auto_tower_ex import ceiling_core as cc
    from custom.climb_tower.auto_tower_ex.discs import (
        _build_harmonies_spec_from_disc_ids,
        _infer_harmony_weights,
    )
    from custom.climb_tower.auto_tower_ex.preset import decode_share_code
    from sim.data_loader import BENCHMARK_PRESETS

    @dataclass
    class _FakeShopItem:
        internal_name: str
        price: int
        quantity: int = 0
        trekker_specified: bool = False
        bought: bool = False
        grid_num: int = 1

    def _make_ledger(
        decoded: dict,
        *,
        owned_levels: dict[tuple[str, str], int],
        shop_visits: int = 2,
        in_shop: bool = True,
        coins: int = 1200,
        note_counts: dict[str, int] | None = None,
        harmonies_spec: list | None = None,
        harmony_weights: list[int] | None = None,
        shop_refresh_remaining: int = 0,
        plus3_used: int = 4,
        enhance_plus2_used: int = 2,
    ) -> cc.CeilingLedger:
        h_spec = harmonies_spec if harmonies_spec is not None else []
        h_w = harmony_weights if harmony_weights is not None else [1] * len(h_spec)
        freq: dict[str, int] = {}
        for _, rows in h_spec:
            for _, need in rows:
                for m in need:
                    freq[m] = freq.get(m, 0) + 1
        master_map = {
            "水": "melody_of_aqua",
            "火": "melody_of_ignis",
            "地": "melody_of_terra",
            "风": "melody_of_ventus",
            "光": "melody_of_lux",
            "暗": "melody_of_umbra",
        }
        master = master_map.get(decoded.get("element", "光"), "melody_of_lux")
        return cc.CeilingLedger(
            decoded_preset=decoded,
            forbidden_names=set(),
            harmonies_spec=h_spec,
            harmony_weights=h_w,
            base_harmony_weights=h_w,
            master_note=master,
            core_note_ids=list(freq.keys()),
            core_note_freq=freq,
            owned_levels=owned_levels,
            pink_core_count=6,
            note_counts=dict(note_counts or {}),
            coins=coins,
            shop_visits=shop_visits,
            in_shop=in_shop,
            shop_type="final" if shop_visits >= 4 else ("regular" if in_shop else ""),
            shop_refresh_remaining=shop_refresh_remaining,
            plus3_used=plus3_used,
            plus3_reliable=True,
            enhance_plus2_used=enhance_plus2_used,
            enhance_streak_f=0,
            obs_p=False,
            obs_q=False,
        )

    dec_water = decode_share_code(str(BENCHMARK_PRESETS["water_553"]["code"]), lang="cn")
    dec_light = decode_share_code(str(BENCHMARK_PRESETS["light_721"]["code"]), lang="cn")
    t0_name = dec_light["trekkers"][0]["name"]
    t0_cores = dec_light["trekkers"][0]["lv6_cores"]
    t0_opt = dec_light["trekkers"][0]["optionals"][0][0]
    t1_name = dec_light["trekkers"][1]["name"]
    t2_name = dec_light["trekkers"][2]["name"]
    t2_core = dec_light["trekkers"][2]["lv6_cores"][0]
    t2_musts = dec_light["trekkers"][2]["lv1_must_have"]

    # M1A: water_553 invariance (c_r + unop_mand_r <= tau)
    L_w = _make_ledger(dec_water, owned_levels={}, shop_visits=1, in_shop=True, coins=900)
    assert L_w.role_unopened_die_prob == pytest.approx([0.06878979, 0.21064890, 0.13575887], abs=1e-6)

    # M1B: light_721 post-tau trajectory (c_0=5, unop_mand_0=2 -> 5+2=7 > 6)
    owned_m1 = {(t0_name, nm): 4 for nm in t0_cores[:5]}
    L_l5 = _make_ledger(dec_light, owned_levels=owned_m1, shop_visits=2, in_shop=True, coins=1200)
    assert L_l5.role_unopened_die_prob[0] == pytest.approx(0.60424379, abs=1e-6)

    # M2A: light_721 1-old + 2-new exact R4 without-replacement deterministic padding (c_0=7 >= 6, u_0=1)
    owned_m2 = {(t0_name, nm): 6 for nm in t0_cores[:5]}
    owned_m2[(t0_name, t0_cores[5])] = 4
    owned_m2[(t0_name, t0_opt)] = 6
    L_pad = _make_ledger(dec_light, owned_levels=owned_m2, shop_visits=3, in_shop=True, coins=800)
    dist_pad = L_pad.pot_engine._role_max_dist(L_pad.roles[0], "regular", False)
    assert sum(p for p, _ in dist_pad) == pytest.approx(1.0, abs=1e-9)
    assert min(v for _, v in dist_pad) == pytest.approx(1.65208636, abs=1e-6)
    assert sum(p * v for p, v in dist_pad) == pytest.approx(3.05017349, abs=1e-6)

    # M2B: without-replacement collapse when unowned <= k_new (c_0=10, u_0=0 -> 2 unowned <= 3)
    r0_pad = L_pad.roles[0]
    owned_10 = {(t0_name, nm): 6 for nm in r0_pad.all_normals[:10]}
    L_10 = _make_ledger(dec_light, owned_levels=owned_10, shop_visits=3, in_shop=True, coins=600)
    dist_10 = L_10.pot_engine._role_max_dist(L_10.roles[0], "regular", False)
    assert len(dist_10) == 1
    assert dist_10[0][0] == pytest.approx(1.0, abs=1e-9)
    assert dist_10[0][1] == pytest.approx(5.14364307, abs=1e-6)

    # M3A & M3B: off-preset junk opening gate-closing cap
    owned_m3ab = {
        (t0_name, t0_cores[0]): 3,
        (t2_name, t2_core): 4,
        **{(t2_name, m_nm): 1 for m_nm in t2_musts},
    }
    L_m3ab = _make_ledger(dec_light, owned_levels=owned_m3ab, shop_visits=1, in_shop=False, coins=500)
    r0_m3, r1_m3, r2_m3 = L_m3ab.roles[0], L_m3ab.roles[1], L_m3ab.roles[2]
    assert (L_m3ab.role_unopened_lv6[2] + L_m3ab.role_unopened_must1[2]) == 0
    assert (L_m3ab.role_unopened_lv6[1] + L_m3ab.role_unopened_must1[1]) > 0
    junk_r2 = next(nm for nm in r2_m3.all_normals if r2_m3.card_kinds.get(nm) == "junk")
    junk_r1 = next(nm for nm in r1_m3.all_normals if r1_m3.card_kinds.get(nm) == "junk")
    val_junk_r2 = L_m3ab.card_transition_value(r2_m3, junk_r2, "junk", 0, 2, is_enhance=False)
    val_junk_r1 = L_m3ab.card_transition_value(r1_m3, junk_r1, "junk", 0, 2, is_enhance=False)
    val_core_3to4 = L_m3ab.card_transition_value(r0_m3, t0_cores[0], "lv6", 3, 4, is_enhance=False)
    assert val_junk_r2 == pytest.approx(-0.34150647, abs=1e-6)
    assert val_junk_r1 == pytest.approx(-1.29150647, abs=1e-6)
    assert val_core_3to4 == pytest.approx(1.89258658, abs=1e-6)
    assert val_junk_r1 < val_junk_r2 < val_core_3to4

    # M3C: owned junk upgrade when preset optionals already fill 5-pt edit cap
    owned_m3c = {
        (t0_name, t0_cores[0]): 3,
        (t0_name, t0_opt): 6,
        (t2_name, junk_r2): 2,
    }
    L_m3c = _make_ledger(dec_light, owned_levels=owned_m3c, shop_visits=3, in_shop=True, coins=600)
    assert L_m3c.rem_5pt_total_room == 0 and L_m3c.rem_5pt_zero_loss_room == 4
    assert L_m3c.card_transition_value(L_m3c.roles[2], junk_r2, "junk", 2, 3, is_enhance=False) == pytest.approx(
        0.04, abs=1e-6
    )

    # M4A: F20 final page dead partner-note packs vs 260c core enhance
    d_names, h_spec_summer = _build_harmonies_spec_from_disc_ids([214039, 214066, 214038], lang="cn")
    h_w_summer = list(_infer_harmony_weights(d_names, h_spec_summer, disc_ids=[214039, 214066, 214038]))
    owned_f20 = {(t0_name, nm): 6 for nm in t0_cores[:6]}
    owned_f20[(t0_name, t0_cores[6])] = 4
    for m_nm in t2_musts:
        owned_f20[(t2_name, m_nm)] = 1
    owned_f20[(t2_name, t2_core)] = 6
    for c1_nm in dec_light["trekkers"][1]["lv6_cores"]:
        owned_f20[(t1_name, c1_nm)] = 6
    for o_nm, _ in dec_light["trekkers"][1]["optionals"][:2]:
        owned_f20[(t1_name, o_nm)] = 4
    for o_nm, _ in dec_light["trekkers"][0]["optionals"]:
        owned_f20[(t0_name, o_nm)] = 4
    for j_nm in dec_light["trekkers"][1]["all_normals"][4:7]:
        owned_f20.setdefault((t1_name, j_nm), 6)
    for j_nm in dec_light["trekkers"][2]["all_normals"][4:8]:
        owned_f20.setdefault((t2_name, j_nm), 3)
    notes_run10 = {
        "melody_of_lux": 21,
        "melody_of_skill": 35,
        "melody_of_luck": 35,
        "melody_of_ultimate": 25,
        "melody_of_focus": 25,
        "melody_of_stamina": 90,
    }
    L_f20 = _make_ledger(
        dec_light,
        owned_levels=owned_f20,
        shop_visits=4,
        in_shop=True,
        coins=280,
        note_counts=notes_run10,
        harmonies_spec=h_spec_summer,
        harmony_weights=h_w_summer,
        shop_refresh_remaining=0,
        enhance_plus2_used=5,
    )
    econ_f20 = cc.EconomyEngine(L_f20)
    dead_shelf = [
        _FakeShopItem("melody_of_skill", price=45, quantity=5, grid_num=1),
        _FakeShopItem("melody_of_skill", price=90, quantity=5, grid_num=2),
        _FakeShopItem("melody_of_skill", price=90, quantity=5, grid_num=3),
    ]
    assert econ_f20._solve_final_page_knapsack(dead_shelf, coins_now=280, current_enh_cost=260) is None

    # M4B: Complementary 2-pack joint bridge unlocks Lv.2 ★Boost
    syn_spec = [
        (
            "双音协同核",
            [(1, {"melody_of_lux": 15, "melody_of_skill": 15}), (2, {"melody_of_lux": 30, "melody_of_skill": 30})],
        ),
    ]
    owned_all_max = {(t0_name, nm): 6 for nm in t0_cores}
    L_syn = _make_ledger(
        dec_light,
        owned_levels=owned_all_max,
        shop_visits=4,
        in_shop=True,
        coins=200,
        note_counts={"melody_of_lux": 26, "melody_of_skill": 26},
        harmonies_spec=syn_spec,
        harmony_weights=[4],
        shop_refresh_remaining=0,
    )
    econ_syn = cc.EconomyEngine(L_syn)
    syn_shelf = [
        _FakeShopItem("melody_of_lux", price=90, quantity=5, grid_num=1),
        _FakeShopItem("melody_of_skill", price=90, quantity=5, grid_num=2),
    ]
    pick_syn = econ_syn._solve_final_page_knapsack(syn_shelf, coins_now=200, current_enh_cost=260)
    assert pick_syn is not None and pick_syn.internal_name == "melody_of_lux"

    # M4C: Phantom base_no_h=7050->7125 cliff immunity on F20 final knapsack AND note_pack_value
    cliff_spec = [
        ("高阶核A", [(lv, {"melody_of_lux": lv * 10}) for lv in range(1, 6)]),
        ("高阶核B", [(lv, {"melody_of_skill": lv * 10}) for lv in range(1, 6)]),
        ("高阶核C", [(lv, {"melody_of_luck": lv * 10}) for lv in range(1, 6)]),
        ("高阶核D", [(1, {"melody_of_ultimate": 15})]),
    ]
    owned_50 = {(t0_name, nm): 6 for nm in t0_cores}
    owned_50[(t1_name, dec_light["trekkers"][1]["lv6_cores"][0])] = 6
    owned_50[(t2_name, t2_core)] = 2
    notes_7050 = {
        "melody_of_lux": 34,
        "melody_of_skill": 50,
        "melody_of_luck": 50,
        "melody_of_ultimate": 64,
    }
    L_cliff = _make_ledger(
        dec_light,
        owned_levels=owned_50,
        shop_visits=4,
        in_shop=True,
        coins=120,
        note_counts=notes_7050,
        harmonies_spec=cliff_spec,
        harmony_weights=[3, 3, 3, 2],
        shop_refresh_remaining=0,
        enhance_plus2_used=5,
    )
    econ_cliff = cc.EconomyEngine(L_cliff)
    cliff_shelf = [_FakeShopItem("melody_of_lux", price=90, quantity=5, grid_num=1)]
    pick_cliff = econ_cliff._solve_final_page_knapsack(cliff_shelf, coins_now=120, current_enh_cost=90)
    assert pick_cliff is not None and pick_cliff.internal_name == "melody_of_lux"
    assert econ_cliff.note_pack_value("melody_of_lux", 5) > 2.5

    # M4 stress check: synthetic 15-item shelf completes cleanly under 0.1s via <=10 cap
    big_shelf = [
        _FakeShopItem(
            "potential_drink" if i < 2 else (["melody_of_lux", "melody_of_skill", "melody_of_luck", "melody_of_ultimate"][i % 4]),
            price=45 + (i % 4) * 30,
            quantity=0 if i < 2 else 5,
            grid_num=i + 1,
        )
        for i in range(15)
    ]
    t_start = time.perf_counter()
    econ_f20._solve_final_page_knapsack(big_shelf, coins_now=350, current_enh_cost=260)
    assert (time.perf_counter() - t_start) < 0.1

    # M5: Pre-F5 bag-scan blind-window note-loss floor (tot_now == 0)
    L_prebag = _make_ledger(
        dec_light,
        owned_levels={},
        shop_visits=0,
        in_shop=False,
        coins=300,
        note_counts={},
        harmonies_spec=h_spec_summer,
        harmony_weights=h_w_summer,
    )
    econ_prebag = cc.EconomyEngine(L_prebag)
    assert econ_prebag.random_notes_loss_value(0) == 0.0
    assert econ_prebag.random_notes_loss_value(5) == pytest.approx(0.79693285, abs=1e-6)
    assert econ_prebag.random_notes_loss_value(5) == pytest.approx(
        0.95 * econ_prebag.random_notes_gain_value(5), abs=1e-9
    )


def test_ceiling_core_round1_challenger_defects_regression():
    """Regression suite covering all 5 Challenger-reproduced defects (Pareto DP, aliasing, LRU keys, R4 WOR)."""
    setup_standalone_paths(PROJECT_ROOT)
    import copy
    from dataclasses import dataclass

    from custom.climb_tower.auto_tower_ex import ceiling_core as cc
    from custom.climb_tower.auto_tower_ex.preset import decode_share_code
    from sim.data_loader import BENCHMARK_PRESETS

    @dataclass
    class _FakeShopItem:
        internal_name: str
        price: int
        quantity: int = 0
        trekker_specified: bool = False
        bought: bool = False
        grid_num: int = 1

    def _make_ledger(
        decoded: dict,
        *,
        owned_levels: dict[tuple[str, str], int],
        shop_visits: int = 4,
        in_shop: bool = True,
        coins: int = 200,
        note_counts: dict[str, int] | None = None,
        harmonies_spec: list | None = None,
        harmony_weights: list[int] | None = None,
        enhance_plus2_used: int = 5,
        obs_p: bool = False,
        obs_q: bool = False,
    ) -> cc.CeilingLedger:
        h_spec = harmonies_spec if harmonies_spec is not None else []
        h_w = harmony_weights if harmony_weights is not None else [1] * len(h_spec)
        freq: dict[str, int] = {}
        for _, rows in h_spec:
            for _, need in rows:
                for m in need:
                    freq[m] = freq.get(m, 0) + 1
        return cc.CeilingLedger(
            decoded_preset=decoded,
            forbidden_names=set(),
            harmonies_spec=h_spec,
            harmony_weights=h_w,
            base_harmony_weights=h_w,
            master_note="melody_of_lux",
            core_note_ids=list(freq.keys()),
            core_note_freq=freq,
            owned_levels=owned_levels,
            pink_core_count=6,
            note_counts=dict(note_counts or {}),
            coins=coins,
            shop_visits=shop_visits,
            in_shop=in_shop,
            shop_type="final" if shop_visits >= 4 else ("regular" if in_shop else ""),
            shop_refresh_remaining=0,
            plus3_used=4,
            plus3_reliable=True,
            enhance_plus2_used=enhance_plus2_used,
            enhance_streak_f=0,
            obs_p=obs_p,
            obs_q=obs_q,
        )

    def _make_owned_mid_enhance(decoded: dict, target_sum: int) -> dict[tuple[str, str], int]:
        t2 = decoded["trekkers"][2]
        c2 = t2["lv6_cores"][0]
        owned: dict[tuple[str, str], int] = {(t2["name"], c2): 4}
        junks = [
            nm
            for nm in t2["all_normals"]
            if nm != c2 and nm not in t2["lv1_must_have"] and nm not in dict(t2["optionals"])
        ]
        for jnm in junks[:3]:
            owned[(t2["name"], jnm)] = 2
        rem = target_sum - sum(owned.values())
        for tk in decoded["trekkers"]:
            for nm in tk["lv6_cores"]:
                if (tk["name"], nm) in owned:
                    continue
                if rem >= 6:
                    owned[(tk["name"], nm)] = 6
                    rem -= 6
        for tk in decoded["trekkers"]:
            for nm in tk["all_normals"]:
                if (tk["name"], nm) in owned or rem <= 0:
                    continue
                add = min(6, rem)
                owned[(tk["name"], nm)] = add
                rem -= add
        assert sum(owned.values()) == target_sum
        return owned

    dec_light = decode_share_code(str(BENCHMARK_PRESETS["light_721"]["code"]), lang="cn")
    t0_name = dec_light["trekkers"][0]["name"]
    t0_cores = dec_light["trekkers"][0]["lv6_cores"]
    t0_opt = dec_light["trekkers"][0]["optionals"][0][0]
    t1_name = dec_light["trekkers"][1]["name"]
    t2_name = dec_light["trekkers"][2]["name"]

    spec_a = [
        ("主核H", [(1, {"melody_of_lux": 20})]),
        ("凑数A", [(1, {"melody_of_skill": 15})]),
        ("凑数B", [(1, {"melody_of_luck": 15})]),
    ]
    owned_80 = _make_owned_mid_enhance(dec_light, 80)

    # 1. Defect #1: intermediate-subset 7080 cliff flip in _solve_final_page_knapsack
    notes_a = {
        "melody_of_lux": 5,
        "melody_of_skill": 8,
        "melody_of_luck": 7,
        "melody_of_stamina": 40,
    }
    L_d1 = _make_ledger(
        dec_light,
        owned_levels=owned_80,
        coins=90,
        note_counts=notes_a,
        harmonies_spec=spec_a,
        harmony_weights=[3, 0, 0],
    )
    econ_d1 = cc.EconomyEngine(L_d1)
    shelf_d1 = [_FakeShopItem("melody_of_stamina", price=90, quantity=5, grid_num=i + 1) for i in range(5)]
    cc._NOTE_EDIT_LRU_CACHE.clear()
    pick_d1 = econ_d1._solve_final_page_knapsack(shelf_d1, coins_now=90, current_enh_cost=60)
    assert pick_d1 is not None and pick_d1.internal_name == "melody_of_stamina"

    # 2. Defect #2 & #2B: same-180-bucket (6900 -> 6975, both bucket 38) flip in plan_ceiling_note_edit & knapsack
    notes_6900 = {
        "melody_of_lux": 5,
        "melody_of_skill": 8,
        "melody_of_luck": 7,
        "melody_of_stamina": 48,
    }
    cc._NOTE_EDIT_LRU_CACHE.clear()
    _, _, lvs_6900 = cc.EconomyEngine.plan_ceiling_note_edit(notes_6900, spec_a, [3, 0, 0], 6900)
    _, u_6975_cached, lvs_6975_cached = cc.EconomyEngine.plan_ceiling_note_edit(notes_6900, spec_a, [3, 0, 0], 6975)
    cc._NOTE_EDIT_LRU_CACHE.clear()
    _, u_6975_fresh, lvs_6975_fresh = cc.EconomyEngine.plan_ceiling_note_edit(notes_6900, spec_a, [3, 0, 0], 6975)
    assert lvs_6900 != lvs_6975_fresh
    assert lvs_6975_cached == lvs_6975_fresh
    assert u_6975_cached == pytest.approx(u_6975_fresh, abs=1e-9)

    L_d2 = _make_ledger(
        dec_light,
        owned_levels=owned_80,
        coins=180,
        note_counts=notes_6900,
        harmonies_spec=spec_a,
        harmony_weights=[3, 0, 0],
    )
    econ_d2 = cc.EconomyEngine(L_d2)
    shelf_d2 = [
        _FakeShopItem("melody_of_stamina", price=90, quantity=5, grid_num=1),
        _FakeShopItem("melody_of_lux", price=180, quantity=5, grid_num=2),
    ]
    cc._NOTE_EDIT_LRU_CACHE.clear()
    pick_d2 = econ_d2._solve_final_page_knapsack(shelf_d2, coins_now=180, current_enh_cost=60)
    assert pick_d2 is not None and pick_d2.internal_name == "melody_of_stamina"

    # 3. Defect #3: in-place harmonies_spec list mutation before re-calling plan_ceiling_note_edit
    mut_spec = [("核A", [(1, {"melody_of_lux": 10})])]
    counts_mut = {"melody_of_lux": 10, "melody_of_skill": 20}
    _, _, lvs_mut_before = cc.EconomyEngine.plan_ceiling_note_edit(counts_mut, mut_spec, [3], 7000)
    assert lvs_mut_before == (1,)
    mut_spec.clear()
    mut_spec.extend([
        ("核A", [(1, {"melody_of_lux": 50})]),
        ("核B", [(1, {"melody_of_skill": 20})]),
    ])
    _, u_mut_after, lvs_mut_after = cc.EconomyEngine.plan_ceiling_note_edit(counts_mut, mut_spec, [3, 3], 7000)
    fresh_spec = copy.deepcopy(mut_spec)
    cc._COMPILED_DP_SPEC_CACHE.clear()
    cc._NOTE_EDIT_LRU_CACHE.clear()
    _, u_mut_fresh, lvs_mut_fresh = cc.EconomyEngine.plan_ceiling_note_edit(counts_mut, fresh_spec, [3, 3], 7000)
    assert lvs_mut_after == lvs_mut_fresh == (0, 1)
    assert u_mut_after == pytest.approx(u_mut_fresh, abs=1e-9)

    # 4A. Defect #4A: _GLOBAL_ROLE_MAX3_LRU isolation across (obs_p, obs_q) when eff_pity=True
    owned_m2 = {(t0_name, nm): 6 for nm in t0_cores[:5]}
    owned_m2[(t0_name, t0_cores[5])] = 4
    owned_m2[(t0_name, t0_opt)] = 6
    cc._GLOBAL_ROLE_MAX3_LRU.clear()
    L_p1 = _make_ledger(
        dec_light,
        owned_levels=owned_m2,
        shop_visits=3,
        coins=800,
        enhance_plus2_used=2,
        obs_p=True,
        obs_q=False,
    )
    L_p2 = _make_ledger(
        dec_light,
        owned_levels=owned_m2,
        shop_visits=3,
        coins=800,
        enhance_plus2_used=2,
        obs_p=True,
        obs_q=True,
    )
    ev_p1 = sum(p * v for p, v in L_p1.pot_engine._role_max_dist(L_p1.roles[0], "regular", True))
    ev_p2_cached = sum(p * v for p, v in L_p2.pot_engine._role_max_dist(L_p2.roles[0], "regular", True))
    cc._GLOBAL_ROLE_MAX3_LRU.clear()
    L_p2.pot_engine._role_max3_cache.clear()
    ev_p2_fresh = sum(p * v for p, v in L_p2.pot_engine._role_max_dist(L_p2.roles[0], "regular", True))
    assert ev_p2_cached == pytest.approx(ev_p2_fresh, abs=1e-9)
    assert abs(ev_p2_fresh - ev_p1) > 0.05

    # 4B. Defect #4B: _GLOBAL_ROLE_MAX3_LRU isolation across _all_preset_done (False vs True)
    base_all_max: dict[tuple[str, str], int] = {}
    for tk in dec_light["trekkers"]:
        for nm in tk["lv6_cores"]:
            base_all_max[(tk["name"], nm)] = 6
        for nm in tk["lv1_must_have"]:
            base_all_max[(tk["name"], nm)] = 6
        for nm, _ in tk["optionals"]:
            base_all_max[(tk["name"], nm)] = 6
    r2_junk = next(nm for nm in dec_light["trekkers"][2]["all_normals"] if (t2_name, nm) not in base_all_max)
    base_all_max[(t2_name, r2_junk)] = 6
    r1_opt = dec_light["trekkers"][1]["optionals"][0][0]
    r1_junk = next(nm for nm in dec_light["trekkers"][1]["all_normals"] if (t1_name, nm) not in base_all_max)
    owned_done_f = dict(base_all_max)
    owned_done_f[(t1_name, r1_opt)] = 4
    owned_done_f[(t1_name, r1_junk)] = 6
    owned_done_t = dict(base_all_max)
    owned_done_t[(t1_name, r1_opt)] = 6
    owned_done_t[(t1_name, r1_junk)] = 4
    cc._GLOBAL_ROLE_MAX3_LRU.clear()
    L_df = _make_ledger(dec_light, owned_levels=owned_done_f, shop_visits=3, coins=800, enhance_plus2_used=2)
    L_dt = _make_ledger(dec_light, owned_levels=owned_done_t, shop_visits=3, coins=800, enhance_plus2_used=2)
    assert L_df._all_preset_done is False and L_dt._all_preset_done is True
    ev_df = sum(p * v for p, v in L_df.pot_engine._role_max_dist(L_df.roles[0], "regular", False))
    ev_dt_cached = sum(p * v for p, v in L_dt.pot_engine._role_max_dist(L_dt.roles[0], "regular", False))
    cc._GLOBAL_ROLE_MAX3_LRU.clear()
    L_dt.pot_engine._role_max3_cache.clear()
    ev_dt_fresh = sum(p * v for p, v in L_dt.pot_engine._role_max_dist(L_dt.roles[0], "regular", False))
    assert ev_dt_cached == pytest.approx(ev_dt_fresh, abs=1e-9)
    assert abs(ev_dt_fresh - ev_df) > 0.1

    # 5. Defect #5: rarity-pool exhaustion without replacement (nr=2, nc=1, k_new=2 -> zero double-draw of single common)
    r0_ref = L_p1.roles[0]
    comm_all = list(r0_ref.common_normals)
    rare_all = list(r0_ref.rare_normals)
    # Own 1 rare junk (rare_all[1]) + 8 commons (leaving 2 unowned rare lv6 cores & 1 unowned common junk)
    owned_wor: dict[tuple[str, str], int] = {(t0_name, nm): 6 for nm in comm_all if nm != comm_all[2]}
    owned_wor[(t0_name, comm_all[7])] = 4  # u_0 = 1 -> k_new = 2
    owned_wor[(t0_name, rare_all[1])] = 6
    cc._GLOBAL_ROLE_MAX3_LRU.clear()
    L_wor = _make_ledger(dec_light, owned_levels=owned_wor, shop_visits=3, coins=800, enhance_plus2_used=2)
    d_wor = L_wor.pot_engine._role_max_dist(L_wor.roles[0], "regular", False)
    assert len(d_wor) == 1
    assert d_wor[0][0] == pytest.approx(1.0, abs=1e-9)
    assert sum(p * v for p, v in d_wor) == pytest.approx(4.485344, abs=1e-5)
    # Direct closed-form check: drawing 2 from {2 distinct rares, 1 common} has 0% chance of common-only double-draw
    d_direct = cc.PotentialEngine._exact_r4_padding_max_dist([4.485344, 4.10], [-1.20], 2, -0.0302)
    assert len(d_direct) == 2
    assert d_direct[0] == (pytest.approx(0.48, abs=1e-9), pytest.approx(4.10, abs=1e-6))
    assert d_direct[1] == (pytest.approx(0.52, abs=1e-9), pytest.approx(4.485344, abs=1e-6))


def test_ceiling_core_and_discs_round2_cache_hygiene_regression(monkeypatch):
    """Regression suite covering Round-2 cache-hygiene defects (ABA id reuse, MappingProxy, dynamic progress lookup, clamped _cur_reg_lvs)."""
    setup_standalone_paths(PROJECT_ROOT)
    import gc
    from types import MappingProxyType, SimpleNamespace

    import numpy as np

    from custom.climb_tower.auto_tower_ex import ceiling_core as cc
    from custom.climb_tower.auto_tower_ex import discs as discs_mod
    from custom.climb_tower.auto_tower_ex import progress as prog_mod
    from custom.climb_tower.auto_tower_ex.preset import decode_share_code
    from custom.climb_tower.auto_tower_ex.state import Universal650State
    from custom.climb_tower.climb_tower_potential.context import Trekker
    from custom.climb_tower.climb_tower_potential.state import OwnedPotential, State
    from custom.climb_tower_neural import note_catalog
    from sim.data_loader import BENCHMARK_PRESETS

    # 1. _load_merged_disc_rules: read-only MappingProxyType + strong-ref ABA invalidation
    disc_real, cg_real, cn_real = discs_mod._load_merged_disc_rules()
    assert isinstance(disc_real, MappingProxyType)
    assert isinstance(cg_real, MappingProxyType)
    assert isinstance(cn_real, MappingProxyType)
    with pytest.raises(TypeError):
        disc_real[999999] = {}  # type: ignore[index]
    with pytest.raises(TypeError):
        cg_real["fake_group"] = []  # type: ignore[index]
    with pytest.raises(TypeError):
        cn_real["fake_name"] = {}  # type: ignore[index]

    monkeypatch.setattr(discs_mod, "_MERGED_DISC_RULES_CACHE", None)
    atk_seq = iter([654, 981, 932, 883])
    last_rules_holder: list[dict] = []

    def _fresh_rules():
        atk = next(atk_seq)
        rules = {
            "discs": [{"id": 990001, "name_zh": "测试秘纹", "lv90_atk": atk}],
            "concerto_groups": {},
            "concerto_names": {},
        }
        last_rules_holder[:] = [rules]
        return rules

    monkeypatch.setattr(note_catalog, "load_rules", _fresh_rules)
    for expected_atk in (654, 981, 932, 883):
        gc.collect()
        d_map, _, _ = discs_mod._load_merged_disc_rules()
        assert isinstance(d_map, MappingProxyType)
        assert d_map[990001]["lv90_atk"] == expected_atk
        assert discs_mod._MERGED_DISC_RULES_CACHE is not None
        assert discs_mod._MERGED_DISC_RULES_CACHE[0] is last_rules_holder[0]

    stable_rules = {"discs": [{"id": 990002, "name_zh": "稳定秘纹", "lv90_atk": 981}]}
    monkeypatch.setattr(note_catalog, "load_rules", lambda: stable_rules)
    res_a = discs_mod._load_merged_disc_rules()
    res_b = discs_mod._load_merged_disc_rules()
    assert res_a is res_b

    # 2. Dynamic progress module lookup in build_screen_offers & build_ledger_from_runtime_state
    dec_light = decode_share_code(str(BENCHMARK_PRESETS["light_721"]["code"]), lang="cn")
    t0_name = dec_light["trekkers"][0]["name"]
    t0_cores = dec_light["trekkers"][0]["lv6_cores"]
    State.reset()
    Universal650State.reset_session(decoded_preset=dec_light, forbidden_names=set())

    # Warm both module caches first
    unnorm_tk = Trekker(index=0, image=np.array([]), name="", is_main=True)
    State.owned_potentials.potentials.append(
        OwnedPotential(name=t0_cores[0], level=2, recommended_level=6, trekker=unnorm_tk, rarity="common")
    )
    cc._LEDGER_LRU_CACHE.clear()
    warm_ledger = cc.build_ledger_from_runtime_state(coins=100)
    cc.build_screen_offers(
        warm_ledger,
        [SimpleNamespace(name="未知噪点词", old_level=0, new_level=1, core=False, rarity="common", trekker=None)],
        is_core_screen=False,
    )

    # Monkeypatch progress functions AFTER warming and confirm dynamic attribute lookup sees both patches
    pid_calls = 0
    norm_calls = 0

    def _patched_identity(raw_name: str, hint_role: str = "", is_core: bool = False):
        nonlocal pid_calls
        pid_calls += 1
        return (t0_name, t0_cores[0], False)

    def _patched_normalize():
        nonlocal norm_calls
        norm_calls += 1
        tk0 = Trekker(index=0, image=np.array([]), name=t0_name, is_main=True)
        State.owned_potentials.potentials = [
            OwnedPotential(name=t0_cores[0], level=3, recommended_level=6, trekker=tk0, rarity="common")
        ]

    monkeypatch.setattr(prog_mod, "_potential_identity", _patched_identity)
    monkeypatch.setattr(prog_mod, "_normalize_owned_potentials", _patched_normalize)

    patched_offers = cc.build_screen_offers(
        warm_ledger,
        [SimpleNamespace(name="未知噪点词2", old_level=0, new_level=1, core=False, rarity="common", trekker=None)],
        is_core_screen=False,
    )
    assert pid_calls == 1
    assert patched_offers[0].role == t0_name and patched_offers[0].name == t0_cores[0]

    State.owned_potentials.potentials = [
        OwnedPotential(
            name=t0_cores[0],
            level=3,
            recommended_level=6,
            trekker=Trekker(index=0, image=np.array([]), name="", is_main=True),
            rarity="common",
        )
    ]
    cc._LEDGER_LRU_CACHE.clear()
    patched_ledger = cc.build_ledger_from_runtime_state(coins=150)
    assert norm_calls == 1
    assert patched_ledger.owned_by_role[0][t0_cores[0]] == 3

    # 3. _INVENTORY_SUMMARY_LRU & _NOTE_STAGE_SUMMARY_LRU dict.copy() isolation & clamped _cur_reg_lvs consistency
    def _build_clamped_ledger(
        owned_map: dict[tuple[str, str], int],
        harmonies_spec: list | None = None,
        harmony_weights: list[int] | None = None,
    ) -> cc.CeilingLedger:
        h_spec = harmonies_spec if harmonies_spec is not None else []
        h_w = harmony_weights if harmony_weights is not None else [1] * len(h_spec)
        return cc.CeilingLedger(
            decoded_preset=dec_light,
            forbidden_names=set(),
            harmonies_spec=h_spec,
            harmony_weights=h_w,
            base_harmony_weights=h_w,
            master_note="melody_of_lux",
            core_note_ids=["melody_of_lux"],
            core_note_freq={"melody_of_lux": 1},
            owned_levels=owned_map,
            pink_core_count=6,
            note_counts={"melody_of_lux": 25},
            coins=400,
            shop_visits=2,
            in_shop=True,
            shop_type="regular",
            shop_refresh_remaining=2,
            plus3_used=4,
            plus3_reliable=True,
            enhance_plus2_used=2,
            enhance_streak_f=0,
            obs_p=False,
            obs_q=False,
        )

    over_map = {(t0_name, t0_cores[0]): 9, (t0_name, t0_cores[1]): -2, (t0_name, t0_cores[2]): 0}
    exact_map = {(t0_name, t0_cores[0]): 6}

    cc._INVENTORY_SUMMARY_LRU.clear()
    cc._NOTE_STAGE_SUMMARY_LRU.clear()
    L_over = _build_clamped_ledger(over_map)
    L_exact = _build_clamped_ledger(exact_map)
    assert isinstance(L_over.owned_by_role[0], dict)
    assert isinstance(L_exact.owned_by_role[0], dict)
    # Cross-ledger mutation isolation for both owned_by_role and projected_notes
    L_over.owned_by_role[0]["__POISON__"] = 6
    L_over.projected_notes["__POISON__"] = 99.0
    assert "__POISON__" not in L_exact.owned_by_role[0]
    assert "__POISON__" not in L_exact.projected_notes
    L_after_poison = _build_clamped_ledger(over_map)
    assert "__POISON__" not in L_after_poison.owned_by_role[0]
    assert "__POISON__" not in L_after_poison.projected_notes

    assert L_over._cur_reg_lvs == 6
    assert L_exact._cur_reg_lvs == 6
    assert L_over.owned_by_role[0][t0_cores[0]] == 6
    assert L_over.projected_build_score == pytest.approx(L_exact.projected_build_score, abs=1e-9)

    cc._INVENTORY_SUMMARY_LRU.clear()
    L_exact_first = _build_clamped_ledger(exact_map)
    L_over_second = _build_clamped_ledger(over_map)
    assert L_exact_first._cur_reg_lvs == 6
    assert L_over_second._cur_reg_lvs == 6
    assert L_exact_first.projected_build_score == pytest.approx(L_over_second.projected_build_score, abs=1e-9)

    # _NOTE_STAGE_SUMMARY_LRU immunity against in-place harmonies_spec mutation
    mut_h_spec = [("协奏A", [(1, {"melody_of_lux": 10})])]
    L_h1 = _build_clamped_ledger(exact_map, harmonies_spec=mut_h_spec, harmony_weights=[3])
    mut_h_spec[0][1][0][1]["melody_of_lux"] = 99
    L_h2 = _build_clamped_ledger(exact_map, harmonies_spec=mut_h_spec, harmony_weights=[3])
    assert L_h1.projected_build_score - L_h2.projected_build_score == pytest.approx(120.0, abs=1e-6)


def test_tw_recognition_overlays_bag_close_fallback_and_bag_disc_discovery(monkeypatch):
    """Regression suite for TW 祕紋技能 (U+7955) mismatch, neural/note TW overlays,
    shop bag-close fallback & failed enter_shopping guard, and 5-lang bag disc discovery.
    """
    import re
    import types

    setup_standalone_paths(PROJECT_ROOT)
    from custom.climb_tower import climb_tower_melody_scan as mscan
    from custom.climb_tower.auto_tower_ex import discs as discs_mod
    from custom.climb_tower.auto_tower_ex.preset import decode_share_code, lang_ocr
    from custom.climb_tower.auto_tower_ex.shop import Universal650ShopHandler
    from custom.climb_tower.auto_tower_ex.state import Universal650State
    from custom.climb_tower_neural import note_setup_reader

    # 1. Verify real MaaFramework Resource overlays for both tw and cn
    engine = StandaloneMaaEngine(project_root=PROJECT_ROOT)
    for lg in ("tw", "cn"):
        res = engine.build_resource(lang=lg, platform="windows")
        assert res.loaded
        bag_tab = res.get_node_data("星塔_背包_打开秘纹技能_agent")
        assert bag_tab is not None
        exps = bag_tab["recognition"]["param"]["expected"]
        for sample in ("祕紋技能", "秘紋技能", "秘纹技能"):
            assert any(re.search(pat, sample) for pat in exps), f"{lg} bag tab missed {sample!r}: {exps}"
        assert any(re.search(pat, "祕紋技能") for pat in lang_ocr("disc_skills_tab", lg))

    res_tw = engine.build_resource(lang="tw", platform="windows")
    conc_node = res_tw.get_node_data("星塔_音符采集_协奏等级")
    assert conc_node is not None
    conc_exps = conc_node["recognition"]["param"]["expected"]
    for sample in ("未啟動", "未解鎖", "等級 3", "Lv.2", "已滿級", "MAX"):
        assert any(re.search(pat, sample) for pat in conc_exps), f"TW concerto level missed {sample!r}"

    bag_cnt_node = res_tw.get_node_data("星塔_音符采集_背包数量")
    assert bag_cnt_node is not None
    bag_cnt_exps = bag_cnt_node["recognition"]["param"]["expected"]
    for sample in ("未獲得", "12個", "Lv.5"):
        assert any(re.search(pat, sample) for pat in bag_cnt_exps), f"TW bag count missed {sample!r}"

    auto_run = res_tw.get_node_data("星塔_神经网络_自动前进中")
    auto_off = res_tw.get_node_data("星塔_神经网络_自动前进已关闭文字")
    assert auto_run is not None and any(re.search(p, "自動前進中") for p in auto_run["recognition"]["param"]["expected"])
    assert auto_off is not None and any(re.search(p, "自動前進") for p in auto_off["recognition"]["param"]["expected"])

    # Verify note_setup_reader._concerto_level parses official TW strings using real TW node rules
    fake_tw_ctx = types.SimpleNamespace(get_node_data=res_tw.get_node_data)
    for txt, expected_lv in (("未啟動", 0), ("未解鎖", 0), ("等級 1", 1), ("等級 3", 3), ("Lv.4", 4), ("已滿級", 5)):
        parsed = note_setup_reader._concerto_level(
            [{"text": txt, "score": 0.99, "box": [0, 0, 50, 20]}],
            context=fake_tw_ctx,
        )
        assert parsed == expected_lv, f"TW _concerto_level({txt!r}) -> {parsed}, expected {expected_lv}"

    # 2. Verify _update_current_melodies closes bag when _open_melody_detail fails (unless stopping)
    close_calls: list[object] = []
    monkeypatch.setattr(mscan, "_open_melody_detail", lambda ctx: False)
    monkeypatch.setattr(mscan, "_close_bag", lambda ctx: close_calls.append(ctx) or True)

    ctx_active = types.SimpleNamespace(tasker=types.SimpleNamespace(stopping=False))
    handler_active = Universal650ShopHandler.__new__(Universal650ShopHandler)
    handler_active.interactor = types.SimpleNamespace(context=ctx_active)
    handler_active.bag_notes_verified = True
    handler_active._update_current_melodies()
    assert close_calls == [ctx_active]
    assert handler_active.bag_notes_verified is False

    close_calls.clear()
    ctx_stopping = types.SimpleNamespace(tasker=types.SimpleNamespace(stopping=True))
    handler_stopping = Universal650ShopHandler.__new__(Universal650ShopHandler)
    handler_stopping.interactor = types.SimpleNamespace(context=ctx_stopping)
    handler_stopping._update_current_melodies()
    assert close_calls == []

    # 3. Verify read_goods_page_info aborts cleanly without blind coin/grid OCR if enter_shopping fails
    ocr_called: list[str] = []
    handler_fail = Universal650ShopHandler.__new__(Universal650ShopHandler)
    handler_fail.interactor = types.SimpleNamespace(
        context=types.SimpleNamespace(tasker=types.SimpleNamespace(stopping=False)),
        enter_shopping=lambda: False,
    )
    handler_fail.data = types.SimpleNamespace(items=["stale"], refresh_remaining=2)
    handler_fail.page_index = 0
    handler_fail._entered_shopping_ok = True
    handler_fail._update_refresh_info = lambda: ocr_called.append("refresh")
    handler_fail.update_coin = lambda: ocr_called.append("coin")
    handler_fail._update_goods_info = lambda: ocr_called.append("goods")
    handler_fail.read_goods_page_info()
    assert handler_fail._entered_shopping_ok is False
    assert handler_fail.data.items == []
    assert ocr_called == []
    assert handler_fail.page_index == 0

    # 4. Verify _discover_concertos_from_bag_image resolves TW main discs even when upstream returns id=None
    decoded_tw = decode_share_code("AAAApgAAAIUAAAB7zbAjAAYwAEFsBqGGwIwA", lang="tw")
    Universal650State.reset_session(decoded_preset=decoded_tw, forbidden_names=set())
    monkeypatch.setattr(
        note_setup_reader,
        "read_bag_skill_page",
        lambda ctx, img: {
            "main_discs": [
                {"slot": 1, "id": None, "name_zh": None, "text": "掌間星芒"},
                {"slot": 2, "id": None, "name_zh": None, "text": "冬夜後的黎明"},
                {"slot": 3, "id": None, "name_zh": None, "text": "謝幕時刻"},
            ],
            "concertos": [],
        },
    )
    ok = discs_mod._discover_concertos_from_bag_image(fake_tw_ctx, None)
    assert ok is True
    assert Universal650State.concertos_discovered is True
    assert Universal650State.discovered_discs == ["掌間星芒", "冬夜後的黎明", "謝幕時刻"]
    assert len(Universal650State.harmonies_spec) == 6
    assert len(Universal650State.harmony_weights) == 6
    assert Universal650State.master_note == "melody_of_ventus"
    assert all(not h[0].startswith("协奏#") for h in Universal650State.harmonies_spec)


def test_cross_shop_refresh_valuation_ground_truth():
    """Locked ground-truth regression tests for cross-shop refresh valuation (F5/F12/F19/F20) and cherry-pick guard."""
    setup_standalone_paths(PROJECT_ROOT)
    from dataclasses import dataclass

    from custom.climb_tower.auto_tower_ex import ceiling_core as cc
    from sim.data_loader import encode_share_code, load_team_from_share_code

    @dataclass
    class _FakeShopItem:
        internal_name: str
        price: int
        quantity: int = 0
        trekker_specified: bool = False
        bought: bool = False
        grid_num: int = 1

    # wind_top_3x981: 小禾（圣夜）/埃莉诺/杏子 (5/3/4), 3x981 main discs + 3 assist discs, heart_marks
    wind_code = encode_share_code(
        [166, 137, 123],
        [
            ([0, 1], [6, 6, 6, 0, 1, 0, 6, 0, 0, 0, 0, 6]),
            ([0, 1], [1, 6, 1, 0, 0, 0, 6, 0, 6, 0, 0, 0]),
            ([0, 1], [0, 6, 0, 6, 6, 0, 3, 0, 6, 0, 0, 0]),
        ],
        main_disc_ids=[214072, 214015, 214059],
        assist_disc_ids=[214073, 214002, 214005],
        heart_marks=[[0, 1, 2, 4, 6], [6, 8], [3, 4]],
    )
    team = load_team_from_share_code(wind_code, lang="cn")
    assert [tk.name for tk in team.trekkers] == ["小禾（圣夜）", "埃莉诺", "杏子"]
    assert team.shape == (5, 3, 4)

    t0, t1, t2 = team.trekkers
    owned_mid = {
        (t0.name, t0.lv6_cores[0]): 3,
        (t0.name, t0.lv6_cores[1]): 4,
        (t1.name, t1.lv6_cores[0]): 3,
        (t2.name, t2.lv6_cores[0]): 3,
    }
    owned_all_max: dict[tuple[str, str], int] = {}
    for tk in team.trekkers:
        for nm in tk.lv6_cores:
            owned_all_max[(tk.name, nm)] = 6
        for nm in tk.lv1_must_have:
            owned_all_max[(tk.name, nm)] = 1

    core_notes = {m: 25 for m in team.core_note_ids}

    def _make_econ(
        *,
        shop_visits: int,
        coins: int,
        refresh_remaining: int,
        owned: dict[tuple[str, str], int] = owned_mid,
        pink_core_count: int = 4,
        shop_type: str | None = None,
    ) -> cc.EconomyEngine:
        resolved_shop_type = shop_type if shop_type is not None else ("final" if shop_visits >= 4 else "regular")
        ledger = cc.CeilingLedger(
            decoded_preset=team.decoded_preset,
            forbidden_names=set(),
            harmonies_spec=list(team.harmonies_spec),
            harmony_weights=list(team.harmony_weights),
            base_harmony_weights=list(team.harmony_weights),
            master_note=team.master_melody,
            core_note_ids=list(team.core_note_ids),
            core_note_freq=dict(team.core_note_freq),
            owned_levels=dict(owned),
            pink_core_count=pink_core_count,
            note_counts=dict(core_notes),
            coins=coins,
            shop_visits=shop_visits,
            in_shop=True,
            shop_type=resolved_shop_type,
            shop_refresh_remaining=refresh_remaining,
            plus3_used=4,
            plus3_reliable=True,
            enhance_plus2_used=2,
            enhance_streak_f=0,
            obs_p=False,
            obs_q=False,
        )
        return cc.EconomyEngine(ledger)

    # 1. F5_never_refresh
    assert (
        _make_econ(shop_visits=1, coins=1200, refresh_remaining=2).should_refresh_shop(
            coins_now=1200, refresh_cost=100, refresh_remaining=2, current_enh_cost=60, f19_refreshes_done=0
        )
        is False
    )

    # 2. F12_rich_unopened_first_ref
    assert (
        _make_econ(shop_visits=2, coins=900, refresh_remaining=2).should_refresh_shop(
            coins_now=900, refresh_cost=100, refresh_remaining=2, current_enh_cost=120, f19_refreshes_done=0
        )
        is True
    )

    # 3. F12_rich_only_1_ref_left
    assert (
        _make_econ(shop_visits=2, coins=950, refresh_remaining=1).should_refresh_shop(
            coins_now=950, refresh_cost=100, refresh_remaining=1, current_enh_cost=120, f19_refreshes_done=0
        )
        is False
    )

    # 4. F12_moderate_580c_hold
    assert (
        _make_econ(shop_visits=2, coins=580, refresh_remaining=2).should_refresh_shop(
            coins_now=580, refresh_cost=100, refresh_remaining=2, current_enh_cost=120, f19_refreshes_done=0
        )
        is False
    )

    # 5. F12_all_opened_720c_hold
    econ_f12_max = _make_econ(
        shop_visits=2, coins=720, refresh_remaining=2, owned=owned_all_max, pink_core_count=6
    )
    assert econ_f12_max.ledger.total_unopened_lv6 == 0
    assert (
        econ_f12_max.should_refresh_shop(
            coins_now=720, refresh_cost=100, refresh_remaining=2, current_enh_cost=120, f19_refreshes_done=0
        )
        is False
    )

    # 6. F19_520c_first_ref_symmetric
    assert (
        _make_econ(shop_visits=3, coins=520, refresh_remaining=2).should_refresh_shop(
            coins_now=520, refresh_cost=100, refresh_remaining=2, current_enh_cost=120, f19_refreshes_done=0
        )
        is True
    )

    # 7. F19_300c_tight_hold
    assert (
        _make_econ(shop_visits=3, coins=300, refresh_remaining=2).should_refresh_shop(
            coins_now=300, refresh_cost=100, refresh_remaining=2, current_enh_cost=120, f19_refreshes_done=0
        )
        is False
    )

    # 8. F19_650c_last_ref_protected_for_F20
    assert (
        _make_econ(shop_visits=3, coins=650, refresh_remaining=1).should_refresh_shop(
            coins_now=650, refresh_cost=100, refresh_remaining=1, current_enh_cost=120, f19_refreshes_done=0
        )
        is False
    )

    # 9. F19_1150c_overflow_second_ref
    assert (
        _make_econ(shop_visits=3, coins=1150, refresh_remaining=1).should_refresh_shop(
            coins_now=1150, refresh_cost=100, refresh_remaining=1, current_enh_cost=180, f19_refreshes_done=1
        )
        is True
    )

    # 10. F20_320c_final_ref
    assert (
        _make_econ(
            shop_visits=4, shop_type="final", coins=320, refresh_remaining=1, pink_core_count=6
        ).should_refresh_shop(
            coins_now=320, refresh_cost=100, refresh_remaining=1, current_enh_cost=60, f19_refreshes_done=0
        )
        is True
    )

    # 11. F19_410c_cherry_pick_full_200c_drink
    econ_cherry = _make_econ(shop_visits=3, coins=410, refresh_remaining=2)
    shelf_full_drink = [_FakeShopItem("potential_drink", price=200, quantity=1, trekker_specified=False, grid_num=1)]
    assert (
        econ_cherry.select_best_shop_item(
            shelf_full_drink,
            coins_now=410,
            current_enh_cost=120,
            can_refresh_later=True,
            refresh_cost=100,
            f19_refreshes_done=0,
        )
        is None
    )


def test_regular_shop_refresh_reconciliation_f12_and_f19(monkeypatch):
    """Regression suite for F12/F19 regular-shop refresh pending guard and 1->0 / OCR-miss / stopping reconciliation."""
    setup_standalone_paths(PROJECT_ROOT)
    import types

    from custom.climb_tower.auto_tower_ex import shop as shop_mod
    from custom.climb_tower.auto_tower_ex.preset import decode_share_code
    from custom.climb_tower.auto_tower_ex.shop import Universal650ShopHandler
    from custom.climb_tower.auto_tower_ex.state import Universal650State
    from custom.climb_tower.climb_tower_shop.handler import ShopHandler

    decoded = decode_share_code(SAMPLE_LIGHT_721_SHARECODE, lang="cn")

    sleep_calls: list[float] = []
    save_calls: list[int] = []
    monkeypatch.setattr(shop_mod.time, "sleep", lambda sec: sleep_calls.append(sec))
    monkeypatch.setattr(
        Universal650State,
        "save_checkpoint",
        classmethod(lambda cls: save_calls.append(cls.f19_refresh_pending) or True),
    )

    def _make_handler(
        *,
        shop_visits: int,
        pending: int,
        initial_remaining: int,
        retry_reads: list[int],
        page_index: int = 2,
        f19_done: int = 0,
        stop_on_read_idx: int | None = None,
    ) -> Universal650ShopHandler:
        Universal650State.reset_session(decoded_preset=decoded, forbidden_names=set())
        Universal650State.shop_visits = shop_visits
        Universal650State.f19_refresh_pending = pending
        Universal650State.f19_refreshes_used = f19_done
        Universal650State.shop_f19_refreshes_done = f19_done

        reads_iter = iter(retry_reads)
        read_counter = {"n": 0}
        tasker = types.SimpleNamespace(stopping=False)

        def _get_rem() -> int:
            idx = read_counter["n"]
            read_counter["n"] += 1
            if stop_on_read_idx is not None and idx == stop_on_read_idx:
                tasker.stopping = True
            return next(reads_iter)

        handler = Universal650ShopHandler.__new__(Universal650ShopHandler)
        handler.interactor = types.SimpleNamespace(
            context=types.SimpleNamespace(tasker=tasker),
            screenshot=lambda: None,
            get_refresh_remaining=_get_rem,
        )
        handler.data = types.SimpleNamespace(
            shop_type="regular",
            refresh_remaining=initial_remaining,
            refresh_cost=100,
            current_coin=1200,
            current_enhancement_cost=60,
            melodies={},
        )
        handler.page_index = page_index
        handler.f19_refreshes_done = f19_done
        handler._page_tier = 2
        return handler

    # 12a. F12 refresh() records f19_refresh_pending and saves checkpoint
    monkeypatch.setattr(ShopHandler, "refresh", lambda self: None)
    sleep_calls.clear()
    save_calls.clear()
    h_ref = _make_handler(shop_visits=2, pending=0, initial_remaining=2, retry_reads=[], page_index=1)
    h_ref.refresh()
    assert Universal650State.f19_refresh_pending == 2
    assert save_calls == [2]
    assert h_ref.can_afford_refresh() is False

    # 12b. F12 (shop_visits=2) before=2 -> remaining=1: clears pending immediately without sleeping, f19_refreshes_used stays 0
    sleep_calls.clear()
    save_calls.clear()
    h1 = _make_handler(shop_visits=2, pending=2, initial_remaining=1, retry_reads=[])
    h1.reconcile_f19_refresh()
    assert sleep_calls == []
    assert h1.data.refresh_remaining == 1
    assert Universal650State.f19_refresh_pending == 0
    assert Universal650State.f19_refreshes_used == 0
    assert h1.f19_refreshes_done == 0
    assert save_calls == [0]

    # 12c. F12 (shop_visits=2) before=2, initial remaining=0 (animation miss) then retry current=1: recovers 1 & clears pending
    sleep_calls.clear()
    save_calls.clear()
    h2 = _make_handler(shop_visits=2, pending=2, initial_remaining=0, retry_reads=[1])
    h2.reconcile_f19_refresh()
    assert len(sleep_calls) == 1
    assert h2.data.refresh_remaining == 1
    assert Universal650State.f19_refresh_pending == 0
    assert Universal650State.f19_refreshes_used == 0
    assert h2.f19_refreshes_done == 0

    # 12d. F12 (shop_visits=2) before=2, page_index=2, remaining=2 then retry current=2 (missed click): keeps pending=2 -> blocks refresh
    sleep_calls.clear()
    save_calls.clear()
    h3 = _make_handler(shop_visits=2, pending=2, initial_remaining=2, retry_reads=[2], page_index=2)
    h3.reconcile_f19_refresh()
    assert h3.data.refresh_remaining == 2
    assert Universal650State.f19_refresh_pending == 2
    assert Universal650State.f19_refreshes_used == 0
    assert h3.can_afford_refresh() is False
    assert save_calls == []

    # 12e. F19 (shop_visits=3) before=1 (1->0 last refresh), initial remaining=0 then retry current=0: confirms 1->0 & increments counters
    sleep_calls.clear()
    save_calls.clear()
    h4 = _make_handler(shop_visits=3, pending=1, initial_remaining=0, retry_reads=[0], page_index=3, f19_done=1)
    h4.reconcile_f19_refresh()
    assert len(sleep_calls) == 1
    assert h4.data.refresh_remaining == 0
    assert h4.f19_refreshes_done == 2
    assert Universal650State.f19_refreshes_used == 2
    assert Universal650State.shop_f19_refreshes_done == 2
    assert Universal650State.f19_refresh_pending == 0
    assert save_calls == [0]

    # 12f. F19 (shop_visits=3) before=1, page_index=3, initial remaining=0 (1-frame OCR miss) then retries [1, 1]: keeps pending=1, no increment
    sleep_calls.clear()
    save_calls.clear()
    h5 = _make_handler(shop_visits=3, pending=1, initial_remaining=0, retry_reads=[1, 1], page_index=3, f19_done=1)
    h5.reconcile_f19_refresh()
    assert len(sleep_calls) == 2
    assert h5.data.refresh_remaining == 1
    assert Universal650State.f19_refresh_pending == 1
    assert h5.f19_refreshes_done == 1
    assert Universal650State.f19_refreshes_used == 1
    assert h5.can_afford_refresh() is False
    assert save_calls == []

    # 12g. stopping=True mid-retry: aborts without clearing f19_refresh_pending or mutating f19_refreshes_done
    sleep_calls.clear()
    save_calls.clear()
    h6 = _make_handler(
        shop_visits=3,
        pending=1,
        initial_remaining=0,
        retry_reads=[0, 0],
        page_index=3,
        f19_done=1,
        stop_on_read_idx=0,
    )
    h6.reconcile_f19_refresh()
    assert Universal650State.f19_refresh_pending == 1
    assert h6.f19_refreshes_done == 1
    assert Universal650State.f19_refreshes_used == 1
    assert save_calls == []

    # 12h. Unconfirmed oscillating reads on before=1 ([1, 0]) and persistent 0 on before=2 ([0, 0]) fail closed
    h7 = _make_handler(shop_visits=3, pending=1, initial_remaining=0, retry_reads=[1, 0], page_index=3, f19_done=1)
    h7.reconcile_f19_refresh()
    assert h7.data.refresh_remaining == 0
    assert Universal650State.f19_refresh_pending == 1
    assert h7.f19_refreshes_done == 1
    assert h7.can_afford_refresh() is False

    h8 = _make_handler(shop_visits=2, pending=2, initial_remaining=0, retry_reads=[0, 0], page_index=2)
    h8.reconcile_f19_refresh()
    assert h8.data.refresh_remaining == 0
    assert Universal650State.f19_refresh_pending == 2
    assert h8.can_afford_refresh() is False


def test_challenger_round1_defects_1_to_6_regression(tmp_path: Path, monkeypatch):
    """Regression suite covering all 6 Round-1 Challenger defects (F12 checkpoint, buy-plan guard,
    refresh_cost=-1, shop_refresh_remaining_last sync, exact lambda order-independence, and _LEDGER_LRU_CACHE).
    """
    setup_standalone_paths(PROJECT_ROOT)
    import types
    from dataclasses import dataclass

    import numpy as np

    from custom.climb_tower.auto_tower_ex import ceiling_core as cc
    from custom.climb_tower.auto_tower_ex import shop as shop_mod
    from custom.climb_tower.auto_tower_ex.shop import Universal650ShopHandler
    from custom.climb_tower.auto_tower_ex.state import Universal650State
    from custom.climb_tower.climb_tower_potential.context import Trekker
    from custom.climb_tower.climb_tower_potential.state import OwnedPotential, State
    from sim.data_loader import encode_share_code, load_team_from_share_code

    @dataclass
    class _FakeShopItem:
        internal_name: str
        price: int
        quantity: int = 1
        trekker_specified: bool = False
        bought: bool = False
        grid_num: int = 1

    wind_code = encode_share_code(
        [166, 137, 123],
        [
            ([0, 1], [6, 6, 6, 0, 1, 0, 6, 0, 0, 0, 0, 6]),
            ([0, 1], [1, 6, 1, 0, 0, 0, 6, 0, 6, 0, 0, 0]),
            ([0, 1], [0, 6, 0, 6, 6, 0, 3, 0, 6, 0, 0, 0]),
        ],
        main_disc_ids=[214072, 214015, 214059],
        assist_disc_ids=[214073, 214002, 214005],
        heart_marks=[[0, 1, 2, 4, 6], [6, 8], [3, 4]],
    )
    team = load_team_from_share_code(wind_code, lang="cn")
    t0, t1, t2 = team.trekkers

    # Defect 1: F12 checkpoint save/reset/restore roundtrip preserves f19_refresh_pending == 2
    cp_log = tmp_path / "f12_pending_cp.txt"
    State.reset()
    Universal650State.reset_session(
        decoded_preset=team.decoded_preset,
        forbidden_names=set(),
        log_file_path=str(cp_log),
        enable_ceiling_core=True,
    )
    Universal650State.shop_visits = 2
    Universal650State.shop_stage = "in_shop"
    Universal650State.shop_visit_type = "regular"
    Universal650State.f19_refresh_pending = 2
    assert Universal650State.save_checkpoint() is True

    Universal650State.reset_run()
    assert Universal650State.f19_refresh_pending == 0
    assert Universal650State.try_restore_checkpoint() is True
    assert Universal650State.shop_visits == 2
    assert Universal650State.shop_stage == "in_shop"
    assert Universal650State.f19_refresh_pending == 2

    # Defect 2 & Defect 4: _buy_plan_generator respects f19_refresh_pending and un-clamped refresh_cost == -1
    def _setup_wind_runtime(*, shop_visits: int, pending: int, f19_done: int = 0) -> None:
        State.reset()
        Universal650State.reset_session(
            decoded_preset=team.decoded_preset,
            forbidden_names=set(),
            enable_ceiling_core=True,
        )
        Universal650State.set_discovered_concertos(
            list(team.main_disc_names),
            list(team.harmonies_spec),
            disc_ids=list(team.main_disc_ids),
        )
        Universal650State.shop_visits = shop_visits
        Universal650State.shop_stage = "in_shop"
        Universal650State.shop_visit_type = "final" if shop_visits >= 4 else "regular"
        Universal650State.f19_refresh_pending = pending
        Universal650State.f19_refreshes_used = f19_done
        Universal650State.shop_f19_refreshes_done = f19_done
        Universal650State.new_plus3_count = 4
        Universal650State.enhance_plus2_count = 2
        Universal650State.note_counts = {m: 25 for m in team.core_note_ids}
        empty_img = np.array([])
        for si, tk in enumerate(team.trekkers):
            t_obj = Trekker(index=si, image=empty_img, name=tk.name, is_main=(si == 0))
            pink_n = 2 if si < 2 else 0
            for p_nm in tk.pink_cores[:pink_n]:
                State.owned_potentials.potentials.append(
                    OwnedPotential(name=p_nm, level=1, recommended_level=-1, trekker=t_obj, rarity="core")
                )
        State.owned_potentials.potentials.extend(
            [
                OwnedPotential(t0.lv6_cores[0], 3, 6, Trekker(0, empty_img, t0.name, True), "common"),
                OwnedPotential(t0.lv6_cores[1], 4, 6, Trekker(0, empty_img, t0.name, True), "common"),
                OwnedPotential(t1.lv6_cores[0], 3, 6, Trekker(1, empty_img, t1.name, False), "common"),
                OwnedPotential(t2.lv6_cores[0], 3, 6, Trekker(2, empty_img, t2.name, False), "common"),
            ]
        )

    def _first_buy_target(
        *,
        shop_visits: int,
        shop_type: str,
        coins: int,
        ref_rem: int,
        ref_cost: int,
        enh_cost: int,
        pending: int,
        f19_done: int = 0,
    ):
        _setup_wind_runtime(shop_visits=shop_visits, pending=pending, f19_done=f19_done)
        drink = _FakeShopItem("potential_drink", price=200, quantity=1, trekker_specified=False, grid_num=1)
        handler = Universal650ShopHandler.__new__(Universal650ShopHandler)
        handler.interactor = types.SimpleNamespace(
            context=types.SimpleNamespace(tasker=types.SimpleNamespace(stopping=False))
        )
        handler.data = types.SimpleNamespace(
            shop_type=shop_type,
            current_coin=coins,
            refresh_remaining=ref_rem,
            refresh_cost=ref_cost,
            current_enhancement_cost=enh_cost,
            items=[drink],
            melodies={},
        )
        handler.f19_refreshes_done = f19_done
        plan = next(handler._buy_plan_generator(), None)
        return plan.target_item if plan is not None else None

    # F12 (720c): unblocked skips 200c drink to preserve refresh; pending>0 buys 200c drink
    assert _first_buy_target(
        shop_visits=2, shop_type="regular", coins=720, ref_rem=2, ref_cost=100, enh_cost=120, pending=0
    ) is None
    picked_f12 = _first_buy_target(
        shop_visits=2, shop_type="regular", coins=720, ref_rem=2, ref_cost=100, enh_cost=120, pending=2
    )
    assert picked_f12 is not None and picked_f12.internal_name == "potential_drink"

    # F19 (410c, 2 ref left) and F19 (920c, 1 ref left): unblocked skips 200c drink; pending>0 buys 200c drink
    assert _first_buy_target(
        shop_visits=3, shop_type="regular", coins=410, ref_rem=2, ref_cost=100, enh_cost=120, pending=0
    ) is None
    picked_f19_a = _first_buy_target(
        shop_visits=3, shop_type="regular", coins=410, ref_rem=2, ref_cost=100, enh_cost=120, pending=2
    )
    assert picked_f19_a is not None and picked_f19_a.internal_name == "potential_drink"

    assert _first_buy_target(
        shop_visits=3, shop_type="regular", coins=920, ref_rem=1, ref_cost=100, enh_cost=120, pending=0
    ) is None
    picked_f19_b = _first_buy_target(
        shop_visits=3, shop_type="regular", coins=920, ref_rem=1, ref_cost=100, enh_cost=120, pending=1
    )
    assert picked_f19_b is not None and picked_f19_b.internal_name == "potential_drink"

    # F20 (200c, refresh_remaining=1, refresh_cost=-1): negative refresh_cost is NOT clamped to 0, enters final knapsack & buys 200c drink
    # (Whereas a clamped refresh_cost=0 would trigger will_refresh=True and skip the 200c drink!)
    assert _first_buy_target(
        shop_visits=4, shop_type="final", coins=200, ref_rem=1, ref_cost=0, enh_cost=260, pending=0
    ) is None
    picked_f20 = _first_buy_target(
        shop_visits=4, shop_type="final", coins=200, ref_rem=1, ref_cost=-1, enh_cost=260, pending=0
    )
    assert picked_f20 is not None and picked_f20.internal_name == "potential_drink"

    # Defect 3: reconcile_f19_refresh syncs Universal650State.shop_refresh_remaining_last on all update paths
    monkeypatch.setattr(shop_mod.time, "sleep", lambda _sec: None)
    monkeypatch.setattr(Universal650State, "save_checkpoint", classmethod(lambda cls: True))

    def _run_reconcile(*, shop_visits: int, pending: int, initial_rem: int, retries: list[int], start_last: int):
        Universal650State.reset_session(decoded_preset=team.decoded_preset, forbidden_names=set())
        Universal650State.shop_visits = shop_visits
        Universal650State.f19_refresh_pending = pending
        Universal650State.shop_refresh_remaining_last = start_last
        reads = iter(retries)
        h = Universal650ShopHandler.__new__(Universal650ShopHandler)
        h.interactor = types.SimpleNamespace(
            context=types.SimpleNamespace(tasker=types.SimpleNamespace(stopping=False)),
            screenshot=lambda: None,
            get_refresh_remaining=lambda: next(reads),
        )
        h.data = types.SimpleNamespace(shop_type="regular", refresh_remaining=initial_rem)
        h.page_index = 2
        h.f19_refreshes_done = 0
        h.reconcile_f19_refresh()
        return h.data.refresh_remaining, Universal650State.shop_refresh_remaining_last

    assert _run_reconcile(shop_visits=2, pending=2, initial_rem=0, retries=[1], start_last=0) == (1, 1)
    assert _run_reconcile(shop_visits=3, pending=1, initial_rem=0, retries=[0], start_last=2) == (0, 0)
    assert _run_reconcile(shop_visits=3, pending=1, initial_rem=0, retries=[1, 0], start_last=2) == (0, 0)
    assert _run_reconcile(shop_visits=2, pending=2, initial_rem=0, retries=[0, 0], start_last=2) == (0, 0)

    # Defect 6A: Exact bit-identical order-independence of CeilingLedger(...).lambda_coin (400 then 410 == cold 410)
    owned_mid = {
        (t0.name, t0.lv6_cores[0]): 3,
        (t0.name, t0.lv6_cores[1]): 4,
        (t1.name, t1.lv6_cores[0]): 3,
        (t2.name, t2.lv6_cores[0]): 3,
    }
    core_notes = {m: 25 for m in team.core_note_ids}

    def _build_direct_ledger(coins: int) -> cc.CeilingLedger:
        return cc.CeilingLedger(
            decoded_preset=team.decoded_preset,
            forbidden_names=set(),
            harmonies_spec=list(team.harmonies_spec),
            harmony_weights=list(team.harmony_weights),
            base_harmony_weights=list(team.harmony_weights),
            master_note=team.master_melody,
            core_note_ids=list(team.core_note_ids),
            core_note_freq=dict(team.core_note_freq),
            owned_levels=dict(owned_mid),
            pink_core_count=4,
            note_counts=dict(core_notes),
            coins=coins,
            shop_visits=3,
            in_shop=True,
            shop_type="regular",
            shop_refresh_remaining=2,
            plus3_used=4,
            plus3_reliable=True,
            enhance_plus2_used=2,
            enhance_streak_f=0,
            obs_p=False,
            obs_q=False,
        )

    def _clear_all_cc_lru() -> None:
        cc._GLOBAL_ROLE_MAX3_LRU.clear()
        cc._LAMBDA_COIN_LRU.clear()
        cc._NOTE5_VAL_LRU.clear()
        cc._LAMBDA_BUCKETS_LRU.clear()

    _clear_all_cc_lru()
    _ = _build_direct_ledger(400).lambda_coin
    lam_410_warm = _build_direct_ledger(410).lambda_coin
    _clear_all_cc_lru()
    lam_410_cold = _build_direct_ledger(410).lambda_coin
    assert lam_410_warm == lam_410_cold

    # Defect 6B: _LEDGER_LRU_CACHE distinguishes mutated harmonies_spec thresholds & core note metadata
    cc._LEDGER_LRU_CACHE.clear()
    _setup_wind_runtime(shop_visits=2, pending=0)
    Universal650State.harmonies_spec = [
        ("测试协奏A", [(1, {"melody_of_ventus": 10}), (2, {"melody_of_ventus": 30})]),
    ]
    Universal650State.harmony_weights = [3]
    Universal650State.base_harmony_weights = [3]
    Universal650State.core_note_ids = ["melody_of_ventus"]
    Universal650State.core_note_freq = {"melody_of_ventus": 1}
    Universal650State.note_counts = {"melody_of_ventus": 22}

    L_thr1 = cc.build_ledger_from_runtime_state(coins=600, in_shop=True, shop_type="regular", shop_refresh_remaining=1)
    val_thr1 = cc.EconomyEngine(L_thr1).note_pack_value("melody_of_ventus", 5)

    # Mutate Lv.2 threshold in place (same harmony name, same Lv.1 threshold!)
    Universal650State.harmonies_spec[0][1][1][1]["melody_of_ventus"] = 75
    L_thr2 = cc.build_ledger_from_runtime_state(coins=600, in_shop=True, shop_type="regular", shop_refresh_remaining=1)
    val_thr2 = cc.EconomyEngine(L_thr2).note_pack_value("melody_of_ventus", 5)
    assert L_thr2 is not L_thr1
    assert val_thr2 != val_thr1

    # Mutate core_note_ids / core_note_freq with identical harmonies_spec -> distinct ledger entry
    Universal650State.core_note_ids = ["melody_of_ventus", "melody_of_skill"]
    Universal650State.core_note_freq = {"melody_of_ventus": 1, "melody_of_skill": 2}
    L_meta = cc.build_ledger_from_runtime_state(coins=600, in_shop=True, shop_type="regular", shop_refresh_remaining=1)
    assert L_meta is not L_thr2
    assert L_meta.core_note_ids == ("melody_of_ventus", "melody_of_skill")
    assert L_meta.core_note_freq["melody_of_skill"] == 2


def test_challenger_round2_role_max_lru_exactness():
    """Regression suite for Round-2 _GLOBAL_ROLE_MAX3_LRU exactness under rare/common cap draws and owned optionals."""
    setup_standalone_paths(PROJECT_ROOT)
    from custom.climb_tower.auto_tower_ex import ceiling_core as cc
    from sim.data_loader import load_team_from_share_code

    # Part A: balanced_444 with c_0 = 6 >= tau = 6, u_0 = 3 (all 3 upgradables common, 0 upgradable rare),
    # plus3_used = 5, high notes = 99 -> rare/common draws still roll new 0->3 cards and depend on _plus3_opp_cost.
    team_b = load_team_from_share_code("balanced_444", lang="cn")
    t0_b = team_b.trekkers[0]
    comm_0 = [nm for nm in t0_b.all_normals if nm not in t0_b.rare_normals]
    assert len(comm_0) >= 6
    owned_b: dict[tuple[str, str], int] = {}
    for nm in comm_0[:3]:
        owned_b[(t0_b.name, nm)] = 3
    for nm in comm_0[3:6]:
        owned_b[(t0_b.name, nm)] = 6
    high_notes_b = {m: 99 for m in team_b.core_note_ids}

    def _make_b_ledger(coins: int) -> cc.CeilingLedger:
        return cc.CeilingLedger(
            decoded_preset=team_b.decoded_preset,
            forbidden_names=set(),
            harmonies_spec=list(team_b.harmonies_spec),
            harmony_weights=list(team_b.harmony_weights),
            base_harmony_weights=list(team_b.harmony_weights),
            master_note=team_b.master_melody,
            core_note_ids=list(team_b.core_note_ids),
            core_note_freq=dict(team_b.core_note_freq),
            owned_levels=dict(owned_b),
            pink_core_count=6,
            note_counts=dict(high_notes_b),
            coins=coins,
            shop_visits=3,
            in_shop=True,
            shop_type="regular",
            shop_refresh_remaining=1,
            plus3_used=5,
            plus3_reliable=True,
            enhance_plus2_used=2,
            enhance_streak_f=0,
            obs_p=False,
            obs_q=False,
        )

    L_b_lo = _make_b_ledger(100)
    L_b_hi = _make_b_ledger(1800)
    assert L_b_hi.role_reg_counts[0] == 6 and L_b_hi.role_upgradable_counts[0] == 3
    assert L_b_lo._plus3_opp_cost != L_b_hi._plus3_opp_cost

    for rmode in ("rare", "common"):
        cc._GLOBAL_ROLE_MAX3_LRU.clear()
        ev_lo = _make_b_ledger(100).pot_engine.expected_screen_value(
            role_mode="main", rarity_mode=rmode, use_live_pity=False
        )
        ev_hi_warm = _make_b_ledger(1800).pot_engine.expected_screen_value(
            role_mode="main", rarity_mode=rmode, use_live_pity=False
        )
        cc._GLOBAL_ROLE_MAX3_LRU.clear()
        ev_hi_cold = _make_b_ledger(1800).pot_engine.expected_screen_value(
            role_mode="main", rarity_mode=rmode, use_live_pity=False
        )
        assert ev_hi_warm == ev_hi_cold
        if rmode == "rare":
            assert ev_hi_cold != ev_lo

    # Symmetric check for rarity_mode="common": c_0 = 6, u_0 = 3 (2 upgradable rare + 1 upgradable common -> n_old_comm=1 < 3)
    rare_0 = list(t0_b.rare_normals)
    assert len(rare_0) == 3
    owned_b_comm: dict[tuple[str, str], int] = {
        (t0_b.name, rare_0[0]): 3,
        (t0_b.name, rare_0[1]): 3,
        (t0_b.name, comm_0[0]): 3,
        (t0_b.name, comm_0[1]): 6,
        (t0_b.name, comm_0[2]): 6,
        (t0_b.name, comm_0[3]): 6,
    }

    def _make_b_comm_ledger(coins: int) -> cc.CeilingLedger:
        return cc.CeilingLedger(
            decoded_preset=team_b.decoded_preset,
            forbidden_names=set(),
            harmonies_spec=list(team_b.harmonies_spec),
            harmony_weights=list(team_b.harmony_weights),
            base_harmony_weights=list(team_b.harmony_weights),
            master_note=team_b.master_melody,
            core_note_ids=list(team_b.core_note_ids),
            core_note_freq=dict(team_b.core_note_freq),
            owned_levels=dict(owned_b_comm),
            pink_core_count=6,
            note_counts=dict(high_notes_b),
            coins=coins,
            shop_visits=3,
            in_shop=True,
            shop_type="regular",
            shop_refresh_remaining=1,
            plus3_used=5,
            plus3_reliable=True,
            enhance_plus2_used=2,
            enhance_streak_f=0,
            obs_p=False,
            obs_q=False,
        )

    cc._GLOBAL_ROLE_MAX3_LRU.clear()
    ev_c_lo = _make_b_comm_ledger(100).pot_engine.expected_screen_value(
        role_mode="main", rarity_mode="common", use_live_pity=False
    )
    ev_c_warm = _make_b_comm_ledger(1800).pot_engine.expected_screen_value(
        role_mode="main", rarity_mode="common", use_live_pity=False
    )
    cc._GLOBAL_ROLE_MAX3_LRU.clear()
    ev_c_cold = _make_b_comm_ledger(1800).pot_engine.expected_screen_value(
        role_mode="main", rarity_mode="common", use_live_pity=False
    )
    assert ev_c_warm == ev_c_cold
    assert ev_c_cold != ev_c_lo

    # Part B: Role owning an optional with ShareCode target Lv.2 already at Lv.3 (< 6, still upgradeable 3->4)
    team_d = load_team_from_share_code("dark_5note", lang="cn")
    t0_d = team_d.trekkers[0]
    assert t0_d.optionals and t0_d.optionals[0][1] == 2
    opt_d_nm = t0_d.optionals[0][0]
    owned_d: dict[tuple[str, str], int] = {(t0_d.name, nm): 6 for nm in t0_d.lv6_cores}
    owned_d[(t0_d.name, opt_d_nm)] = 3
    high_notes_d = {m: 99 for m in team_d.core_note_ids}

    def _make_d_ledger(coins: int) -> cc.CeilingLedger:
        return cc.CeilingLedger(
            decoded_preset=team_d.decoded_preset,
            forbidden_names=set(),
            harmonies_spec=list(team_d.harmonies_spec),
            harmony_weights=list(team_d.harmony_weights),
            base_harmony_weights=list(team_d.harmony_weights),
            master_note=team_d.master_melody,
            core_note_ids=list(team_d.core_note_ids),
            core_note_freq=dict(team_d.core_note_freq),
            owned_levels=dict(owned_d),
            pink_core_count=6,
            note_counts=dict(high_notes_d),
            coins=coins,
            shop_visits=3,
            in_shop=True,
            shop_type="regular",
            shop_refresh_remaining=1,
            plus3_used=4,
            plus3_reliable=True,
            enhance_plus2_used=2,
            enhance_streak_f=0,
            obs_p=False,
            obs_q=False,
        )

    L_d_lo = _make_d_ledger(100)
    L_d_hi = _make_d_ledger(1800)
    assert L_d_lo.opt_retention_prob != L_d_hi.opt_retention_prob

    cc._GLOBAL_ROLE_MAX3_LRU.clear()
    ev_d_lo = _make_d_ledger(100).pot_engine.expected_screen_value(
        role_mode="main", rarity_mode="regular", use_live_pity=False
    )
    ev_d_warm = _make_d_ledger(1800).pot_engine.expected_screen_value(
        role_mode="main", rarity_mode="regular", use_live_pity=False
    )
    cc._GLOBAL_ROLE_MAX3_LRU.clear()
    ev_d_cold = _make_d_ledger(1800).pot_engine.expected_screen_value(
        role_mode="main", rarity_mode="regular", use_live_pity=False
    )
    assert ev_d_warm == ev_d_cold
    assert ev_d_cold != ev_d_lo


def test_persistent_arena_watermark_per_preset_and_top1_mode(tmp_path: Path):
    """Verify cross-session arena watermark persistence, K=1 single-god-roll mode, per-preset isolation, and reset."""
    setup_standalone_paths(PROJECT_ROOT)
    import json

    from custom.climb_tower.auto_tower_ex.preset import decode_share_code
    from custom.climb_tower.auto_tower_ex.state import Universal650State
    from runtime.maa_engine import RunConfig, build_pipeline_override
    from sim.data_loader import BENCHMARK_PRESETS

    fire_code = str(BENCHMARK_PRESETS["balanced_444"]["code"])
    water_code = str(BENCHMARK_PRESETS["water_553"]["code"])
    dec_fire = decode_share_code(fire_code, lang="cn")
    dec_water = decode_share_code(water_code, lang="cn")
    wm_file = tmp_path / "user_data" / "arena_watermarks.json"

    # 1. Default RunConfig keeps persist_arena_watermark=False and clamps keep_top_k to 1..15
    cfg0 = RunConfig(preset_code=fire_code, keep_top_k=1)
    assert cfg0.persist_arena_watermark is False
    ov0 = build_pipeline_override(cfg0, PROJECT_ROOT)
    att0 = ov0["星塔_入口_agent"]["attach"]
    assert att0["persist_arena_watermark"] is False
    assert att0["keep_top_k"] == 1

    cfg1 = RunConfig(
        preset_code=fire_code,
        keep_top_k=1,
        persist_arena_watermark=True,
        arena_watermark_path=str(wm_file),
    )
    att1 = build_pipeline_override(cfg1, PROJECT_ROOT)["星塔_入口_agent"]["attach"]
    assert att1["persist_arena_watermark"] is True
    assert att1["arena_watermark_path"] == str(wm_file)

    def _q(u: float, *, reliable: bool = True, missing_pinks: int = 0) -> dict:
        return {
            "reliable_for_cull": reliable,
            "missing_pinks": missing_pinks,
            "post_edit_utility": u,
        }

    # 2. Session 1 with persist=True & K=1: first record sets #1, weaker run decomposes, stronger run replaces #1
    Universal650State.reset_session(
        decoded_preset=dec_fire,
        forbidden_names=set(),
        enable_auto_decompose=True,
        keep_top_k=1,
        enable_auto_favorite=True,
        enable_auto_unlock_ordinary=True,
        persist_arena_watermark=True,
        arena_watermark_path=str(wm_file),
    )
    assert Universal650State.session_kept_utilities == []
    assert Universal650State.session_best_utility is None

    d1 = Universal650State.decide_settlement_action(_q(108.5))
    assert d1["action"] == "keep" and d1["is_new_best"] is True and d1["should_favorite"] is True
    assert "历史首张" in d1["reason"]
    Universal650State.commit_kept_settlement(_q(108.5))

    d2 = Universal650State.decide_settlement_action(_q(106.0))
    assert d2["action"] == "decompose" and "历史前1水线" in d2["reason"]

    # Unreliable run must NOT decompose or pollute persisted watermark
    d_bad = Universal650State.decide_settlement_action(_q(150.0, reliable=False))
    assert d_bad["action"] == "keep" and d_bad["should_favorite"] is False
    Universal650State.commit_kept_settlement(_q(150.0, reliable=False))
    assert Universal650State.session_best_utility == 108.5

    # 3. Session 2 restarts fresh process state with persist=True -> inherits #1=108.5 immediately!
    Universal650State.reset_session(
        decoded_preset=dec_fire,
        forbidden_names=set(),
        enable_auto_decompose=True,
        keep_top_k=1,
        enable_auto_favorite=True,
        persist_arena_watermark=True,
        arena_watermark_path=str(wm_file),
    )
    assert Universal650State.session_kept_utilities == [108.5]
    assert Universal650State.session_best_utility == 108.5

    # First run of Session 2 below 108.5 is decomposed (no free filler slots!)
    assert Universal650State.decide_settlement_action(_q(108.0))["action"] == "decompose"
    # New record breaking 108.5 is kept, favorited, and persisted
    d_break = Universal650State.decide_settlement_action(_q(114.2))
    assert d_break["action"] == "keep" and d_break["is_new_best"] is True and d_break["should_favorite"] is True
    assert "刷新历史最佳" in d_break["reason"]
    Universal650State.commit_kept_settlement(_q(114.2))

    # Switching K=1 -> K=3 loads both kept records [114.2, 108.5]
    Universal650State.reset_session(
        decoded_preset=dec_fire,
        forbidden_names=set(),
        enable_auto_decompose=True,
        keep_top_k=3,
        persist_arena_watermark=True,
        arena_watermark_path=str(wm_file),
    )
    assert Universal650State.session_kept_utilities == [114.2, 108.5]
    assert Universal650State.session_best_utility == 114.2

    # 4. Per-preset isolation: different ShareCode, forbidden list, or harmony override starts fresh
    Universal650State.reset_session(
        decoded_preset=dec_water,
        forbidden_names=set(),
        enable_auto_decompose=True,
        keep_top_k=1,
        persist_arena_watermark=True,
        arena_watermark_path=str(wm_file),
    )
    assert Universal650State.session_kept_utilities == []
    Universal650State.commit_kept_settlement(_q(99.0))

    Universal650State.reset_session(
        decoded_preset=dec_fire,
        forbidden_names=set(),
        harmony_overrides={"红枫漫舞": "boost"},
        enable_auto_decompose=True,
        keep_top_k=1,
        persist_arena_watermark=True,
        arena_watermark_path=str(wm_file),
    )
    assert Universal650State.session_kept_utilities == []

    # 5. persist=False resets Top-K culling per session, while auto-favorite ALWAYS compares against historical #1!
    Universal650State.reset_session(
        decoded_preset=dec_fire,
        forbidden_names=set(),
        enable_auto_decompose=True,
        keep_top_k=3,
        enable_auto_favorite=True,
        enable_auto_unlock_ordinary=True,
        persist_arena_watermark=False,
        arena_watermark_path=str(wm_file),
    )
    assert Universal650State.session_kept_utilities == []
    assert Universal650State.session_best_utility == 114.2

    # Run 1 below historical #1 (110.0 < 114.2): kept by fresh session Top-3, NOT favorited, unlocked, disk unchanged
    d_sub = Universal650State.decide_settlement_action(_q(110.0))
    assert d_sub["action"] == "keep"
    assert d_sub["is_new_best"] is False
    assert d_sub["should_favorite"] is False
    assert d_sub["should_unlock"] is True
    assert "未破历史#1" in d_sub["reason"]
    Universal650State.commit_kept_settlement(_q(110.0))

    fire_key = Universal650State.build_arena_preset_key(fire_code, set(), {})
    water_key = Universal650State.build_arena_preset_key(water_code, set(), {})
    loaded_fire = Universal650State.load_arena_watermark_entry(wm_file, fire_key)
    assert loaded_fire is not None
    assert loaded_fire["best_utility"] == 114.2
    assert loaded_fire["kept_utilities"] == [114.2, 108.5]  # persist=False did NOT alter persisted Top-K list!

    # Run 2 beating historical #1 (119.5 > 114.2): favorited, stays locked, updates persisted historical #1!
    d_new = Universal650State.decide_settlement_action(_q(119.5))
    assert d_new["action"] == "keep"
    assert d_new["is_new_best"] is True
    assert d_new["should_favorite"] is True
    assert d_new["should_unlock"] is False
    assert "刷新历史最佳" in d_new["reason"]
    Universal650State.commit_kept_settlement(_q(119.5))
    loaded_fire2 = Universal650State.load_arena_watermark_entry(wm_file, fire_key)
    assert loaded_fire2 is not None
    assert loaded_fire2["best_utility"] == 119.5
    assert loaded_fire2["kept_utilities"] == [114.2, 108.5]

    # Switching back to persist=True with K=1 enforces the updated historical #1 (119.5) immediately
    Universal650State.reset_session(
        decoded_preset=dec_fire,
        forbidden_names=set(),
        enable_auto_decompose=True,
        keep_top_k=1,
        persist_arena_watermark=True,
        arena_watermark_path=str(wm_file),
    )
    assert Universal650State.session_kept_utilities == [119.5]
    assert Universal650State.session_best_utility == 119.5
    assert Universal650State.decide_settlement_action(_q(118.0))["action"] == "decompose"

    # 6. Clear fire preset only -> water preset stays intact
    assert Universal650State.clear_arena_watermark_entry(wm_file, fire_key) is True
    assert Universal650State.load_arena_watermark_entry(wm_file, fire_key) is None
    loaded_water = Universal650State.load_arena_watermark_entry(wm_file, water_key)
    assert loaded_water is not None and loaded_water["best_utility"] == 99.0

    # 7. Incompatible utility_version is ignored safely
    raw_store = json.loads(wm_file.read_text(encoding="utf-8"))
    raw_store["presets"][water_key]["utility_version"] = 999
    wm_file.write_text(json.dumps(raw_store), encoding="utf-8")
    assert Universal650State.load_arena_watermark_entry(wm_file, water_key) is None


def test_adb_discovery_registry_fallback_and_stale_win32_hwnd_recovery(
    tmp_path: Path, monkeypatch
):
    """discover_adb_devices falls back to known emulator ADB binaries when default scan misses elevated emulators."""
    from types import SimpleNamespace

    from runtime import maa_engine as eng_mod
    from runtime.maa_engine import RunConfig, StandaloneMaaEngine

    fake_adb = tmp_path / "HD-Adb.exe"
    fake_adb.write_bytes(b"")

    def _fake_find_adb(*, specified_adb=None):
        if specified_adb is None:
            return []
        if str(specified_adb) == str(fake_adb):
            return [
                SimpleNamespace(
                    name="BlueStacks",
                    adb_path=fake_adb,
                    address="127.0.0.1:5555",
                    screencap_methods=123,
                    input_methods=456,
                    config={"extras": {}},
                )
            ]
        return []

    monkeypatch.setattr(eng_mod.Toolkit, "find_adb_devices", staticmethod(_fake_find_adb))
    monkeypatch.setattr(eng_mod, "_discover_known_emulator_adb_paths", lambda: [fake_adb])

    engine = StandaloneMaaEngine(project_root=PROJECT_ROOT)
    monkeypatch.setattr(engine, "_ensure_toolkit_init", lambda: None)

    devices = engine.discover_adb_devices()
    assert len(devices) == 1
    assert devices[0]["address"] == "127.0.0.1:5555"
    assert devices[0]["adb_path"] == str(fake_adb)

    captured: dict = {}

    class _FakeAdbController:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(eng_mod, "AdbController", _FakeAdbController)

    # Stale numeric Win32 HWND ("528010") left over when switching to ADB must recover to discovered device!
    cfg = RunConfig(controller_type="adb", hwnd_or_addr="528010", adb_path="")
    engine.build_controller(cfg)
    assert captured["address"] == "127.0.0.1:5555"
    assert captured["adb_path"] == str(fake_adb)
    assert captured["screencap_methods"] == 123
    assert captured["input_methods"] == 456


def test_runtime_stall_fixes_dialogue_choice_and_explore_regex_and_decompose_cooldown(monkeypatch):
    """Regression tests for both overnight BlueStacks stalls:
    1) Main climb loop includes [JumpBack]星塔_节点_进入对话选择_agent (after shop).
    2) 星塔_星塔探索按钮_agent regex matches real button text (incl. '星塔探索+') and rejects modal descriptions.
    3) decompose_settlement_record enforces post-confirm cooldown so slow fade-outs never double-click trash
       onto 研究预览, retries if confirm genuinely missed, and self-heals accidental 研究预览 popups.
    """
    from types import SimpleNamespace

    setup_standalone_paths(PROJECT_ROOT)
    from custom.climb_tower.auto_tower_ex import abort as abort_mod

    # 1. Pipeline flow checks across override, task JSON, base JSON, and KR overlay JSON
    choice_jump = "[JumpBack]星塔_节点_进入对话选择_agent"
    override_next = build_pipeline_override(RunConfig(), project_root=PROJECT_ROOT)["星塔_爬塔流程_agent"]["next"]
    assert choice_jump in override_next
    assert override_next.index("星塔_节点_进入商店_agent") < override_next.index(choice_jump)

    task_json = json.loads(
        (PROJECT_ROOT / "files" / "interface" / "tasks" / "climb_tower_universal650.json").read_text(encoding="utf-8")
    )
    task_next = task_json["task"][0]["pipeline_override"]["星塔_爬塔流程_agent"]["next"]
    assert choice_jump in task_next
    assert task_next.index("星塔_节点_进入商店_agent") < task_next.index(choice_jump)

    for rel_p in (
        "resources/base/pipeline/climb_tower/climb_tower_agent.json",
        "resources/kr/pipeline/climb_tower/climb_tower_agent.json",
    ):
        raw_txt = (PROJECT_ROOT / rel_p).read_text(encoding="utf-8")
        # Strip // line comments present in upstream pipeline JSON
        clean_txt = re.sub(r"(?m)^\s*//.*$", "", raw_txt)
        flow_next = json.loads(clean_txt)["星塔_爬塔流程_agent"]["next"]
        assert choice_jump in flow_next
        assert flow_next.index("星塔_节点_进入商店_agent") < flow_next.index(choice_jump)

    # 2. Anchored regex check across all 5 language overlays (rejects modal description sentences)
    region_cases = [
        ("base", ["星塔探索", "星塔探索+"], ["及以上的星塔探索中，「辉光的奇迹」强化为在实际选", "星塔探索获取征途票根数量增加200%"]),
        ("tw", ["星塔探索", "星塔探索+"], ["難度8及以上的星塔探索中，強化效果"]),
        ("en", ["Ascension", "Ascension+"], ["In Ascension Difficulty 8 or above, Miracle triggers"]),
        ("jp", ["星ノ塔探索", "星ノ塔探索+"], ["難易度8以上の星ノ塔探索で効果が強化される"]),
        ("kr", ["별의 탑 탐색", "별의탑탐색+"], ["난이도 8 이상의 별의 탑 탐색에서 효과가 강화됩니다"]),
    ]
    for region, good_texts, bad_texts in region_cases:
        prep_json = json.loads(
            (PROJECT_ROOT / "resources" / region / "pipeline" / "climb_tower" / "climb_tower_agent_preparation.json")
            .read_text(encoding="utf-8")
        )
        patterns = prep_json["星塔_星塔探索按钮_agent"]["recognition"]["param"]["expected"]
        assert patterns
        for text in good_texts:
            assert any(re.search(pat, text) for pat in patterns), f"{region} failed to match valid button {text!r}"
        for text in bad_texts:
            assert not any(re.search(pat, text) for pat in patterns), f"{region} false-matched modal text {text!r}"

    # 3. Post-confirm cooldown in decompose_settlement_record (no trash re-click during slow fade-out)
    clock = [100.0]

    def _fake_sleep(sec: float) -> None:
        clock[0] += float(sec)

    monkeypatch.setattr(abort_mod.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(abort_mod.time, "sleep", _fake_sleep)

    # Timeline:
    # - phase="settlement" -> click trash -> phase="confirm1"
    # - phase="confirm1" -> click confirm #1 -> phase="confirm2"
    # - phase="confirm2" -> click confirm #2 -> phase="fading" (remains settlement for 2.3s!)
    # - after 2.3s of fading -> phase="outside"
    state = {"phase": "settlement", "fade_start": 0.0, "trash_clicks": 0, "confirm_clicks": 0, "modal_closes": 0}
    clicks: list[list[int]] = []

    def _fake_click(_ctx, box):
        b = list(box)
        clicks.append(b)
        cx, cy = b[0] + b[2] // 2, b[1] + b[3] // 2
        if 400 <= cx <= 500 and 615 <= cy <= 690:
            state["trash_clicks"] += 1
            if state["phase"] == "settlement":
                state["phase"] = "confirm1"
        elif 700 <= cx <= 860 and 450 <= cy <= 580:
            state["confirm_clicks"] += 1
            if state["phase"] == "confirm1":
                state["phase"] = "confirm2"
            elif state["phase"] == "confirm2":
                state["phase"] = "fading"
                state["fade_start"] = clock[0]
        elif 995 <= cx <= 1060 and 100 <= cy <= 165:
            state["modal_closes"] += 1
            if state["phase"] == "research_modal":
                state["phase"] = "outside"

    class _FakeCtx:
        tasker = SimpleNamespace(stopping=False)

        def run_recognition(self, node_name: str, _img, _override=None):
            if state["phase"] == "fading" and (clock[0] - state["fade_start"]) >= 2.3:
                state["phase"] = "outside"
            if node_name == "星塔_快速战斗按钮_agent" and state["phase"] == "outside":
                return SimpleNamespace(hit=True, best_result=SimpleNamespace(box=[800, 630, 120, 40]))
            if node_name == "星塔_确认_agent" and state["phase"] in ("confirm1", "confirm2"):
                return SimpleNamespace(hit=True, best_result=SimpleNamespace(box=[723, 500, 113, 41]))
            if node_name == "星塔_保存记录_agent" and state["phase"] in ("settlement", "fading"):
                return SimpleNamespace(hit=True, best_result=SimpleNamespace(box=[1050, 635, 160, 45]))
            return SimpleNamespace(hit=False, best_result=None)

    def _fake_ocr(_ctx, _img, *, roi, expected=None, threshold=0.5, **_kw):
        exp = expected or []
        if state["phase"] == "research_modal" and roi == [220, 95, 280, 65]:
            return [SimpleNamespace(text="研究预览", box=[288, 117, 90, 28])]
        if state["phase"] in ("settlement", "fading") and roi == [190, 615, 185, 75] and any("偏" in e for e in exp):
            return [SimpleNamespace(text="偏好", box=[259, 651, 56, 26])]
        return []

    monkeypatch.setattr(abort_mod, "capture", lambda _ctx: object())
    monkeypatch.setattr(abort_mod, "click_box_center", _fake_click)
    monkeypatch.setattr(abort_mod, "_ocr_region", _fake_ocr)

    assert abort_mod.decompose_settlement_record(_FakeCtx()) is True
    assert state["trash_clicks"] == 1
    assert state["confirm_clicks"] == 2

    # 4. Self-heal if 研究预览 modal is open when checking settlement exit
    state.update({"phase": "research_modal", "trash_clicks": 0, "confirm_clicks": 0, "modal_closes": 0})
    assert abort_mod.decompose_settlement_record(_FakeCtx()) is True
    assert state["modal_closes"] == 1

    # 5. Dropped confirm click safely retries after post-confirm cooldown expires
    state.update({"phase": "settlement", "trash_clicks": 0, "confirm_clicks": 0, "modal_closes": 0})
    dropped_once = {"flag": False}

    def _fake_click_drop_confirm(_ctx, box):
        b = list(box)
        cx, cy = b[0] + b[2] // 2, b[1] + b[3] // 2
        if 400 <= cx <= 500 and 615 <= cy <= 690:
            state["trash_clicks"] += 1
            state["phase"] = "confirm1"
        elif 700 <= cx <= 860 and 450 <= cy <= 580:
            state["confirm_clicks"] += 1
            if not dropped_once["flag"]:
                dropped_once["flag"] = True
                state["phase"] = "settlement"  # simulated failed confirm back on settlement
            else:
                state["phase"] = "outside"

    monkeypatch.setattr(abort_mod, "click_box_center", _fake_click_drop_confirm)
    assert abort_mod.decompose_settlement_record(_FakeCtx()) is True
    assert state["trash_clicks"] == 2
    assert state["confirm_clicks"] == 2


def test_settlement_popup_stall_prevention_and_self_healing(tmp_path: Path, monkeypatch):
    """Regression test for the BlueStacks 20F settlement potential-detail modal hang:
    1) 星塔_点击空白处关闭_agent keeps post_delay >= 400ms in override & task JSON.
    2) _safe_popup_dismiss_box clamps higher y=567 pre-settlement popup clicks below the potential grid (y >= 665).
    3) u650_record_log auto-dismisses an accidental 点击空白处关闭 modal before reading level/notes/score
       and keeps [JumpBack]星塔_点击空白处关闭_agent in next alongside 星塔_保存记录_agent.
    """
    from types import SimpleNamespace

    import numpy as np

    setup_standalone_paths(PROJECT_ROOT)
    from custom.climb_tower.auto_tower_ex import abort as abort_mod
    from custom.climb_tower.auto_tower_ex import settlement as settle_mod
    from custom.climb_tower.auto_tower_ex.preset import decode_share_code
    from custom.climb_tower.auto_tower_ex.state import Universal650State
    from custom.climb_tower.climb_tower_potential.state import State
    from sim.data_loader import BENCHMARK_PRESETS

    # 1. Pipeline timing & JumpBack safety net checks
    ov = build_pipeline_override(RunConfig(), project_root=PROJECT_ROOT)
    assert ov["星塔_点击空白处关闭_agent"]["post_delay"] >= 400

    task_json = json.loads(
        (PROJECT_ROOT / "files" / "interface" / "tasks" / "climb_tower_universal650.json").read_text(encoding="utf-8")
    )
    assert task_json["task"][0]["pipeline_override"]["星塔_点击空白处关闭_agent"]["post_delay"] >= 400

    base_raw = (PROJECT_ROOT / "resources" / "base" / "pipeline" / "climb_tower" / "climb_tower_agent.json").read_text(
        encoding="utf-8"
    )
    base_json = json.loads(re.sub(r"(?m)^\s*//.*$", "", base_raw))
    assert base_json["星塔_记录界面_读取数值_agent"]["next"] == [
        "星塔_保存记录_agent",
        "[JumpBack]星塔_点击空白处关闭_agent",
    ]
    assert base_json["星塔_默契提升_agent"]["post_delay"] >= 400

    # 2. Safe coordinate clamping on real maa.define.Rect (which has __getitem__/__iter__ but NO __len__!)
    from maa.define import Rect

    clamped = abort_mod._safe_popup_dismiss_box(Rect(565, 567, 149, 21))
    cx = clamped[0] + clamped[2] // 2
    cy = clamped[1] + clamped[3] // 2
    assert 540 <= cx <= 740
    assert cy >= abort_mod.SAFE_POPUP_DISMISS_MIN_Y
    # Already-safe Rect(564, 655, 150, 21) (cy=665) stays untouched
    assert abort_mod._safe_popup_dismiss_box(Rect(564, 655, 150, 21)) == [564, 655, 150, 21]
    assert abort_mod._safe_popup_dismiss_box(None) == [620, abort_mod.SAFE_POPUP_DISMISS_MIN_Y - 5, 40, 20]

    # Universal650PopupClickAction clicks clamped safe box on real Rect instead of raw (639, 577)
    popup_clicks: list[list[int]] = []
    monkeypatch.setattr(abort_mod, "click_box_center", lambda _ctx, box: popup_clicks.append(list(box)))
    Universal650State.gamble_650_triggered = False
    Universal650State.gamble_650_resolved = False
    assert abort_mod.Universal650PopupClickAction().run(
        SimpleNamespace(tasker=SimpleNamespace(stopping=False)),
        SimpleNamespace(box=Rect(565, 567, 149, 21)),
    ) is True
    assert len(popup_clicks) == 1
    assert popup_clicks[0][1] + popup_clicks[0][3] // 2 >= abort_mod.SAFE_POPUP_DISMISS_MIN_Y

    # 3. u650_record_log self-heals when an accidental potential-detail modal covers settlement
    fire_code = str(BENCHMARK_PRESETS["balanced_444"]["code"])
    dec = decode_share_code(fire_code, lang="cn")
    log_file = tmp_path / "records_self_heal.txt"
    State.reset()
    Universal650State.reset_session(
        decoded_preset=dec,
        forbidden_names=set(),
        log_file_path=str(log_file),
    )

    modal_img = np.full((720, 1280, 3), 1, dtype=np.uint8)
    clean_img = np.full((720, 1280, 3), 2, dtype=np.uint8)
    ui_state = {"modal_open": True}
    settle_clicks: list[list[int]] = []

    class _ModalSettleCtx:
        def __init__(self) -> None:
            self.tasker = SimpleNamespace(stopping=False)
            self.nodes: dict[str, dict] = {
                "星塔_循环用节点_agent": {"attach": {"loop_count": 2, "min_record_level": 0, "min_potential_count": 0}}
            }

        def get_node_data(self, name: str) -> dict:
            return self.nodes.get(name, {})

        def override_pipeline(self, data: dict) -> None:
            for k, v in data.items():
                self.nodes.setdefault(k, {}).update(v)

        def run_recognition(self, node_name: str, img, _override=None):
            is_clean = int(img[0, 0, 0]) == 2
            if node_name == "星塔_保存记录_agent":
                return SimpleNamespace(hit=is_clean, best_result=None, filtered_results=[])
            if node_name == "星塔_点击空白处关闭_agent":
                if not is_clean:
                    return SimpleNamespace(
                        hit=True,
                        best_result=SimpleNamespace(box=Rect(565, 625, 150, 22)),
                        filtered_results=[],
                    )
            return SimpleNamespace(hit=False, best_result=None, filtered_results=[])

    def _fake_settle_capture(_ctx):
        return modal_img if ui_state["modal_open"] else clean_img

    def _fake_settle_click(_ctx, box):
        b = list(box)
        settle_clicks.append(b)
        if b[1] + b[3] // 2 >= abort_mod.SAFE_POPUP_DISMISS_MIN_Y:
            ui_state["modal_open"] = False

    read_img_markers: list[int] = []
    monkeypatch.setattr(settle_mod, "capture", _fake_settle_capture)
    monkeypatch.setattr(settle_mod, "click_box_center", _fake_settle_click)
    monkeypatch.setattr(settle_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(settle_mod, "_ocr_region", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        settle_mod.RecordScanAction,
        "_read_record_level",
        staticmethod(lambda _ctx, img, _node: (read_img_markers.append(int(img[0, 0, 0])), 32)[1]),
    )
    monkeypatch.setattr(
        settle_mod.RecordScanAction,
        "_read_potential_counts",
        staticmethod(lambda *_a: [26, 26, 27]),
    )
    monkeypatch.setattr(
        settle_mod.Universal650RecordLogAction,
        "_read_settlement_notes_and_concertos",
        staticmethod(lambda *_a, **_kw: ({m: 35 for m in Universal650State.core_note_ids}, [], 9375)),
    )

    modal_ctx = _ModalSettleCtx()
    ok = settle_mod.Universal650RecordLogAction().run(
        modal_ctx, SimpleNamespace(node_name="星塔_记录界面_读取数值_agent")
    )
    assert ok is True
    assert ui_state["modal_open"] is False
    assert len(settle_clicks) == 1
    assert settle_clicks[0][1] + settle_clicks[0][3] // 2 >= abort_mod.SAFE_POPUP_DISMISS_MIN_Y
    # Record level scan MUST see the clean unblurred frame (marker=2), never the modal frame (marker=1)
    assert read_img_markers == [2]
    assert modal_ctx.nodes["星塔_记录界面_读取数值_agent"]["next"] == [
        "星塔_保存记录_agent",
        "[JumpBack]星塔_点击空白处关闭_agent",
    ]
    assert "Lv.32 | 9375分" in log_file.read_text(encoding="utf-8")


def test_refresh_cost_coin_icon_filter_self_calibration_and_low_coin_fallback(monkeypatch):
    """Regression test for the BlueStacks shop-drink coin-icon '4' misread & 8-coin fatal abort:
    1) _parse_refresh_cost_ocr filters left coin-icon ghost ('4') and extracts real cost ('40' / '100') on real Rects.
    2) _preload_data & Universal650ShopHandler._update_refresh_info ignore coin-icon '4' and read 40 / 100.
    3) Universal650PriorityHandler.refresh() self-calibrates refresh_cost from actual spent coins and
       refuses to click when current_coin < refresh_cost.
    4) Universal650ChoosePotentialRecognition.analyze falls back to picking on-screen card instead of post_stop()
       when refresh fails while the selection screen is still present.
    """
    from types import SimpleNamespace

    from maa.define import Rect

    setup_standalone_paths(PROJECT_ROOT)
    from custom.climb_tower.auto_tower_ex import potential_handler as ph_mod
    from custom.climb_tower.auto_tower_ex.preset import decode_share_code
    from custom.climb_tower.auto_tower_ex.screen import _parse_refresh_cost_ocr
    from custom.climb_tower.auto_tower_ex.shop import Universal650ShopHandler
    from custom.climb_tower.auto_tower_ex.state import Universal650State
    from custom.climb_tower.climb_tower_potential.context import (
        DEFAULT_POTENTIAL_LAYOUTS,
        Parameters,
        Potential,
        PotentialContext,
        PotentialLayout,
    )
    from custom.climb_tower.climb_tower_potential.state import State
    from sim.data_loader import BENCHMARK_PRESETS

    # 1. Exact BlueStacks OCR logs with real maa.define.Rect (no __len__)
    drink_hits = [
        SimpleNamespace(text="4", box=Rect(1192, 578, 14, 12), score=0.932798),
        SimpleNamespace(text="40", box=Rect(1213, 573, 35, 24), score=0.999986),
    ]
    assert _parse_refresh_cost_ocr(drink_hits) == 40

    shop_hits = [
        SimpleNamespace(text="4", box=Rect(1192, 578, 14, 12), score=0.96),
        SimpleNamespace(text="100", box=Rect(1165, 562, 88, 41), score=0.838916),
    ]
    assert _parse_refresh_cost_ocr(shop_hits) == 100

    # Coin-icon-only noise without real price -> -1 (unrefreshable)
    assert _parse_refresh_cost_ocr([SimpleNamespace(text="4", box=Rect(1192, 578, 14, 12), score=0.93)]) == -1
    assert _parse_refresh_cost_ocr([]) == -1

    # 2. _preload_data reads 40 (not 4) from real-shaped interactor._recognize results
    fire_code = str(BENCHMARK_PRESETS["balanced_444"]["code"])
    dec = decode_share_code(fire_code, lang="cn")
    State.reset()
    Universal650State.reset_session(decoded_preset=dec, forbidden_names=set(), enable_ceiling_core=True)

    params = Parameters(
        potential_source="drink",
        max_refresh_count=8,
        reserved_coin=0,
        priority_list=[],
        handler="json",
        environment="tower_8",
        threshold_coef_str="0.8",
        threshold_decay_str="0.05",
        last_consequence="",
        lang="cn",
    )
    data = PotentialContext(params=params)

    class _FakePotInteractor:
        def __init__(self) -> None:
            self.image = object()
            self.context = SimpleNamespace(
                tasker=SimpleNamespace(stopping=False),
                run_recognition=lambda *_a, **_kw: SimpleNamespace(hit=False, best_result=None),
            )

        def check_core_potential(self) -> bool:
            return False

        def get_current_coin(self) -> int:
            return 128

        def _recognize(self, node_name: str, **_kw):
            if node_name == "星塔_通用_识别刷新花费_agent":
                return drink_hits
            return []

        def _valid_ocr(self, _node: str, _res) -> bool:
            return True

        def get_select_button(self):
            return [Rect(902, 585, 164, 38)]

    fake_inter = _FakePotInteractor()
    ph_mod.Universal650ChoosePotentialRecognition._preload_data(fake_inter, data)
    assert data.refresh_cost == 40
    assert data.refresh_limit == 3  # 128 // 40 == 3 (NOT 128 // 4 == 8!)

    # Shop handler _update_refresh_info also filters coin-icon '4' -> 100
    shop_data = SimpleNamespace(refresh_remaining=0, refresh_cost=0)
    shop_rem_hits = [SimpleNamespace(text="2", box=Rect(1101, 621, 85, 22), score=0.9997)]
    shop_inter = SimpleNamespace(
        get_refresh_remaining=lambda: 2,
        _recognize=lambda n: shop_rem_hits if "可刷新次数" in n else shop_hits,
        _valid_ocr=lambda _n, _r: True,
    )
    shop_handler = Universal650ShopHandler.__new__(Universal650ShopHandler)
    shop_handler.interactor = shop_inter
    shop_handler.data = shop_data
    shop_handler._update_refresh_info()
    assert shop_data.refresh_remaining == 2
    assert shop_data.refresh_cost == 100

    # 3. Universal650PriorityHandler.refresh() self-calibrates misread cost (20 -> 40) and blocks 8 < 40
    data_cal = PotentialContext(params=params, initial_coin=128, current_coin=128, refresh_cost=20)
    layouts = [PotentialLayout(**l) for l in DEFAULT_POTENTIAL_LAYOUTS[3]]
    data_cal.potentials = [
        Potential(layout=layouts[0], index=0, rarity="common", name="多重弹跳", old_level=0, new_level=1),
        Potential(layout=layouts[1], index=1, rarity="common", name="诅咒降临", old_level=0, new_level=2),
        Potential(layout=layouts[2], index=2, rarity="rare", name="优势火力", old_level=4, new_level=5, selected=True),
    ]
    coin_seq = iter([88])
    clicks_sent: list[list[int]] = []
    cal_screen = SimpleNamespace(
        image=object(),
        context=SimpleNamespace(
            tasker=SimpleNamespace(stopping=False),
            run_recognition=lambda _n, _img: SimpleNamespace(
                hit=True, best_result=SimpleNamespace(box=Rect(1199, 609, 45, 41))
            ),
        ),
        screenshot=lambda: None,
        get_current_coin=lambda: next(coin_seq, 88),
        get_select_button=lambda: [Rect(902, 585, 164, 38)],
    )
    monkeypatch.setattr(ph_mod, "click_box_center", lambda _ctx, box: clicks_sent.append(list(box)))
    monkeypatch.setattr(ph_mod.time, "sleep", lambda _s: None)
    h_cal = ph_mod.Universal650PriorityHandler(cal_screen, data_cal)
    assert h_cal.refresh() is True
    assert data_cal.current_coin == 88
    assert data_cal.refresh_cost == 40  # self-calibrated from actual 128 - 88 = 40!
    assert len(clicks_sent) == 1

    # With 8 coins remaining (< 40), refresh() refuses to click and clears refresh_cost
    data_cal.current_coin = 8
    assert h_cal.refresh() is False
    assert data_cal.refresh_cost == -1
    assert len(clicks_sent) == 1  # zero extra clicks on red refresh button!

    # 4. analyze() graceful fallback: if refresh() fails while cards are still visible, pick fallback card & NEVER post_stop()
    stopped_flag = {"called": False}

    class _FakeAnalyzeCtx:
        def __init__(self) -> None:
            self.tasker = SimpleNamespace(
                stopping=False,
                post_stop=lambda: stopped_flag.__setitem__("called", True),
                controller=SimpleNamespace(cached_image=None),
            )

        def get_node_data(self, _name: str):
            return {
                "attach": {
                    "potential_source": "drink",
                    "max_refresh_count": 8,
                    "reserved_coin": 0,
                    "priority_list": [],
                    "handler": "json",
                    "environment": "tower_8",
                    "threshold_coef_str": "0.8",
                    "threshold_decay_str": "0.05",
                }
            }

    picked_names: list[str] = []

    class _FakeFailingRefreshHandler:
        def __init__(self, _inter, d) -> None:
            self.data = d
            self.data.initial_coin = 48
            self.data.current_coin = 48
            self.data.refresh_cost = 40
            self.data.potential_rarities = ["common", "common", "rare"]
            self.screen = SimpleNamespace(get_select_button=lambda: [Rect(902, 585, 164, 38)])

        def wait_for_item_list_gone(self):
            return None

        def initialize_potentials(self):
            self.data.potentials = [
                Potential(layout=layouts[0], index=0, rarity="common", name="多重弹跳", old_level=0, new_level=1),
                Potential(layout=layouts[1], index=1, rarity="common", name="诅咒降临", old_level=0, new_level=2),
                Potential(layout=layouts[2], index=2, rarity="rare", name="优势火力", old_level=4, new_level=5, selected=True),
            ]

        def read_potentials_info(self):
            return None

        def choose_potential(self):
            return None  # requests a refresh

        def handle_draw_data(self, _p):
            return None

        def refresh(self) -> bool:
            return False  # simulated failed refresh (e.g. button disabled / no coin deduction)

        def choose_fallback_potential(self):
            return self.data.potentials[2]

        def pick(self, p) -> bool:
            picked_names.append(p.name)
            return True

        def cache_potential_data(self, _p):
            return None

    reco = ph_mod.Universal650ChoosePotentialRecognition()
    monkeypatch.setattr(ph_mod, "PotentialInteractor", lambda _ctx: SimpleNamespace())
    monkeypatch.setattr(reco, "_preload_data", staticmethod(lambda _i, _d: None))
    monkeypatch.setattr(reco, "_load_handler", staticmethod(lambda i, d: _FakeFailingRefreshHandler(i, d)))

    res = reco.analyze(_FakeAnalyzeCtx(), SimpleNamespace(node_name="星塔_节点_选择潜能_agent", image=None))
    assert stopped_flag["called"] is False
    assert picked_names == ["优势火力"]
    assert res.box == layouts[2].general_potential_roi


def test_shop_ocr_hardening_enhance_cost_price_suffix_and_refresh_remaining():
    """Real BlueStacks 2026-12-27 log regressions:
    1) Enhance cost OCR background noise ('2' at 0.82 > '强化(120)' at 0.78) must NOT hijack enhance cost.
    2) Shop discounted price missing-zero glitches ('945' -> 45, '972' -> 72, '2160' -> 160, '4320' -> 320).
    3) Shop refresh remaining rejects out-of-range '3', tiny 14x13 noise, low-score 0.51, and fixes JSON threshold.
    """
    setup_standalone_paths(PROJECT_ROOT)
    from types import SimpleNamespace

    from maa.define import Rect

    from custom.climb_tower.auto_tower_ex.screen import (
        _parse_enhancement_cost_ocr,
        _parse_refresh_remaining_ocr,
        _sanitize_shop_item_price,
    )
    from custom.climb_tower.auto_tower_ex.shop import Universal650ShopHandler

    # 1. Enhance cost OCR filtering (exact 2026-12-27 22:45:29 log case + 260/free/noise-only cases)
    enh_120_vs_2 = [
        SimpleNamespace(text="120", box=Rect(383, 392, 169, 27), score=0.779568),
        SimpleNamespace(text="2", box=Rect(527, 432, 17, 17), score=0.819954),
    ]
    assert _parse_enhancement_cost_ocr(enh_120_vs_2) == 120

    enh_260_vs_1 = [
        SimpleNamespace(text="260", box=Rect(383, 392, 173, 27), score=0.801444),
        SimpleNamespace(text="1", box=Rect(580, 389, 12, 16), score=0.92),
    ]
    assert _parse_enhancement_cost_ocr(enh_260_vs_1) == 260

    enh_free = [SimpleNamespace(text="0", box=Rect(384, 392, 175, 27), score=0.930393)]
    assert _parse_enhancement_cost_ocr(enh_free) == 0

    enh_noise_only = [SimpleNamespace(text="2", box=Rect(527, 432, 17, 17), score=0.82)]
    assert _parse_enhancement_cost_ocr(enh_noise_only) == -1

    # Wired into Universal650ShopHandler._update_enhancement_cost
    sh = Universal650ShopHandler.__new__(Universal650ShopHandler)
    sh.data = SimpleNamespace(current_enhancement_cost=-1, refresh_remaining=0, refresh_cost=0)
    sh.interactor = SimpleNamespace(
        _recognize=lambda n: enh_120_vs_2 if "强化所需金币" in n else [],
        _valid_ocr=lambda _n, _r: True,
    )
    sh._update_enhancement_cost()
    assert sh.data.current_enhancement_cost == 120

    # 2. Shop price suffix sanitization (exact 2026-12-27 23:11:20 '945' -> 45 + all missing-zero variants)
    cases = [
        ("melody_of_aqua", 5, 945, 45),
        ("melody_of_burst", 5, 9045, 45),
        ("melody_of_focus", 5, 972, 72),
        ("melody_of_focus", 5, 9072, 72),
        ("melody_of_luck", 5, 490, 90),
        ("melody_of_pummel", 15, 4320, 320),
        ("melody_of_pummel", 15, 40320, 320),
        ("melody_of_pummel", 15, 4200, 200),
        ("melody_of_pummel", 15, 4400, 400),
        ("potential_drink", 1, 2160, 160),
        ("potential_drink", 1, 20160, 160),
        ("potential_drink", 1, 2100, 100),
        ("potential_drink", 1, 4200, 200),
        # Valid prices untouched
        ("melody_of_aqua", 5, 45, 45),
        ("melody_of_aqua", 5, 90, 90),
        ("melody_of_pummel", 15, 320, 320),
        ("potential_drink", 1, 160, 160),
    ]
    for iname, qty, raw_p, expected_p in cases:
        it = SimpleNamespace(grid_num=3, internal_name=iname, quantity=qty, price=raw_p, display_name=iname)
        _sanitize_shop_item_price(it)
        assert it.price == expected_p, f"{iname} x{qty}: {raw_p} -> {it.price} != {expected_p}"

    # 3. Shop refresh remaining OCR filtering (exact 2026-12-27 23:36:54 '3' & 23:46:27 low-score '1')
    assert _parse_refresh_remaining_ocr([SimpleNamespace(text="3", box=Rect(1166, 646, 14, 13), score=0.638966)]) == 0
    assert _parse_refresh_remaining_ocr([SimpleNamespace(text="1", box=Rect(1166, 646, 14, 13), score=0.72)]) == 0
    assert _parse_refresh_remaining_ocr([SimpleNamespace(text="1", box=Rect(1090, 610, 100, 50), score=0.513423)]) == 0
    assert _parse_refresh_remaining_ocr([SimpleNamespace(text="2", box=Rect(1101, 621, 85, 22), score=0.9997)]) == 2
    assert _parse_refresh_remaining_ocr([SimpleNamespace(text="1", box=Rect(1103, 621, 84, 22), score=0.9995)]) == 1

    # Cross-check in _update_refresh_info: narrow '1' when refresh_cost == 0 is zeroed, wide '2' kept
    narrow_noise = [SimpleNamespace(text="1", box=Rect(1166, 615, 14, 22), score=0.68)]
    sh.interactor = SimpleNamespace(
        _recognize=lambda n: narrow_noise if "可刷新次数" in n else [],
        _valid_ocr=lambda _n, _r: True,
    )
    sh._update_refresh_info()
    assert sh.data.refresh_remaining == 0
    assert sh.data.refresh_cost == 0

    # Verify climb_tower_agent_sub_shop.json places threshold inside recognition.param
    shop_json_path = PROJECT_ROOT / "resources" / "base" / "pipeline" / "climb_tower" / "climb_tower_agent_sub_shop.json"
    raw_shop_txt = re.sub(r"//[^\n]*", "", shop_json_path.read_text(encoding="utf-8"))
    shop_nodes = json.loads(raw_shop_txt)
    rem_node = shop_nodes["星塔_节点_商店_购物_识别可刷新次数_agent"]["recognition"]
    assert "threshold" not in rem_node
    assert rem_node["param"]["threshold"] == 0.6










