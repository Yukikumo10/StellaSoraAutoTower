"""跨节点运行状态、断点快照持久化与匿名遥测。"""

from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from custom.climb_tower.climb_tower_potential.state import State

from . import get_u650_logger
from . import harmony as _harmony_mod
from .harmony import (
    _compute_harmonies_from_notes as _calculate_harmonies,
    _compute_harmony_sum as _calculate_harmony_sum,
    _plan_note_edit as _calculate_note_edit,
)
from .preset import (
    MELODY_ID_TO_CN,
    _normalize_lang,
    lang_ocr,
    match_melody_in_text,
)

logger = get_u650_logger()

SHOP_POTENTIAL_SOURCES = ("drink", "specified_drink", "enhance")

FAST_POTENTIAL_PIPELINE_OVERRIDES: dict[str, Any] = {
    "星塔_节点_进入潜能选择_agent": {
        "pre_delay": 0,
        "post_delay": 60,
        "next": ["通用650_潜能早退跳出", "星塔_节点_选择潜能_agent"],
    },
    "星塔_节点_选择潜能_agent": {"pre_delay": 0, "post_delay": 0, "post_wait_freezes": 0},
    "星塔_节点_选择潜能_拿走_agent": {"pre_delay": 0, "post_delay": 120},
    "星塔_节点_选择潜能_已确认拿走_agent": {"pre_delay": 0, "post_delay": 120},
}

U650_SCRIPT_VERSION = "1.1.0"
# 匿名战绩日志中转地址（Cloudflare Worker -> 私有日志库；用户默认关闭，仅手动开启后后台静默上传）
U650_TELEMETRY_ENDPOINT = "https://logs.yukikumo.top"
U650_DEFAULT_LOG_PATH = "logs/auto_tower_ex/爬塔纪录日志.txt"
U650_SHOP_ABORT_NODE = "通用650_商店早退触发"
ARENA_WATERMARK_SCHEMA_VERSION = 1
ARENA_UTILITY_VERSION = 1
ARENA_WATERMARK_MAX_SLOTS = 15
# 秘纹组合（点「开始战斗」前）界面 1280×720 下 3 张主位秘纹白色名称条精确 ROI
SETUP_MAIN_DISC_ROIS: tuple[list[int], ...] = (
    [28, 498, 290, 44],
    [318, 498, 290, 44],
    [612, 498, 290, 44],
)
# 编队界面 1280×720 下顶部 6 个队伍圆点中心（当前队伍为高亮白点，其余为暗点）与左右切换箭头坐标
PARTY_DOT_CENTERS: tuple[tuple[int, int], ...] = (
    (619, 66),
    (627, 66),
    (635, 66),
    (644, 66),
    (652, 66),
    (660, 66),
)
PARTY_TITLE_ROI: list[int] = [560, 18, 160, 38]
PARTY_LEFT_ARROW: tuple[int, int] = (38, 345)
PARTY_RIGHT_ARROW: tuple[int, int] = (1245, 345)



