"""
通用 650 刷纪录自定义脚本（预设码全队适配版 · 入口与兼容门面）

模块化结构（`custom.climb_tower.auto_tower_ex`）：
- `preset.py`            预设码解码、潜能优先表与五区服字典
- `harmony.py`           协奏等级与 15 枚共享改档/保底求解器
- `potential.py`         潜能库存模型、改档收益与单屏决策引擎
- `screen.py`            Maa 截图、点击、OCR、钱包读取与价格粘连修正
- `state.py`             跨节点状态、原子断点快照与可选匿名遥测
- `discs.py`             主秘纹与 6 组协奏阈值解析（开打前 / 背包）
- `progress.py`          核心/偏主控进度、五档动态音符权重与 12 层体检
- `events.py`            随机事件自定义规则与事件识别器
- `prep.py`              任务入口准备、自动切塔、切队与开打前读取
- `abort.py`             650 判定、早退分解状态机与循环控制器
- `shop_strategy.py`     商店特饮/音符策略、19 层门槛与 20 层尾页求解
- `shop.py`              商店处理器、商店主动作与离店动作
- `potential_handler.py` 高速三卡选牌处理器与识别器
- `settlement.py`        通关结算读取与完整纪录文字日志

本文件保留全部历史导入符号与 MaaStellaSora 节点注册入口，对外完全兼容。
"""

from __future__ import annotations

import itertools
import time

from custom.climb_tower.climb_tower_event.main import EventRecognition
from custom.climb_tower.climb_tower_potential.context import Potential
from custom.climb_tower.climb_tower_potential.handler_json import AssistantPriorityHandler
from custom.climb_tower.climb_tower_potential.main import ChoosePotentialRecognition
from custom.climb_tower.climb_tower_potential.state import State
from custom.climb_tower.climb_tower_shop import pipeline as shop_pipeline
from custom.climb_tower.climb_tower_shop.handler import ShopHandler
from custom.climb_tower.climb_tower_shop.interactor import ShopInteractor
from custom.climb_tower.climb_tower_shop.main import ShopAction