class Universal650State:
    # 预设码解码结果（整个任务会话持久化）
    lang: str = "cn"
    share_code: str = ""
    decoded_preset: dict[str, Any] = {}
    main_trekker: str = ""
    element: str = ""
    trekker_order: list[str] = []
    trekker_core_targets: dict[str, list[str]] = {}
    all_core_target_names: set[str] = set()
    trekker_lv1_must_targets: dict[str, list[str]] = {}
    all_lv1_must_names: set[str] = set()
    has_lv6_tier_split: bool = False
    t0_core_targets: dict[str, list[str]] = {}
    t1_core_names: set[str] = set()
    optional_names: set[str] = set()
    optional_level_map: dict[str, int] = {}
    forbidden_names: set[str] = set()
    name_to_trekker: dict[str, str] = {}
    generated_priority_list: list[dict[str, Any]] = []

    # 自动从开打前秘纹编队屏 / 星塔背包识别的 3 主秘纹、6 协奏与开局初始音符（同会话跨局复用缓存）
    concertos_discovered: bool = False
    discovered_discs: list[str] = []
    harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]] = []
    base_harmony_weights: list[int] = []
    harmony_weights: list[int] = []
    harmony_overrides: dict[str, str] = {}
    master_note: str = ""
    core_note_ids: list[str] = []
    core_note_freq: dict[str, int] = {}
    starting_note_counts: dict[str, int] = {}

    # 极度偏主控构筑模式（由 reset_session 禁抓过滤后的常规 Lv.6 目标分布派生，无前端开关）
    hypercarry_main_mode: bool = False
    hypercarry_full_mode: bool = False
    hypercarry_light_mode: bool = False
    hypercarry_shape: tuple[int, int, int] = (0, 0, 0)

    # 内部消融实验开关（仅供本地对照测试/模拟独立关闭各分支，不暴露给前端 UI）
    # 注：按 800 对四工况配对消融证据（见方案第 7.2/8 节），hc_enable_assist_yield 仅微升主控开齐率(+1.4~2.2%)
    # 却使全队改档达标率下降 3.0~6.8%（M7ASht 飙升且 12F 金币误杀+49局），故按采用原则默认关闭、保留逻辑待实机复评。
    hc_enable_lock_7th: bool = True
    hc_enable_assist_yield: bool = False
    hc_enable_cross_span_slot: bool = True
    hc_enable_f1_spec_drink: bool = True
    hc_enable_f1_extra_260: bool = True
    hc_enable_event102_main: bool = True
    hc_enable_f19_save_refresh: bool = True
    hc_enable_f20_spec_drink: bool = True
    hc_f1_extra_260_min_coins: int = 540
    hc_f19_save_all_refreshes: bool = False

    # 商店与动态音符档位运行时状态（不持久化连续权重，续行按潜能与楼层重算）
    base_note_tier: int = 2
    effective_note_tier: int = 2
    effective_note_tier_reason: str = "base"
    event_note_tier: int | None = None
    shop_tier_locked_on_page: bool = False
    shop_f19_refreshes_done: int = 0
    shop_refresh_remaining_last: int = 2
    bag_notes_verified: bool = False
    verified_note_ids: set[str] = set()
    potentials_reliable: bool = True
    stage_baseline_d_overrides: dict[Any, float] = {}

    # 开关与配置
    enable_ceiling_core: bool = True
    enable_650_abort: bool = True
    enable_12f_abort: bool = True
    god_roll_mode: bool = True
    target_party: int = 0  # 0=保持当前, 1..6=指定队伍1~6, -1=按预设码自动匹配队伍
    enable_telemetry_upload: bool = False
    telemetry_endpoint: str = U650_TELEMETRY_ENDPOINT
    log_file_path: str = U650_DEFAULT_LOG_PATH
    f12_min_core_grabs: int = 20
    f12_min_coins: int = 1600
    f12_min_core_notes: int = 60
    f12_max_junk_cards: int = 1
    f12_skew_max_note_sum: int = 90
    f12_skew_min_single_note: int = 5
    f12_min_progress_ratio: float = 0.34
    f12_coin_ref: int = 2100
    f12_coins_per_level: float = 150.0
    f12_note_floor: int = 75
    f12_notes_per_level: float = 20.0
    f19_refresh_min_net_coins: int = 1550
    f19_max_refreshes: int = 1
    optional_total_level_cap: int = 6
    max_refresh_general: int = 8
    max_refresh_specified_drink: int = 6

    # 单局运行态
    obs_pot_p: bool = False
    obs_pot_q: bool = False
    enhance_streak_f: int = 0
    gamble_650_triggered: bool = False
    gamble_650_coins_before: int = -1
    gamble_650_won: bool = False
    gamble_650_resolved: bool = False
    need_early_abort: bool = False
    abort_reason: str = ""
    aborted_this_run: bool = False
    shop_visits: int = 0
    shop_stage: str = "idle"       # pending_exit 包括已发出上楼点击、尚无下一层证据
    shop_visit_type: str = ""      # 当前/待离开商店类型: "" | "regular" | "final"
    shop_leave_attempts: int = 0   # 仅限制本次运行的点击次数，人工重启后允许重试
    f19_refreshes_used: int = 0
    f19_refresh_pending: int = 0   # >0 表示已发起刷新、尚未核对的刷新前剩余次数
    f1_spec_drink_attempted: bool = False
    f1_extra_260_attempted: bool = False
    f12_deferred_notes: set[tuple[int, int, str, int, int]] = set()
    enhance_plus2_count: int = 0
    new_plus3_count: int = 0
    plus3_count_reliable: bool = True
    plus3_rejection_reasons: set[str] = set()
    note_counts: dict[str, int] = {}
    junk_note_count: int = 0
    run_started_at: str = ""
    run_trace: list[dict[str, Any]] = []
    checkpoint_12f_record: dict[str, Any] | None = None
    trace_uploaded: bool = False
    resumed_from_checkpoint: bool = False
    resumed_without_checkpoint: bool = False

    completed_runs: int = 0
    aborted_runs: int = 0
    decomposed_runs: int = 0
    opened_target_runs: int = 0
    graduated_runs: int = 0
    retained_optional_runs: list[int] = [0, 0, 0]
    enable_auto_decompose: bool = False
    keep_top_k: int = 5
    enable_auto_favorite: bool = False
    enable_auto_unlock_ordinary: bool = False
    persist_arena_watermark: bool = False
    arena_watermark_path: str = ""
    arena_preset_key: str = ""
    session_kept_utilities: list[float] = []
    session_best_utility: float | None = None
    enable_harmony_floor: bool = False
    harmony_floor_lv2_groups: int = 3
    enable_donor_stop_loss: bool = False
    donor_stop_loss_after_f12: bool = False
    donor_effective_cap: bool = False
    enable_whitelist_sealing: bool = True
    enable_9k_note_cap: bool = True
    donor_shop_context: Any = None

    @classmethod
    def reset_session(
        cls,
        *,
        decoded_preset: dict[str, Any],
        forbidden_names: set[str],
        enable_650_abort: bool = True,
        enable_12f_abort: bool = True,
        god_roll_mode: bool = True,
        target_party: int = 0,
        enable_telemetry_upload: bool = False,
        telemetry_endpoint: str | None = None,
        log_file_path: str = U650_DEFAULT_LOG_PATH,
        f12_min_core_grabs: int = 20,
        f12_min_coins: int = 1600,
        f12_min_core_notes: int = 60,
        f12_max_junk_cards: int = 1,
        f12_skew_max_note_sum: int = 90,
        f12_skew_min_single_note: int = 5,
        f12_min_progress_ratio: float = 0.34,
        f19_refresh_min_net_coins: int = 1550,
        f19_max_refreshes: int = 1,
        enable_harmony_floor: bool = False,
        harmony_floor_lv2_groups: int = 3,
        enable_donor_stop_loss: bool = False,
        donor_stop_loss_after_f12: bool = False,
        donor_effective_cap: bool = False,
        enable_whitelist_sealing: bool = True,
        enable_9k_note_cap: bool = True,
        enable_ceiling_core: bool = True,
        harmony_overrides: Any = None,
        enable_auto_decompose: bool = False,
        keep_top_k: int = 5,
        enable_auto_favorite: bool = False,
        enable_auto_unlock_ordinary: bool = False,
        persist_arena_watermark: bool = False,
        arena_watermark_path: str = "",
    ) -> None:
        from .discs import _build_harmonies_spec_from_disc_ids, parse_harmony_overrides
        from .progress import _compute_base_note_tier, _compute_hypercarry_mode

        cls.enable_ceiling_core = bool(enable_ceiling_core)
        cls.lang = _normalize_lang(decoded_preset.get("lang"))
        cls.enable_harmony_floor = enable_harmony_floor
        cls.harmony_floor_lv2_groups = max(0, min(6, harmony_floor_lv2_groups))
        cls.enable_donor_stop_loss = enable_donor_stop_loss
        cls.donor_stop_loss_after_f12 = donor_stop_loss_after_f12
        cls.donor_effective_cap = donor_effective_cap
        cls.enable_whitelist_sealing = bool(enable_whitelist_sealing)
        cls.enable_9k_note_cap = bool(enable_9k_note_cap)
        cls.share_code = str(decoded_preset.get("code") or "")
        cls.decoded_preset = decoded_preset
        cls.main_trekker = str(decoded_preset.get("main_trekker") or "")
        cls.element = str(decoded_preset.get("element") or "")
        cls.forbidden_names = set(forbidden_names)

        cls.trekker_order = [t["name"] for t in decoded_preset.get("trekkers", [])]
        cls.trekker_core_targets = {}
        cls.all_core_target_names = set()
        cls.trekker_lv1_must_targets = {}
        cls.all_lv1_must_names = set()
        cls.has_lv6_tier_split = bool(decoded_preset.get("has_lv6_tier_split", False))
        cls.t0_core_targets = {}
        cls.t1_core_names = set()
        cls.optional_names = set()
        cls.optional_level_map = {}
        cls.name_to_trekker = {}
        for t in decoded_preset.get("trekkers", []):
            tn = t["name"]
            cores = [c for c in t["lv6_cores"] if c not in cls.forbidden_names]
            cls.trekker_core_targets[tn] = cores
            cls.all_core_target_names.update(cores)
            must1 = [c for c in t.get("lv1_must_have", []) if c not in cls.forbidden_names]
            cls.trekker_lv1_must_targets[tn] = must1
            cls.all_lv1_must_names.update(must1)
            t0_list = [c for c in t.get("lv6_t0", []) if c not in cls.forbidden_names]
            t1_list = [c for c in t.get("lv6_t1", []) if c not in cls.forbidden_names]
            cls.t0_core_targets[tn] = t0_list
            cls.t1_core_names.update(t1_list)
            for nm, lv in t["optionals"]:
                if nm not in cls.forbidden_names:
                    cls.optional_names.add(nm)
                    cls.optional_level_map[nm] = lv
            for nm in list(t["pink_cores"]) + list(t["all_normals"]):
                cls.name_to_trekker[nm] = tn
        # 若禁抓过滤后 T0 或 T1 为空，自动关闭分档退回平级
        if not any(cls.t0_core_targets.values()) or not cls.t1_core_names:
            cls.has_lv6_tier_split = False

        # 每次重新启动任务都刷新秘纹/协奏缓存（若 59 字节新码已自带 3 张主秘纹 ID，直接零 OCR 预加载全部 6 协奏）
        cls.concertos_discovered = False
        cls.discovered_discs = []
        cls.harmonies_spec = []
        cls.base_harmony_weights = []
        cls.harmony_weights = []
        cls.harmony_overrides = parse_harmony_overrides(harmony_overrides)
        cls.master_note = str(decoded_preset.get("master_melody") or "")
        cls.core_note_ids = [cls.master_note] if cls.master_note else []
        cls.core_note_freq = {}
        cls.starting_note_counts = {}
        preset_disc_ids = decoded_preset.get("main_disc_ids") or []
        if len(preset_disc_ids) == 3:
            try:
                d_names, h_spec = _build_harmonies_spec_from_disc_ids(preset_disc_ids)
                if len(d_names) == 3 and len(h_spec) >= 3:
                    cls.set_discovered_concertos(d_names, h_spec, disc_ids=preset_disc_ids)
                    logger.info(
                        f"[通用650] 新版预设码直接解析 3 张主秘纹={d_names} | 协奏={len(h_spec)}个 | "
                        f"母本={MELODY_ID_TO_CN.get(cls.master_note, cls.master_note)}"
                    )
            except Exception as exc:
                logger.debug(f"[通用650] 预设码主秘纹 ID 预解析异常（将回退开打前/背包识别）: {exc}")

        cls.enable_650_abort = bool(enable_650_abort)
        cls.enable_12f_abort = bool(enable_12f_abort)
        cls.god_roll_mode = bool(god_roll_mode)
        cls.target_party = int(target_party)
        cls.enable_telemetry_upload = bool(enable_telemetry_upload)
        cls.telemetry_endpoint = (
            str(telemetry_endpoint).strip()
            if telemetry_endpoint is not None
            else U650_TELEMETRY_ENDPOINT
        )
        cls.log_file_path = log_file_path or U650_DEFAULT_LOG_PATH
        cls.f12_min_core_grabs = int(f12_min_core_grabs)
        cls.f12_min_coins = int(f12_min_coins)
        cls.f12_min_core_notes = int(f12_min_core_notes)
        cls.f12_max_junk_cards = int(f12_max_junk_cards)
        cls.f12_skew_max_note_sum = int(f12_skew_max_note_sum)
        cls.f12_skew_min_single_note = int(f12_skew_min_single_note)
        cls.f12_min_progress_ratio = max(0.0, float(f12_min_progress_ratio))
        cls.f19_refresh_min_net_coins = int(f19_refresh_min_net_coins)
        cls.f19_max_refreshes = int(f19_max_refreshes)
        cls.enable_auto_decompose = bool(enable_auto_decompose)
        try:
            k_val = int(keep_top_k)
        except (TypeError, ValueError):
            k_val = 5
        cls.keep_top_k = max(1, min(ARENA_WATERMARK_MAX_SLOTS, k_val))
        cls.enable_auto_favorite = bool(enable_auto_favorite)
        cls.enable_auto_unlock_ordinary = bool(enable_auto_unlock_ordinary)
        cls.persist_arena_watermark = bool(persist_arena_watermark)
        cls.arena_watermark_path = str(arena_watermark_path or "").strip()
        cls.arena_preset_key = cls.build_arena_preset_key(
            cls.share_code,
            cls.forbidden_names,
            cls.harmony_overrides,
        )
        cls.session_kept_utilities = []
        cls.session_best_utility = None
        has_wm_store = bool(cls.arena_preset_key) and (
            cls.persist_arena_watermark or bool(cls.arena_watermark_path)
        )
        if has_wm_store:
            wm_path = cls.resolve_arena_watermark_path()
            entry = cls.load_arena_watermark_entry(wm_path, cls.arena_preset_key)
            if entry:
                cls.session_best_utility = entry["best_utility"]
                if cls.persist_arena_watermark:
                    kept = list(entry["kept_utilities"])
                    if entry["best_utility"] is not None and (
                        not kept or entry["best_utility"] > kept[0] + 1e-6
                    ):
                        kept = [entry["best_utility"], *kept][:ARENA_WATERMARK_MAX_SLOTS]
                    cls.session_kept_utilities = kept[: cls.keep_top_k]
                    logger.info(
                        f"[通用650] 已载入当前预设历史水线({len(cls.session_kept_utilities)}/{cls.keep_top_k}档, "
                        f"历史#1={cls.session_best_utility:.2f}) <- {wm_path}"
                    )
                elif cls.session_best_utility is not None:
                    logger.info(
                        f"[通用650] 已载入当前预设历史最佳(#1={cls.session_best_utility:.2f}) <- {wm_path}"
                    )
        cls.completed_runs = 0
        cls.aborted_runs = 0
        cls.decomposed_runs = 0
        cls.opened_target_runs = 0
        cls.graduated_runs = 0
        cls.retained_optional_runs = [0, 0, 0]
        (
            cls.hypercarry_main_mode,
            cls.hypercarry_full_mode,
            cls.hypercarry_light_mode,
            cls.hypercarry_shape,
        ) = _compute_hypercarry_mode()
        cls.base_note_tier = _compute_base_note_tier()
        cls.reset_run()

    @classmethod
    def build_arena_preset_key(
        cls,
        share_code: str,
        forbidden_names: Any = None,
        harmony_overrides: Any = None,
    ) -> str:
        """Compute deterministic per-preset key (ShareCode + forbidden + normalized concerto overrides)."""
        code = str(share_code or "").strip()
        if not code:
            return ""
        from .discs import normalize_harmony_key, parse_harmony_overrides
        from .preset import parse_forbidden_list

        if isinstance(forbidden_names, str):
            forb_sorted = sorted(parse_forbidden_list(forbidden_names))
        elif forbidden_names:
            forb_sorted = sorted({str(x).strip() for x in forbidden_names if str(x).strip()})
        else:
            forb_sorted = []

        parsed_ov = parse_harmony_overrides(harmony_overrides)
        ov_pairs = sorted(
            (normalize_harmony_key(k), v)
            for k, v in parsed_ov.items()
            if normalize_harmony_key(k)
        )
        canonical = json.dumps(
            {"code": code, "forbidden": forb_sorted, "overrides": ov_pairs},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]

    @classmethod
    def resolve_arena_watermark_path(
        cls,
        custom_path: str | Path | None = None,
        *,
        log_file_path: str | None = None,
    ) -> Path:
        raw = str(custom_path if custom_path is not None else cls.arena_watermark_path or "").strip()
        if raw:
            return Path(raw)
        base = Path(log_file_path or cls.log_file_path or U650_DEFAULT_LOG_PATH)
        return base.with_name("u650_arena_watermarks.json")

    @classmethod
    def _read_arena_watermark_store(cls, path: Path) -> dict[str, Any]:
        empty: dict[str, Any] = {
            "schema_version": ARENA_WATERMARK_SCHEMA_VERSION,
            "presets": {},
        }
        if not path.is_file():
            return empty
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return empty
        if (
            not isinstance(raw, dict)
            or raw.get("schema_version") != ARENA_WATERMARK_SCHEMA_VERSION
            or not isinstance(raw.get("presets"), dict)
        ):
            return empty
        return {
            "schema_version": ARENA_WATERMARK_SCHEMA_VERSION,
            "presets": dict(raw["presets"]),
        }

    @classmethod
    def _write_arena_watermark_store(cls, path: Path, payload: dict[str, Any]) -> bool:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = path.with_suffix(".json.tmp")
            tmp_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp_path, path)
            return True
        except Exception as exc:
            logger.debug(f"[自动毕业爬塔] 写入跨轮水线失败(不影响运行): {exc}")
            return False

    @classmethod
    def load_arena_watermark_entry(cls, path: str | Path, preset_key: str) -> dict[str, Any] | None:
        key = str(preset_key or "").strip()
        if not key:
            return None
        store = cls._read_arena_watermark_store(Path(path))
        raw_entry = store["presets"].get(key)
        if not isinstance(raw_entry, dict):
            return None
        if raw_entry.get("utility_version") != ARENA_UTILITY_VERSION:
            return None
        raw_kept = raw_entry.get("kept_utilities")
        kept: list[float] = []
        if isinstance(raw_kept, list):
            for val in raw_kept:
                try:
                    fv = float(val)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(fv):
                    kept.append(fv)
        kept.sort(reverse=True)
        kept = kept[:ARENA_WATERMARK_MAX_SLOTS]

        best_val: float | None = None
        raw_best = raw_entry.get("best_utility")
        if raw_best is not None:
            try:
                fb = float(raw_best)
                if math.isfinite(fb):
                    best_val = fb
            except (TypeError, ValueError):
                best_val = None
        if kept and (best_val is None or kept[0] > best_val):
            best_val = kept[0]
        if not kept and best_val is None:
            return None
        return {
            "kept_utilities": kept,
            "best_utility": best_val,
            "team": str(raw_entry.get("team") or ""),
            "element": str(raw_entry.get("element") or ""),
            "updated_at": str(raw_entry.get("updated_at") or ""),
        }

    @classmethod
    def clear_arena_watermark_entry(cls, path: str | Path, preset_key: str) -> bool:
        key = str(preset_key or "").strip()
        if not key:
            return False
        wm_path = Path(path)
        store = cls._read_arena_watermark_store(wm_path)
        if key not in store["presets"]:
            return False
        store["presets"].pop(key, None)
        return cls._write_arena_watermark_store(wm_path, store)

    @classmethod
    def _persist_kept_utility(cls, u: float, *, persist_top_k: bool) -> bool:
        has_wm_store = bool(cls.arena_preset_key) and (
            cls.persist_arena_watermark or bool(cls.arena_watermark_path)
        )
        if not has_wm_store or not math.isfinite(u):
            return False
        wm_path = cls.resolve_arena_watermark_path()
        store = cls._read_arena_watermark_store(wm_path)
        existing = cls.load_arena_watermark_entry(wm_path, cls.arena_preset_key)
        prev_kept = list(existing["kept_utilities"]) if existing else []
        prev_best = existing["best_utility"] if existing else None
        if persist_top_k:
            merged = sorted((*prev_kept, float(u)), reverse=True)[:ARENA_WATERMARK_MAX_SLOTS]
            new_best = float(u) if (prev_best is None or float(u) > prev_best) else float(prev_best)
        else:
            if prev_best is not None and float(u) <= prev_best + 1e-6:
                return False
            merged = prev_kept
            new_best = float(u)
        store["presets"][cls.arena_preset_key] = {
            "utility_version": ARENA_UTILITY_VERSION,
            "kept_utilities": [round(x, 6) for x in merged],
            "best_utility": round(new_best, 6),
            "team": "+".join(cls.trekker_order),
            "element": cls.element,
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        return cls._write_arena_watermark_store(wm_path, store)

    @classmethod
    def decide_settlement_action(cls, quality: dict[str, Any]) -> dict[str, Any]:
        """Evaluate post-F20 record disposition against Top-K arena and historical #1 watermark.

        Does not mutate ``session_kept_utilities`` / ``session_best_utility`` directly;
        call :meth:`commit_kept_settlement` once the record is confirmed kept on-screen.
        """
        reliable = bool(quality.get("reliable_for_cull", False))
        missing_pinks = int(quality.get("missing_pinks", 0) or 0)
        u = float(quality.get("post_edit_utility", 0.0) or 0.0)
        k_cap = max(1, min(ARENA_WATERMARK_MAX_SLOTS, int(cls.keep_top_k or 5)))
        n_kept = len(cls.session_kept_utilities)
        kth_floor = cls.session_kept_utilities[k_cap - 1] if n_kept >= k_cap else None
        has_history_best = bool(cls.arena_preset_key) and (
            cls.persist_arena_watermark or bool(cls.arena_watermark_path)
        )
        cull_scope = "历史" if cls.persist_arena_watermark else "本轮"
        best_scope = "历史" if has_history_best else "本轮"

        if not reliable or missing_pinks > 0:
            reason = (
                f"潜能追踪疑似漏记粉核({missing_pinks}张)，保守原样留存"
                if missing_pinks > 0
                else "识别数据未完全校验，保守原样留存"
            )
            return {
                "action": "keep",
                "should_favorite": False,
                "should_unlock": False,
                "is_new_best": False,
                "qualifies_top_k": True,
                "kth_floor": kth_floor,
                "reason": reason,
            }

        qualifies_top_k = (n_kept < k_cap) or (kth_floor is not None and u > kth_floor + 1e-6)
        prev_best = cls.session_best_utility
        is_new_best = (prev_best is None) or (u > prev_best + 1e-6)

        if not qualifies_top_k and cls.enable_auto_decompose:
            floor_txt = f"{kth_floor:.2f}" if kth_floor is not None else "--"
            return {
                "action": "decompose",
                "should_favorite": False,
                "should_unlock": False,
                "is_new_best": False,
                "qualifies_top_k": False,
                "kth_floor": kth_floor,
                "reason": f"未进{cull_scope}前{k_cap}水线({u:.2f} <= #{k_cap} {floor_txt})",
            }

        if is_new_best and prev_best is None:
            reason = f"{best_scope}首张基准档(#1)"
        elif is_new_best:
            reason = f"刷新{best_scope}最佳(#1, {u:.2f} > 原{prev_best:.2f})"
        elif n_kept < k_cap:
            if best_scope == "历史" and cull_scope == "本轮" and prev_best is not None:
                reason = f"本轮前{k_cap}保底留存(第{n_kept + 1}/{k_cap}张，未破历史#1 {prev_best:.2f})"
            else:
                reason = f"{cull_scope}前{k_cap}保底留存(第{n_kept + 1}/{k_cap}张)"
        elif qualifies_top_k and kth_floor is not None:
            reason = f"晋级{cull_scope}前{k_cap}({u:.2f} > 原#{k_cap} {kth_floor:.2f})"
        else:
            floor_txt = f"{kth_floor:.2f}" if kth_floor is not None else "--"
            reason = f"低于{cull_scope}前{k_cap}水线({u:.2f} <= #{k_cap} {floor_txt}，未开启自动销毁)"

        return {
            "action": "keep",
            "should_favorite": bool(cls.enable_auto_favorite and is_new_best),
            "should_unlock": bool(cls.enable_auto_unlock_ordinary and not is_new_best),
            "is_new_best": is_new_best,
            "qualifies_top_k": qualifies_top_k,
            "kth_floor": kth_floor,
            "reason": reason,
        }

    @classmethod
    def commit_kept_settlement(cls, quality: dict[str, Any]) -> None:
        """Update Top-K arena and persist historical #1 (plus Top-K when enabled) after a reliable record is kept."""
        if not bool(quality.get("reliable_for_cull", False)):
            return
        if int(quality.get("missing_pinks", 0) or 0) > 0:
            return
        u = float(quality.get("post_edit_utility", 0.0) or 0.0)
        if not math.isfinite(u):
            return
        k_cap = max(1, min(ARENA_WATERMARK_MAX_SLOTS, int(cls.keep_top_k or 5)))
        merged = sorted((*cls.session_kept_utilities, u), reverse=True)
        cls.session_kept_utilities = merged[:k_cap]
        if cls.session_best_utility is None or u > cls.session_best_utility:
            cls.session_best_utility = u
        if cls.persist_arena_watermark or cls.arena_watermark_path:
            cls._persist_kept_utility(u, persist_top_k=cls.persist_arena_watermark)

    @classmethod
    def experiment_settings_text(cls) -> str:
        def label(enabled: bool, *, requires_donor: bool = False) -> str:
            if enabled and requires_donor and not cls.enable_donor_stop_loss:
                return "关闭（依赖替补止损）"
            return "开启" if enabled else "关闭"

        return (
            f"协奏保底={label(cls.enable_harmony_floor)}（目标Lv.2组数={cls.harmony_floor_lv2_groups}） | "
            f"替补止损={label(cls.enable_donor_stop_loss)} | "
            f"12层后提前抓替补={label(cls.donor_stop_loss_after_f12, requires_donor=True)} | "
            f"动态替补容量={label(cls.donor_effective_cap, requires_donor=True)}"
        )

    @classmethod
    def harmony_overrides_summary_text(cls) -> str:
        if not cls.harmony_overrides:
            return "默认"
        parts = [
            f"{'★' if mode == 'boost' else '↓'}{name}"
            for name, mode in cls.harmony_overrides.items()
        ]
        return " / ".join(parts)

    @classmethod
    def plus3_summary_text(cls) -> str:
        prefix = "已选" if cls.plus3_count_reliable else "续行后已追踪"
        guards = "、".join(sorted(cls.plus3_rejection_reasons)) or "无"
        return f"+3{prefix}={cls.new_plus3_count}次 | +3保护原因={guards}"

    @classmethod
    def reset_run(cls) -> None:
        from .progress import _compute_base_note_tier, _initial_effective_note_tier

        cls.gamble_650_triggered = False
        cls.gamble_650_coins_before = -1
        cls.gamble_650_won = False
        cls.gamble_650_resolved = False
        cls.need_early_abort = False
        cls.abort_reason = ""
        cls.aborted_this_run = False
        cls.shop_visits = 0
        cls.donor_shop_context = None
        cls.shop_stage = "idle"
        cls.shop_visit_type = ""
        cls.shop_leave_attempts = 0
        cls.f19_refreshes_used = 0
        cls.f19_refresh_pending = 0
        cls.f1_spec_drink_attempted = False
        cls.f1_extra_260_attempted = False
        cls.f12_deferred_notes = set()
        cls.shop_f19_refreshes_done = 0
        cls.shop_refresh_remaining_last = 2
        cls.shop_tier_locked_on_page = False
        cls.base_note_tier = _compute_base_note_tier()
        cls.effective_note_tier = _initial_effective_note_tier(cls.base_note_tier)
        cls.effective_note_tier_reason = "init"
        cls.event_note_tier = None
        cls.enhance_plus2_count = 0
        cls.enhance_streak_f = 0
        cls.new_plus3_count = 0
        cls.obs_pot_p = False
        cls.obs_pot_q = False
        cls.plus3_count_reliable = True
        cls.plus3_rejection_reasons = set()
        cls.note_counts = dict(cls.starting_note_counts)
        cls.junk_note_count = 0
        cls.run_started_at = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        cls.run_trace = []
        cls.checkpoint_12f_record = None
        cls.trace_uploaded = False
        cls.resumed_from_checkpoint = False
        cls.resumed_without_checkpoint = False
        cls.potentials_reliable = True
        cls.bag_notes_verified = False
        cls.verified_note_ids = set()

    @classmethod
    def confirm_shop_exited(cls, *, save: bool = False) -> None:
        """确认已离开当前商店进入下一层，清空商店停留状态（保留已固化的离店 event_note_tier）."""
        if cls.shop_stage != "idle" or cls.shop_visit_type:
            cls.shop_stage = "idle"
            cls.shop_visit_type = ""
            cls.shop_leave_attempts = 0
            cls.f19_refresh_pending = 0
            cls.f1_spec_drink_attempted = False
            cls.f1_extra_260_attempted = False
            if save:
                cls.save_checkpoint()

    @classmethod
    def _restore_shop_visit(cls, data: dict[str, Any]) -> None:
        """没有访问阶段的旧快照可能写于店内。先查商店完成记录及其后的非商店动作。"""
        stage = data.get("shop_stage")
        kind = data.get("shop_visit_type")
        cls.shop_leave_attempts = 0
        cls.shop_stage, cls.shop_visit_type = "idle", ""
        if not cls.shop_visits or stage == "idle":
            return
        cls.shop_visit_type = "final" if cls.shop_visits >= 4 else "regular"
        if stage in ("in_shop", "pending_exit"):
            cls.shop_stage = stage
            if kind in ("regular", "final"):
                cls.shop_visit_type = kind
            return

        # 旧版只在整店结束时追加 shop。上一次商店之后的普通选牌也可能发生在
        # 本次进店之前，不能仅凭它把一次尚未结束的访问认作已离店。
        cls.shop_stage = "in_shop"
        for i, step in enumerate(cls.run_trace):
            if step.get("k") == "shop" and step.get("visit") == cls.shop_visits:
                cls.shop_stage = "pending_exit"
                for later in cls.run_trace[i + 1:]:
                    if later.get("k") == "event" or (
                        later.get("k") == "pot_pick" and later.get("src")
                        and later["src"] not in SHOP_POTENTIAL_SOURCES
                    ):
                        cls.confirm_shop_exited()
                        break
                break
        logger.info(f"[通用650] 兼容旧快照：第 {cls.shop_visits} 店恢复为 {cls.shop_stage}")

    @classmethod
    def checkpoint_path(cls) -> Path:
        """返回当前对局断点快照路径（与纪录日志同目录，零硬编码私人路径）."""
        base = Path(cls.log_file_path or U650_DEFAULT_LOG_PATH)
        return base.with_name("u650_checkpoint.json")

    @classmethod
    def save_checkpoint(cls) -> bool:
        """原子写入单局断点快照，供中途暂停/重启/闪退后塔内无损续行."""
        if not cls.share_code or cls.aborted_this_run:
            return False
        try:
            pots_snap: list[dict[str, Any]] = []
            for p in State.owned_potentials:
                tk = getattr(p, "trekker", None)
                pots_snap.append({
                    "name": str(getattr(p, "name", "") or ""),
                    "level": int(getattr(p, "level", 0) or 0),
                    "recommended_level": int(getattr(p, "recommended_level", 0) or 0),
                    "trekker_name": str(getattr(tk, "name", "") or "") if tk is not None else "",
                    "trekker_index": int(getattr(tk, "index", -1)) if tk is not None else -1,
                    "is_main": bool(getattr(tk, "is_main", False)) if tk is not None else False,
                    "rarity": str(getattr(p, "rarity", "") or ""),
                })
            harmonies_snap = [
                [
                    h_name,
                    [[int(lv), {str(k): int(v) for k, v in need.items()}] for lv, need in lv_rows],
                ]
                for h_name, lv_rows in (cls.harmonies_spec or [])
            ]
            payload = {
                "schema_version": 1,
                "in_progress": True,
                "saved_at": time.time(),
                "saved_at_iso": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "lang": cls.lang,
                "share_code": cls.share_code,
                "forbidden_names": sorted(cls.forbidden_names),
                "run_started_at": cls.run_started_at,
                "gamble_650_triggered": cls.gamble_650_triggered,
                "gamble_650_coins_before": cls.gamble_650_coins_before,
                "gamble_650_won": cls.gamble_650_won,
                "gamble_650_resolved": cls.gamble_650_resolved,
                "shop_visits": cls.shop_visits,
                "shop_stage": cls.shop_stage,
                "shop_visit_type": cls.shop_visit_type,
                "f19_refreshes_used": cls.f19_refreshes_used,
                "f19_refresh_pending": cls.f19_refresh_pending,
                "f1_spec_drink_attempted": bool(cls.f1_spec_drink_attempted),
                "f1_extra_260_attempted": bool(cls.f1_extra_260_attempted),
                "f12_deferred_notes": sorted(cls.f12_deferred_notes),
                "enhance_plus2_count": cls.enhance_plus2_count,
                "enhance_streak_f": int(cls.enhance_streak_f),
                "new_plus3_count": cls.new_plus3_count,
                "obs_pot_p": bool(cls.obs_pot_p),
                "obs_pot_q": bool(cls.obs_pot_q),
                "plus3_count_reliable": cls.plus3_count_reliable,
                "plus3_rejection_reasons": sorted(cls.plus3_rejection_reasons),
                "note_counts": {str(k): int(v) for k, v in cls.note_counts.items()},
                "starting_note_counts": {str(k): int(v) for k, v in cls.starting_note_counts.items()},
                "junk_note_count": int(cls.junk_note_count),
                "discovered_discs": list(cls.discovered_discs),
                "harmonies_spec": harmonies_snap,
                "base_harmony_weights": list(cls.base_harmony_weights),
                "harmony_weights": list(cls.harmony_weights),
                "harmony_overrides": dict(cls.harmony_overrides),
                "checkpoint_12f_record": cls.checkpoint_12f_record,
                "potentials_reliable": bool(cls.potentials_reliable),
                "resumed_without_checkpoint": bool(cls.resumed_without_checkpoint),
                "event_note_tier": cls.event_note_tier,
                "run_trace": list(cls.run_trace[-200:]),
                "owned_potentials": pots_snap,
            }
            cp_path = cls.checkpoint_path()
            cp_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = cp_path.with_suffix(".json.tmp")
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_path, cp_path)
            return True
        except Exception as exc:
            logger.debug(f"[自动毕业爬塔] 写入断点快照失败(不影响运行): {exc}")
            return False

    @classmethod
    def clear_checkpoint(cls) -> None:
        """正常结算、早退分解或新局开始时清空断点快照."""
        try:
            cp_path = cls.checkpoint_path()
            if cp_path.exists():
                cp_path.unlink()
        except Exception:
            pass

    @classmethod
    def try_restore_checkpoint(cls, *, max_age_sec: float = 6 * 3600.0) -> bool:
        """尝试从本地快照恢复同预设码的未完成对局；超时或预设码变更自动失效."""
        from .progress import (
            _initial_effective_note_tier,
            _normalize_owned_potentials,
            _parse_valid_note_tier,
        )

        cp_path = cls.checkpoint_path()
        if not cp_path.exists():
            return False
        try:
            data = json.loads(cp_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.debug(f"[自动毕业爬塔] 读取断点快照异常，将忽略旧快照: {exc}")
            return False
        if not isinstance(data, dict) or not data.get("in_progress"):
            return False
        if _normalize_lang(data.get("lang")) != cls.lang:
            return False
        if str(data.get("share_code") or "") != cls.share_code:
            return False
        if sorted(str(x) for x in (data.get("forbidden_names") or [])) != sorted(cls.forbidden_names):
            return False
        saved_at = float(data.get("saved_at") or 0.0)
        if saved_at <= 0 or (time.time() - saved_at) > max_age_sec:
            cls.clear_checkpoint()
            return False

        cls.run_started_at = str(data.get("run_started_at") or cls.run_started_at)
        cls.gamble_650_triggered = bool(data.get("gamble_650_triggered", False))
        cls.gamble_650_coins_before = int(data.get("gamble_650_coins_before", -1))
        cls.gamble_650_won = bool(data.get("gamble_650_won", False))
        cls.gamble_650_resolved = bool(data.get("gamble_650_resolved", False))
        cls.shop_visits = max(0, int(data.get("shop_visits", 0)))
        deferred = data.get("f12_deferred_notes")
        cls.f12_deferred_notes = {
            tuple(row) for row in deferred
            if isinstance(row, list) and len(row) == 5
            and all(type(row[i]) is int for i in (0, 1, 3, 4)) and isinstance(row[2], str)
        } if isinstance(deferred, list) and cls.shop_visits == 2 else set()
        cls.f19_refreshes_used = max(0, int(data.get("f19_refreshes_used", 0)))
        cls.shop_f19_refreshes_done = cls.f19_refreshes_used
        cls.enhance_plus2_count = max(0, int(data.get("enhance_plus2_count", 0)))
        cls.enhance_streak_f = max(0, min(4, int(data.get("enhance_streak_f", 0))))
        cls.new_plus3_count = max(0, int(data.get("new_plus3_count", 0)))
        cls.obs_pot_p = bool(data.get("obs_pot_p", False))
        cls.obs_pot_q = bool(data.get("obs_pot_q", False)) and (cls.new_plus3_count < 10)
        cls.plus3_count_reliable = data.get("plus3_count_reliable", not data.get("resumed_without_checkpoint", False)) is True
        reasons = data.get("plus3_rejection_reasons")
        cls.plus3_rejection_reasons = {reason for reason in reasons if isinstance(reason, str)} if isinstance(reasons, list) else set()
        cls.starting_note_counts = {
            str(k): int(v) for k, v in (data.get("starting_note_counts") or {}).items()
        }
        cls.note_counts = {
            str(k): int(v) for k, v in (data.get("note_counts") or {}).items()
        }
        cls.junk_note_count = max(0, int(data.get("junk_note_count", 0)))
        cls.checkpoint_12f_record = data.get("checkpoint_12f_record")
        raw_trace = data.get("run_trace")
        if isinstance(raw_trace, list):
            cls.run_trace = [x for x in raw_trace if isinstance(x, dict)][-200:]
        cls._restore_shop_visit(data)
        pending = data.get("f19_refresh_pending")
        cls.f19_refresh_pending = (
            pending if cls.shop_stage == "in_shop" and cls.shop_visits in (2, 3)
            and type(pending) is int and pending > 0 else 0
        )
        # 首店定向特例与额外 260 尝试状态：旧快照已在第 1 店 in_shop 且缺字段时保守跳过，未进店则允许触发
        legacy_in_f1_shop = (cls.shop_visits == 1 and cls.shop_stage == "in_shop")
        if "f1_spec_drink_attempted" in data:
            cls.f1_spec_drink_attempted = bool(data["f1_spec_drink_attempted"])
        else:
            cls.f1_spec_drink_attempted = legacy_in_f1_shop
        if "f1_extra_260_attempted" in data:
            cls.f1_extra_260_attempted = bool(data["f1_extra_260_attempted"])
        else:
            cls.f1_extra_260_attempted = legacy_in_f1_shop

        raw_harmonies = data.get("harmonies_spec") or []
        raw_discs = [str(x) for x in (data.get("discovered_discs") or [])]
        if raw_harmonies and not cls.concertos_discovered:
            restored_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]] = []
            for item in raw_harmonies:
                if isinstance(item, (list, tuple)) and len(item) == 2:
                    h_name = str(item[0])
                    lv_rows = [
                        (int(lv), {str(k): int(v) for k, v in (need or {}).items()})
                        for lv, need in (item[1] or [])
                    ]
                    if lv_rows:
                        restored_spec.append((h_name, lv_rows))
            if restored_spec:
                from .discs import normalize_harmony_key, parse_harmony_overrides

                saved_overrides = parse_harmony_overrides(data.get("harmony_overrides"))
                norm_saved_ov = {
                    normalize_harmony_key(k): v
                    for k, v in saved_overrides.items()
                    if normalize_harmony_key(k)
                }
                norm_cur_ov = {
                    normalize_harmony_key(k): v
                    for k, v in cls.harmony_overrides.items()
                    if normalize_harmony_key(k)
                }
                raw_bw = data.get("base_harmony_weights")
                bw = (
                    [max(0, min(3, int(w))) for w in raw_bw]
                    if (isinstance(raw_bw, list) and len(raw_bw) == len(restored_spec))
                    else None
                )
                raw_hw = data.get("harmony_weights")
                hw = (
                    [int(w) for w in raw_hw]
                    if (
                        norm_saved_ov == norm_cur_ov
                        and isinstance(raw_hw, list)
                        and len(raw_hw) == len(restored_spec)
                    )
                    else None
                )
                cls.set_discovered_concertos(
                    raw_discs,
                    restored_spec,
                    harmony_weights=hw,
                    base_harmony_weights=bw,
                )

        # 恢复 State.owned_potentials
        raw_pots = data.get("owned_potentials")
        if isinstance(raw_pots, list) and raw_pots:
            try:
                import numpy as np
                empty_img = np.array([])
            except Exception:
                empty_img = None
            from custom.climb_tower.climb_tower_potential.context import Trekker
            from custom.climb_tower.climb_tower_potential.state import OwnedPotential

            order_map = {tn: i for i, tn in enumerate(cls.trekker_order)}
            restored_pots: list[OwnedPotential] = []
            for row in raw_pots:
                if not isinstance(row, dict):
                    continue
                nm = str(row.get("name") or "").strip()
                lv = int(row.get("level", 0) or 0)
                if not nm or lv <= 0:
                    continue
                tn = str(row.get("trekker_name") or "")
                t_idx = int(row.get("trekker_index", -1))
                if t_idx < 0 and tn in order_map:
                    t_idx = order_map[tn]
                is_main = bool(row.get("is_main", t_idx == 0))
                restored_pots.append(
                    OwnedPotential(
                        name=nm,
                        level=lv,
                        recommended_level=int(row.get("recommended_level", 0) or 0),
                        trekker=Trekker(index=t_idx, image=empty_img, name=tn, is_main=is_main),
                        rarity=str(row.get("rarity") or ""),
                    )
                )
            State.owned_potentials.potentials = restored_pots
            _normalize_owned_potentials()

        cls.resumed_from_checkpoint = True
        saved_potentials_reliable = bool(data.get("potentials_reliable", True))
        cls.potentials_reliable = saved_potentials_reliable and all(
            entry.trekker.name for entry in State.owned_potentials
        )
        if "resumed_without_checkpoint" in data:
            cls.resumed_without_checkpoint = bool(data["resumed_without_checkpoint"])
        else:
            # 兼容 070d19a 旧快照：缺该字段、潜能清单明确不可信且尚未进店时，恢复待首次进店校准状态
            cls.resumed_without_checkpoint = (not saved_potentials_reliable) and (cls.shop_visits == 0)
        cls.bag_notes_verified = False
        cls.verified_note_ids = set()
        if "event_note_tier" not in data or data["event_note_tier"] is None:
            cls.event_note_tier = None
            cls.effective_note_tier = _initial_effective_note_tier(cls.base_note_tier)
            cls.effective_note_tier_reason = "resume:base"
        else:
            parsed_ev_tier = _parse_valid_note_tier(data["event_note_tier"])
            if parsed_ev_tier is not None:
                cls.event_note_tier = parsed_ev_tier
                cls.effective_note_tier = parsed_ev_tier
                cls.effective_note_tier_reason = "resume:event_tier"
            else:
                logger.warning(
                    f"[自动毕业爬塔] 断点快照中 event_note_tier={data['event_note_tier']!r} 非法，已回退初始基础档"
                )
                cls.event_note_tier = None
                cls.effective_note_tier = _initial_effective_note_tier(cls.base_note_tier)
                cls.effective_note_tier_reason = "resume:invalid_event_tier_fallback"
        return True

    @classmethod
    def trace_add(cls, kind: str, data: dict[str, Any]) -> None:
        """记录单局轻量结构化决策轨迹（纯内存，不含任何本地路径或账号信息）."""
        if len(cls.run_trace) >= 200:
            return
        entry = {"t": datetime.now().strftime("%H:%M:%S"), "k": kind}
        entry.update(data)
        cls.run_trace.append(entry)

    @classmethod
    def build_telemetry_payload(
        cls,
        outcome: str,
        summary: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """构建严格去隐私的匿名单局遥测负载（仅含游戏策略数据，零路径/零UID/零截图）."""
        return {
            "schema_version": 1,
            "script": "AutoTowerEX",
            "script_version": U650_SCRIPT_VERSION,
            "lang": cls.lang,
            "started_at": cls.run_started_at,
            "finished_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "outcome": outcome,
            "abort_reason": cls.abort_reason if outcome != "completed" else "",
            "share_code": cls.share_code,
            "element": cls.element,
            "team": list(cls.trekker_order),
            "discs": list(cls.discovered_discs),
            "settings": {
                "god_roll_mode": cls.god_roll_mode,
                "enable_650_abort": cls.enable_650_abort,
                "enable_12f_abort": cls.enable_12f_abort,
                "has_lv6_tier_split": cls.has_lv6_tier_split,
                "forbidden_count": len(cls.forbidden_names),
            },
            "gamble_650": {
                "triggered": cls.gamble_650_triggered,
                "won": cls.gamble_650_won,
                "resolved": cls.gamble_650_resolved,
            },
            "counters": {
                "shop_visits": cls.shop_visits,
                "new_plus3_count": cls.new_plus3_count,
                "enhance_plus2_count": cls.enhance_plus2_count,
            },
            "checkpoint_12f": cls.checkpoint_12f_record,
            "summary": summary or {},
            "trace": list(cls.run_trace) or [{"t": datetime.now().strftime("%H:%M:%S"), "k": "run_end", "outcome": outcome}],
        }

    @classmethod
    def finalize_and_upload_trace(
        cls,
        outcome: str,
        summary: dict[str, Any] | None = None,
        *,
        sync: bool = False,
    ) -> bool:
        """若用户手动开启了「上传匿名日志」，在后台非阻塞上传单局匿名轨迹（绝不影响爬塔流程）."""
        if cls.trace_uploaded:
            return False
        cls.trace_uploaded = True
        if not cls.enable_telemetry_upload:
            return False
        endpoint = (cls.telemetry_endpoint or "").strip()
        if not endpoint:
            logger.debug("[自动毕业爬塔] 已开启匿名日志上传，但尚未配置中转服务地址，跳过上传。")
            return False

        payload = cls.build_telemetry_payload(outcome=outcome, summary=summary)
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

        def _post() -> bool:
            # 优先直连自定义域（规避部分本地代理 TLS 波动），失败则自动回退系统代理；全程后台线程不阻塞爬塔
            openers = [
                urllib.request.build_opener(urllib.request.ProxyHandler({})),
                urllib.request.build_opener(urllib.request.ProxyHandler()),
            ]
            last_exc: Exception | None = None
            for opener in openers:
                try:
                    req = urllib.request.Request(
                        endpoint,
                        data=body,
                        method="POST",
                        headers={
                            "Content-Type": "application/json; charset=utf-8",
                            "User-Agent": f"AutoTowerEX/{U650_SCRIPT_VERSION}",
                        },
                    )
                    with opener.open(req, timeout=15) as resp:
                        ok = 200 <= int(getattr(resp, "status", 200)) < 300
                    if ok:
                        logger.info(f"[自动毕业爬塔] 已匿名上传本局轨迹({outcome}, {len(body)}B)")
                        return True
                except Exception as exc:
                    last_exc = exc
            logger.debug(f"[自动毕业爬塔] 匿名日志上传跳过(不影响本地记录): {last_exc}")
            return False

        if sync:
            return _post()
        threading.Thread(target=_post, name="AutoTowerEX-Telemetry", daemon=True).start()
        return True

    @classmethod
    def set_discovered_concertos(
        cls,
        disc_names: list[str],
        harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]],
        *,
        disc_ids: list[int] | tuple[int, ...] | None = None,
        harmony_weights: list[int] | tuple[int, ...] | None = None,
        base_harmony_weights: list[int] | tuple[int, ...] | None = None,
    ) -> None:
        if not harmonies_spec:
            return
        cls.concertos_discovered = True
        cls.discovered_discs = list(disc_names)
        cls.harmonies_spec = harmonies_spec
        from .discs import _infer_harmony_weights, apply_harmony_overrides

        has_explicit_base = (
            base_harmony_weights is not None
            and len(base_harmony_weights) == len(harmonies_spec)
        )
        if has_explicit_base:
            inferred_base = [max(0, min(3, int(w))) for w in base_harmony_weights]
        else:
            inferred_base = _infer_harmony_weights(
                list(disc_names), harmonies_spec, disc_ids=disc_ids
            )
        cls.base_harmony_weights = list(inferred_base)
        if harmony_weights is not None and len(harmony_weights) == len(harmonies_spec):
            cls.harmony_weights = [int(w) for w in harmony_weights]
            if not has_explicit_base:
                for i, w_val in enumerate(cls.harmony_weights):
                    if 0 <= w_val <= 3:
                        cls.base_harmony_weights[i] = w_val
        else:
            cls.harmony_weights = apply_harmony_overrides(
                harmonies_spec,
                inferred_base,
                cls.harmony_overrides,
                disc_names=disc_names,
                disc_ids=disc_ids,
            )
            if cls.harmony_overrides and cls.harmony_weights != inferred_base:
                diff_tags = [
                    f"{harmonies_spec[i][0]}({inferred_base[i]}->{cls.harmony_weights[i]})"
                    for i in range(len(harmonies_spec))
                    if cls.harmony_weights[i] != inferred_base[i]
                ]
                logger.info(f"[通用650] 协奏手动调权已生效: {', '.join(diff_tags)}")
        # 统计各音符在 6 协奏中出现频次，总母本优先取主控属性音符或出现最多者
        freq: dict[str, int] = {}
        for _, lv_rows in harmonies_spec:
            seen_in_h: set[str] = set()
            for _, need in lv_rows:
                seen_in_h.update(need.keys())
            for mid in seen_in_h:
                freq[mid] = freq.get(mid, 0) + 1
        elem_mel = str(cls.decoded_preset.get("master_melody") or "")
        if freq:
            # 最高协奏复用频次优先定母本，同频时主控属性音符优先（适配跨属性混搭主秘纹）
            cls.master_note = max(
                freq.keys(),
                key=lambda m: (freq[m], 1 if m == elem_mel else 0, m),
            )
        elif elem_mel:
            cls.master_note = elem_mel
        # 按母本优先 + 出现频次排序核心音符列表
        ordered = sorted(
            freq.keys(),
            key=lambda m: (0 if m == cls.master_note else 1, -freq[m], m),
        )
        cls.core_note_ids = ordered
        cls.core_note_freq = dict(freq)