from custom.climb_tower.auto_tower_ex import get_u650_logger
from custom.climb_tower.auto_tower_ex.abort import (
    Universal650AbortAndDecomposeAction,
    Universal650EarlyAbortRecognition,
    Universal650LoopAction,
    Universal650PopupClickAction,
    _evaluate_650_from_coins_u650,
)
from custom.climb_tower.auto_tower_ex.discs import (
    _build_harmonies_spec_from_disc_ids,
    _build_harmonies_spec_from_disc_names,
    _discover_concertos_from_bag_image,
    _discover_concertos_from_setup_image,
    _load_merged_disc_rules,
    _pick_localized_name,
    _resolve_disc_from_overlay,
)
from custom.climb_tower.auto_tower_ex.events import (
    Universal650EventRecognition,
    _find_30_coin_choice,
    _find_free_leave_choice,
    u650_buy_random_notes_if_junk_low,
    u650_ceiling_choose_event,
    u650_pick_event102_potential,
    u650_pick_free_potential,
    u650_pick_lowest_core_note,
    u650_track_650_gamble,
    u650_trade_notes_for_coins_if_needed,
)
from custom.climb_tower.auto_tower_ex.harmony import (
    NOTE_COUNT_LIMIT,
    NOTE_EDIT_LIMIT,
    HarmonyCoverage,
    HarmonyPlan,
    _compute_harmonies_from_notes as _calculate_harmonies,
    _compute_harmony_sum as _calculate_harmony_sum,
    _plan_harmony_coverage,
    _plan_note_edit as _calculate_note_edit,
)
from custom.climb_tower.auto_tower_ex.potential import (
    POTENTIAL_EDIT_LIMIT,
    CoreProgress,
    HypercarryProgress,
    _Donor,
    _Offer,
    _Pick,
    _PotentialDecision,
    _PotentialInventory,
    _SealCandidate,
    _donor_edit_gain,
    _donor_levels,
)
from custom.climb_tower.auto_tower_ex.potential_handler import (
    Universal650ChoosePotentialRecognition,
    Universal650PriorityHandler,
)
from custom.climb_tower.auto_tower_ex.prep import (
    Universal650PreparationAction,
    Universal650ReadSetupAndStartAction,
    Universal650SelectPartyAction,
    _detect_current_party_from_image,
)
from custom.climb_tower.auto_tower_ex.preset import (
    ALL_MELODY_CN_NAMES,
    CATALOG_PATH,
    ELEMENT_TO_TOWER,
    LANG_EVENT_KEYWORDS,
    LANG_OCR,
    MELODY_CN_TO_ID,
    MELODY_ID_TO_CN,
    MELODY_NAMES_BY_LANG,
    SUPPORTED_LANGS,
    _normalize_lang,
    build_priority_list_from_decoded,
    decode_share_code,
    lang_ocr,
    load_trekker_catalog,
    match_melody_in_text,
    parse_forbidden_list,
)
from custom.climb_tower.auto_tower_ex.progress import (
    NOTE_TIER_POST_SHOP_BASELINE_D,
    NOTE_WEIGHT_PROFILES,
    NoteWeightProfile,
    _are_final_notes_verified,
    _compute_base_note_tier,
    _compute_hypercarry_mode,
    _core_progress,
    _count_total_lv6_cores,
    _count_unopened_t0_cores,
    _current_build_key,
    _current_core_note_counts_u650,
    _donor_inventory_reliable,
    _effective_donor_enabled,
    _evaluate_12f_checkpoint_universal,
    _get_active_note_profile,
    _get_event_note_profile,
    _get_stage_baseline_d,
    _hypercarry_progress,
    _initial_effective_note_tier,
    _is_edit_graduated,
    _is_hypercarry_main_unopened,
    _missing_core_levels_u650,
    _normalize_owned_potentials,
    _parse_valid_note_tier,
    _potential_edit_inventory,
    _potential_identity,
    _resolve_effective_note_tier,
    _role_can_supply_levels,
    _scaled_f12_note_thresholds,
    _verified_harmony_counts,
)
from custom.climb_tower.auto_tower_ex.screen import (
    SHOP_PRICE_GLITCH_MAP,
    _capture,
    _click_box_center,
    _ocr_region,
    _read_wallet_coins,
    _sanitize_shop_item_price,
)
from custom.climb_tower.auto_tower_ex.settlement import Universal650RecordLogAction
from custom.climb_tower.auto_tower_ex.shop import (
    Universal650LeaveShopAction,
    Universal650ShopAction,
    Universal650ShopHandler,
    _infer_cold_resume_shop_visit,
)
from custom.climb_tower.auto_tower_ex.shop_strategy import (
    U650_DRINK_BUY_STRATEGY,
    U650_HC_F20_SPEC_DRINK_STRATEGY,
    U650_HIGH_PRICE_DRINKS_STRATEGY,
    U650_POST_NOTE_HIGH_PRICE_DRINKS_STRATEGY,
    UNIVERSAL650_MELODY_STRATEGY,
    URGENT_REMAINING_DRINKS_STRATEGY,
    _buy_universal650_melody,
    _f12_note_signature,
    _f19_hypercarry_refresh_blocked,
    _f19_next_post_regular_enhance_cost,
    _final_harmony_floor_reserve,
    _harmony_purchase_gain,
    _hc_f20_spec_drink_u650,
    _high_price_drink_u650,
    _post_note_high_price_drink_u650,
    _select_final_notes,
    _shop_harmony_coverage,
    _shop_harmony_stock,
    _should_cap_surplus_notes_for_9k,
    _u650_sort_drink,
    _universal650_select_melody_item,
    _urgent_remaining_drink_u650,
    _would_break_critical_refresh,
)
from custom.climb_tower.auto_tower_ex.state import (
    FAST_POTENTIAL_PIPELINE_OVERRIDES,
    PARTY_DOT_CENTERS,
    PARTY_LEFT_ARROW,
    PARTY_RIGHT_ARROW,
    PARTY_TITLE_ROI,
    SETUP_MAIN_DISC_ROIS,
    SHOP_POTENTIAL_SOURCES,
    U650_DEFAULT_LOG_PATH,
    U650_SCRIPT_VERSION,
    U650_SHOP_ABORT_NODE,
    U650_TELEMETRY_ENDPOINT,
    Universal650State,
    _compute_harmonies_from_notes,
    _compute_harmony_sum,
    _lang_ocr,
    _match_melody_in_text,
    _plan_note_edit,
)

logger = get_u650_logger()

__all__ = [
    "Universal650State",
    "Universal650PreparationAction",
    "Universal650SelectPartyAction",
    "Universal650ReadSetupAndStartAction",
    "Universal650PopupClickAction",
    "Universal650EarlyAbortRecognition",
    "Universal650ShopHandler",
    "Universal650ShopAction",
    "Universal650LeaveShopAction",
    "Universal650AbortAndDecomposeAction",
    "Universal650LoopAction",
    "Universal650RecordLogAction",
    "Universal650PriorityHandler",
    "Universal650ChoosePotentialRecognition",
    "Universal650EventRecognition",
]