def _lang_ocr(key: str, lang: str | None = None) -> list[str]:
    return lang_ocr(key, Universal650State.lang if lang is None else lang)


def _match_melody_in_text(text: str, lang: str | None = None) -> str | None:
    return match_melody_in_text(text, Universal650State.lang if lang is None else lang)


def _compute_harmonies_from_notes(note_counts, harmonies_spec=None):
    return _calculate_harmonies(note_counts, Universal650State.harmonies_spec if harmonies_spec is None else harmonies_spec)


def _compute_harmony_sum(note_counts, harmonies_spec=None):
    return _calculate_harmony_sum(note_counts, Universal650State.harmonies_spec if harmonies_spec is None else harmonies_spec)


def _plan_note_edit(note_counts, harmonies_spec=None, *, base_score_no_h: int | None = None):
    spec = Universal650State.harmonies_spec if harmonies_spec is None else harmonies_spec
    weights = (
        Universal650State.harmony_weights
        if len(Universal650State.harmony_weights) == len(spec)
        else None
    )
    if Universal650State.enable_ceiling_core:
        from .ceiling_core import EconomyEngine

        plan, _, _ = EconomyEngine.plan_ceiling_note_edit(
            note_counts,
            spec,
            harmony_weights=weights,
            base_score_no_h=base_score_no_h,
        )
        return plan
    return _harmony_mod._plan_note_edit(
        note_counts,
        spec,
        harmony_weights=weights,
        base_score_no_h=base_score_no_h,
    )
