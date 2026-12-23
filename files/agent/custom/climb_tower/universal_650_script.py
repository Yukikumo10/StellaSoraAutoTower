"""
通用 650 刷纪录自定义脚本（预设码全队适配版）

核心特性：
1. 仅需输入游戏内「潜能预设码」即可全自动适配任意属性/任意三人配队：
   - 自动解码 27/59 字节预设码，区分粉卡、Lv.6 目标、Lv.1♥ 机制卡与替补；
   - 按主控属性自动切换「水风 / 火暗 / 光土」属性塔；
   - `Lv.1~5` 备选绝不偷吃 `Lv.6` 核心的全局 10 次 +3 额度，全条目 `no_enhance: true` 不抢强化机，平时不占正常抓位，仅在刷满 2 次兜底或该角色 Lv.6 核心全满后解锁（拿到多级可作改档抽血包）。
2. 零手动填秘纹：5 层商店进店扫背包时，复用本体内置 `note_setup_reader.read_bag_skill_page` + `note_catalog` 在同一张背包截图里自动识别 3 张主秘纹与全部 6 协奏的 Lv.1~5 精确阈值并跨局缓存，驱动：
   - 两阶段动态买音符（防主音符与长板溢出）；
   - 20 层最终页比较购前购后共享 15 枚改档的可达协奏上限，结算仅给出建议；
   - Event 107 / 108 动态最短板核心音符与杂音符防溢出。
3. 两道高效漏斗（650/5 层 + 12 层）：
   - 650 未中领完音符中止自动前进早退分解；5 层无 650 早退分解；12 层进店体检早退分解（均不扣目标局数）；
   - 过 12 层全部打完 20 层保存，写入「潜能 + 音符 + 协奏」完整文字日志。
4. 完整复用高速选牌（单次宽幅 OCR + 物理不变量兜底 + 金币轮询刷新）、强化机 5 次 +2 随机分布稳健排序、分楼层商店顺序、19 层富余刷新与 260 币暴富强化。
"""

from __future__ import annotations

import base64
import itertools
import json
import os
import re
import threading
import time
import urllib.request
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, NamedTuple

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.define import OCRResult

from custom.climb_tower.climb_tower_event.custom_rules import custom_rule
from custom.climb_tower.climb_tower_event.main import EventRecognition
from custom.climb_tower.climb_tower_event.models import Choice, EventInfo
from custom.climb_tower.climb_tower_loop import AscensionLoop, HOME_NODE_OFF
from custom.climb_tower.climb_tower_potential.context import Potential
from custom.climb_tower.climb_tower_potential.handler_json import AssistantPriorityHandler
from custom.climb_tower.climb_tower_potential.main import ChoosePotentialRecognition
from custom.climb_tower.climb_tower_potential.state import State
from custom.climb_tower.climb_tower_preparation import AscensionPreparation
from custom.climb_tower.climb_tower_record_scan import (
    LEVEL_NODE,
    LOOP_NODE,
    POTENTIAL_LOCATION_NODE,
    POTENTIAL_RECOGNITION_NODE,
    RecordScanAction,
    UNKNOWN,
)
from custom.climb_tower.climb_tower_shop import pipeline as shop_pipeline
from custom.climb_tower.climb_tower_shop.handler import ShopHandler
from custom.climb_tower.climb_tower_shop.interactor import ShopInteractor
from custom.climb_tower.climb_tower_shop.main import ShopAction
from utils import logger as logger_module

logger = logger_module.get_logger(__name__)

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

SHOP_PRICE_GLITCH_MAP: dict[tuple[str, int], dict[int, int]] = {
    ("melody", 5): {9072: 72, 9045: 45},
    ("melody", 15): {400320: 320, 400200: 200},
    ("potential_drink", 1): {200160: 160, 200100: 100},
}


def _capture(context: Context):
    return context.tasker.controller.post_screencap().wait().get()


def _click_box_center(context: Context, box: list[int] | tuple[int, int, int, int]) -> None:
    x, y, w, h = int(box[0]), int(box[1]), int(box[2]), int(box[3])
    context.tasker.controller.post_click(x + w // 2, y + h // 2).wait()


def _ocr_region(
    context: Context,
    image,
    roi: list[int],
    expected: list[str] | None = None,
    threshold: float = 0.55,
    only_rec: bool = False,
) -> list[OCRResult]:
    param: dict[str, Any] = {
        "roi": roi,
        "threshold": threshold,
        "only_rec": only_rec,
    }
    if expected:
        param["expected"] = expected
    detail = context.run_recognition(
        "NoteOCR_Text",
        image,
        {"NoteOCR_Text": {"recognition": {"type": "OCR", "param": param}}},
    )
    if not (detail and detail.hit):
        return []
    return [r for r in detail.filtered_results if isinstance(r, OCRResult)]


def _read_wallet_coins(context: Context, image) -> int:
    """读取当前辉光币：先尝试事件钱包图标定位(防展开音符栏偏移)，再回退固定右上角 ROI."""
    try:
        wallet_icon = context.run_recognition("星塔_神经网络_定位事件钱包", image)
        if wallet_icon and wallet_icon.hit and wallet_icon.best_result:
            node_data = context.get_node_data("星塔_神经网络_定位事件钱包") or {}
            dx, dy, w, h = node_data.get("attach", {}).get("amount_roi_offset", [26, -2, 65, 25])
            bx, by, _, _ = wallet_icon.best_result.box
            ocr_hits = _ocr_region(
                context,
                image,
                roi=[max(0, int(bx + dx)), max(0, int(by + dy)), int(w), int(h)],
                expected=[r"\d+"],
                threshold=0.5,
                only_rec=True,
            )
            for hit in ocr_hits:
                digits = re.sub(r"\D", "", hit.text.replace("o", "0").replace("O", "0"))
                if digits:
                    return int(digits)
    except Exception:
        pass

    detail = context.run_recognition("星塔_通用_识别当前金币_agent", image)
    if detail and detail.hit and isinstance(detail.best_result, OCRResult):
        digits = re.sub(r"\D", "", detail.best_result.text)
        if digits:
            return int(digits)
    return -1


def _sanitize_shop_item_price(item) -> None:
    """修正商店价格 OCR 把划线原价与折后价粘连的问题（如 9072->72, 9045->45, 400320->320）."""
    cat = "melody" if "melody" in (item.internal_name or "") else item.internal_name
    table = SHOP_PRICE_GLITCH_MAP.get((cat, int(item.quantity or 0)))
    if table and item.price in table:
        fixed = table[item.price]
        logger.info(
            f"[通用650] 修正商店价格OCR粘连: 格子{item.grid_num} {item.display_name}×{item.quantity} ({item.price} -> {fixed})"
        )
        item.price = fixed

U650_SCRIPT_VERSION = "1.1.0"
# 国服 Config 中的 Build*ModifierPointMax 和 DiscSubNoteSkillMaxLevel。
POTENTIAL_EDIT_LIMIT = 5
NOTE_EDIT_LIMIT = 15
NOTE_COUNT_LIMIT = 99
# 匿名战绩日志中转地址（Cloudflare Worker -> 私有日志库；用户默认关闭，仅手动开启后后台静默上传）
U650_TELEMETRY_ENDPOINT = "https://logs.yukikumo.top"
U650_DEFAULT_LOG_PATH = "logs/auto_tower_ex/爬塔纪录日志.txt"
U650_SHOP_ABORT_NODE = "通用650_商店早退触发"
CATALOG_PATH = Path(__file__).resolve().parents[2] / "agent_config" / "tower8_trekker_catalog.json"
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

ALL_MELODY_CN_NAMES: tuple[tuple[str, str], ...] = (
    ("melody_of_aqua", "水之音"),
    ("melody_of_ignis", "火之音"),
    ("melody_of_terra", "地之音"),
    ("melody_of_ventus", "风之音"),
    ("melody_of_lux", "光之音"),
    ("melody_of_umbra", "暗之音"),
    ("melody_of_pummel", "强攻之音"),
    ("melody_of_luck", "幸运之音"),
    ("melody_of_ultimate", "绝招之音"),
    ("melody_of_skill", "技巧之音"),
    ("melody_of_burst", "暴发之音"),
    ("melody_of_focus", "专注之音"),
    ("melody_of_stamina", "体力之音"),
)
MELODY_CN_TO_ID: dict[str, str] = {cn: mid for mid, cn in ALL_MELODY_CN_NAMES}
MELODY_ID_TO_CN: dict[str, str] = {mid: cn for mid, cn in ALL_MELODY_CN_NAMES}

SUPPORTED_LANGS: tuple[str, ...] = ("cn", "tw", "en", "jp", "kr")

# 全 5 区服官方音符名称映射（对齐 MaaStellaSora item_translations.json 与各服 EventOptions.json）
MELODY_NAMES_BY_LANG: dict[str, dict[str, tuple[str, ...]]] = {
    "cn": {mid: (cn,) for mid, cn in ALL_MELODY_CN_NAMES},
    "tw": {
        "melody_of_aqua": ("水之音",),
        "melody_of_ignis": ("火之音",),
        "melody_of_terra": ("地之音",),
        "melody_of_ventus": ("風之音", "风之音"),
        "melody_of_lux": ("光之音",),
        "melody_of_umbra": ("暗之音",),
        "melody_of_pummel": ("強攻之音", "强攻之音"),
        "melody_of_luck": ("幸運之音", "幸运之音"),
        "melody_of_ultimate": ("絕招之音", "绝招之音"),
        "melody_of_skill": ("技巧之音",),
        "melody_of_burst": ("暴發之音", "爆發之音", "暴发之音"),
        "melody_of_focus": ("專注之音", "专注之音"),
        "melody_of_stamina": ("體力之音", "体力之音"),
    },
    "en": {
        "melody_of_aqua": ("Melody of Water", "Melody of Aqua"),
        "melody_of_ignis": ("Melody of Ignis",),
        "melody_of_terra": ("Melody of Terra",),
        "melody_of_ventus": ("Melody of Ventus",),
        "melody_of_lux": ("Melody of Lux",),
        "melody_of_umbra": ("Melody of Umbra",),
        "melody_of_pummel": ("Melody of Pummel",),
        "melody_of_luck": ("Melody of Luck",),
        "melody_of_ultimate": ("Melody of Ultimate",),
        "melody_of_skill": ("Melody of Skill",),
        "melody_of_burst": ("Melody of Burst",),
        "melody_of_focus": ("Melody of Focus",),
        "melody_of_stamina": ("Melody of Stamina",),
    },
    "jp": {
        "melody_of_aqua": ("水の音符",),
        "melody_of_ignis": ("火の音符",),
        "melody_of_terra": ("地の音符",),
        "melody_of_ventus": ("風の音符",),
        "melody_of_lux": ("光の音符",),
        "melody_of_umbra": ("闇の音符",),
        "melody_of_pummel": ("強撃の音符",),
        "melody_of_luck": ("幸運の音符",),
        "melody_of_ultimate": ("必殺の音符",),
        "melody_of_skill": ("器用の音符",),
        "melody_of_burst": ("爆発の音符",),
        "melody_of_focus": ("集中の音符",),
        "melody_of_stamina": ("体力の音符",),
    },
    "kr": {
        "melody_of_aqua": ("물의 소리",),
        "melody_of_ignis": ("불의 소리",),
        "melody_of_terra": ("땅의 소리",),
        "melody_of_ventus": ("바람의 소리",),
        "melody_of_lux": ("빛의 소리",),
        "melody_of_umbra": ("어둠의 소리",),
        "melody_of_pummel": ("강공의 소리",),
        "melody_of_luck": ("행운의 소리", "운의 소리"),
        "melody_of_ultimate": ("필살기의 소리",),
        "melody_of_skill": ("기술의 소리",),
        "melody_of_burst": ("폭발의 소리",),
        "melody_of_focus": ("집중의 소리", "집품의 소리"),
        "melody_of_stamina": ("체력의 소리",),
    },
}

LANG_EVENT_KEYWORDS: dict[str, dict[str, tuple[str, ...]]] = {
    "cn": {"support": ("援护",), "main": ("主控",), "spend": ("消耗",)},
    "tw": {"support": ("援護", "援护"), "main": ("主控",), "spend": ("消耗",)},
    "en": {"support": ("Support", "support"), "main": ("Main", "main"), "spend": ("Spend", "spend")},
    "jp": {"support": ("支援",), "main": ("主力",), "spend": ("消費",)},
    "kr": {"support": ("지원",), "main": ("메인",), "spend": ("소모",)},
}

# 全 5 区服官方 UI OCR 正则表（直接提取自各服官方 UIText.json）
LANG_OCR: dict[str, dict[str, list[str]]] = {
    "cn": {
        "party_title": [r"队\s*伍\s*[1-6]", r"[1-6]"],
        "modal_give_up": [r"^放\s*弃$", r"放弃探索", r"放弃速通", r"结束探索"],
        "modal_confirm": [r"^确\s*认$", r"^确\s*定$", r"^分\s*解$", r"确认分解", r"确认放弃", r"确认销毁"],
        "decomp": [r"放弃[纪紀]录", r"放弃保存", r"^分\s*解$", r"分解[纪紀]录", r"解散[纪紀]录"],
        "locked": [r"已锁", r"已锁定"],
        "favorite": [r"偏\s*好"],
        "disc_skills_tab": [r"秘[纹紋]技能"],
        "note_banner": [r"获得音符", r"得音符"],
        "auto_running": [r"自动前进中"],
        "auto_paused": [r"^自动前进$"],
        "bag_tip": [r"协奏技能可通过收集音符"],
        "next_skip": [r"下一条", r"跳过"],
    },
    "tw": {
        "party_title": [r"隊\s*伍\s*[1-6]", r"队\s*伍\s*[1-6]", r"[1-6]"],
        "modal_give_up": [r"^放\s*棄$", r"^放\s*弃$", r"放棄探索", r"放棄速通", r"結束探索"],
        "modal_confirm": [r"^確\s*認$", r"^確\s*定$", r"^分\s*解$", r"確認分解", r"確認放棄", r"確認銷毀"],
        "decomp": [r"放棄[紀纪]錄", r"放棄保存", r"^分\s*解$", r"分解[紀纪]錄"],
        "locked": [r"已鎖", r"已鎖定"],
        "favorite": [r"偏\s*好"],
        "disc_skills_tab": [r"[秘祕][纹紋]技能"],
        "note_banner": [r"獲得音符", r"得音符"],
        "auto_running": [r"自動前進中"],
        "auto_paused": [r"^自動前進$"],
        "bag_tip": [r"協奏技能可透過收集音符"],
        "next_skip": [r"下一條", r"跳過"],
    },
    "en": {
        "party_title": [r"Squad\s*[1-6]", r"[1-6]"],
        "modal_give_up": [r"Give\s*Up", r"Abandon"],
        "modal_confirm": [r"^Confirm$", r"^OK$", r"Dissolve", r"Give\s*Up\s*Record"],
        "decomp": [r"Give\s*Up\s*Record", r"Dissolve", r"Abandon"],
        "locked": [r"Locked"],
        "favorite": [r"Favorite"],
        "disc_skills_tab": [r"Disc\s*Skills"],
        "note_banner": [r"Musical\s*Notes?\s*Acquired", r"Notes?\s*Acquired"],
        "auto_running": [r"Auto[- ]?advance\s*in\s*progress"],
        "auto_paused": [r"^Auto[- ]?advance$"],
        "bag_tip": [r"Harmony\s*Skills?"],
        "next_skip": [r"^Next$", r"^Skip$"],
    },
    "jp": {
        "party_title": [r"チーム\s*[1-6]", r"[1-6]"],
        "modal_give_up": [r"^撤\s*退$", r"探索.*撤退", r"諦める"],
        "modal_confirm": [r"^確\s*認$", r"^分\s*解$", r"記録破棄", r"破棄"],
        "decomp": [r"記録破棄", r"^破\s*棄$", r"^分\s*解$"],
        "locked": [r"ロック済", r"ロック"],
        "favorite": [r"登\s*録"],
        "disc_skills_tab": [r"ロスレコスキル"],
        "note_banner": [r"音符獲得"],
        "auto_running": [r"自動前進中"],
        "auto_paused": [r"^自動前進$"],
        "bag_tip": [r"アシスト効果"],
        "next_skip": [r"次へ", r"SKIP", r"スキップ"],
    },
    "kr": {
        "party_title": [r"팀\s*[1-6]", r"[1-6]"],
        "modal_give_up": [r"^포\s*기$", r"탐색.*포기"],
        "modal_confirm": [r"^확\s*인$", r"^분\s*해$", r"기록\s*포기"],
        "decomp": [r"기록\s*포기", r"^분\s*해$"],
        "locked": [r"잠\s*김"],
        "favorite": [r"선\s*호"],
        "disc_skills_tab": [r"레코드\s*스킬"],
        "note_banner": [r"소리\s*획득"],
        "auto_running": [r"자동\s*진행\s*중"],
        "auto_paused": [r"^자동\s*진행$"],
        "bag_tip": [r"협주\s*스킬"],
        "next_skip": [r"다음", r"스킵"],
    },
}


def _normalize_lang(lang: str | None) -> str:
    v = str(lang or "cn").strip().lower()
    if v in ("zh_cn", "zh-cn", "cn"):
        return "cn"
    if v in ("zh_tw", "zh-tw", "zh_hant", "tw"):
        return "tw"
    if v in ("en_us", "en-us", "en"):
        return "en"
    if v in ("ja_jp", "ja-jp", "ja", "jp"):
        return "jp"
    if v in ("ko_kr", "ko-kr", "ko", "kr"):
        return "kr"
    return "cn"


def _lang_ocr(key: str, lang: str | None = None) -> list[str]:
    lg = _normalize_lang(lang if lang is not None else Universal650State.lang)
    table = LANG_OCR.get(lg) or LANG_OCR["cn"]
    return list(table.get(key) or LANG_OCR["cn"].get(key) or [])


def _match_melody_in_text(text: str, lang: str | None = None) -> str | None:
    """在事件后果文本中识别音符 ID（先查当前区服，再兜底全 5 区服官方音符名）."""
    if not text:
        return None
    lg = _normalize_lang(lang if lang is not None else Universal650State.lang)
    order = [lg] + [x for x in SUPPORTED_LANGS if x != lg]
    text_low = text.lower()
    for cur_lang in order:
        mapping = MELODY_NAMES_BY_LANG.get(cur_lang) or {}
        for mid, aliases in mapping.items():
            for alias in aliases:
                if cur_lang == "en":
                    if alias.lower() in text_low:
                        return mid
                elif alias in text:
                    return mid
    return None

ELEMENT_TO_TOWER: dict[str, tuple[str, list[str]]] = {
    "水": (
        "ClimbTower_agent/爬塔_水风__384_271_129_39__334_221_229_139.png",
        ["melody_of_aqua", "melody_of_ventus"],
    ),
    "风": (
        "ClimbTower_agent/爬塔_水风__384_271_129_39__334_221_229_139.png",
        ["melody_of_aqua", "melody_of_ventus"],
    ),
    "火": (
        "ClimbTower_agent/爬塔_火暗__381_404_129_39__331_354_229_139.png",
        ["melody_of_ignis", "melody_of_umbra"],
    ),
    "暗": (
        "ClimbTower_agent/爬塔_火暗__381_404_129_39__331_354_229_139.png",
        ["melody_of_ignis", "melody_of_umbra"],
    ),
    "光": (
        "ClimbTower_agent/爬塔_光土__387_137_124_45__337_87_224_145.png",
        ["melody_of_lux", "melody_of_terra"],
    ),
    "地": (
        "ClimbTower_agent/爬塔_光土__387_137_124_45__337_87_224_145.png",
        ["melody_of_lux", "melody_of_terra"],
    ),
}

_CATALOG_CACHE: dict[str, Any] | None = None


def load_trekker_catalog(path: Path = CATALOG_PATH) -> dict[str, Any]:
    global _CATALOG_CACHE
    if _CATALOG_CACHE is None or path != CATALOG_PATH:
        data = json.loads(path.read_text(encoding="utf-8"))
        if path == CATALOG_PATH:
            _CATALOG_CACHE = data
        return data
    return _CATALOG_CACHE


def parse_forbidden_list(raw: str) -> set[str]:
    if not raw:
        return set()
    return {tok.strip() for tok in re.split(r"[,，、;；\s]+", str(raw)) if tok.strip()}


def decode_share_code(code: str, catalog: dict[str, Any] | None = None, lang: str = "cn") -> dict[str, Any]:
    """解码星塔潜能预设码（同时兼容 27 字节旧码与 59 字节新版含秘纹/标记扩展码）：
    - 字节 0..11: 3 个大端 uint32 旅人 ID [主控, 援护1, 援护2]
    - 字节 12..26: 3 × 40 bit 块，每块 = 4 位核心粉卡开关 + 12 × 3 位目标等级(0..6)
    - 可选扩展段 (长度 >= 52 且字节 27 == 0xB7):
      - 字节 28..39: 3 个大端 uint32 主位秘纹 ID（自动预解析全部 6 协奏）
      - 字节 40..51: 3 个大端 uint32 辅位秘纹 ID
    - 可选潜能心标段 (长度 >= 59 且字节 52..53 == 0x00 0xC5):
      - 字节 54..58 (40 bit): 3 × 12 bit 常规潜能心标 (♥) 位图 + 尾部 4 bit 补零（MSB 高位优先）
    规则约定：
    - 目标等级 == 6 的常规潜能为必满核心；若仅部分 Lv.6 打了 ♥ 心标，自动拆分 T0(带♥主核) / T1(无♥次核)；全标或全不标保持平级。
    - 目标等级 == 1 且打了 ♥ 心标：视为「必抓 1 级保机制核」(`max_level=1, level_span=1, no_upgrade=True, no_enhance=True`)，正常抽牌 `refresh=0` 出 `0->1` 即可直接拿下，拿到 1 级后绝不再升级/不进强化机，也不占全队替补 6 级上限。
    - 其余不满 6 级（Lv.1 无 ♥ 以及 Lv.2~5）：全部归为替补（按 5>4>3>2>1 排优先，同级带 ♥ 优先，全条目 no_enhance=True，全队总和 <= 6 级）。
    """
    cleaned = re.sub(r"\s+", "", str(code or ""))
    if not cleaned:
        raise ValueError("预设码为空，请在任务选项中粘贴游戏内导出的潜能预设码")
    # 兼容缺尾部 = 的 Base64
    pad = (-len(cleaned)) % 4
    try:
        raw = base64.b64decode(cleaned + ("=" * pad))
    except Exception as exc:
        raise ValueError(f"预设码 Base64 解码失败: {exc}") from exc
    if len(raw) < 27:
        raise ValueError(f"预设码长度异常：期望至少 27 字节，实际 {len(raw)} 字节")

    main_disc_ids: list[int] = []
    assist_disc_ids: list[int] = []
    if len(raw) >= 52 and raw[27] == 0xB7:
        main_disc_ids = [int.from_bytes(raw[28 + i * 4 : 32 + i * 4], "big") for i in range(3)]
        main_disc_ids = [d for d in main_disc_ids if d > 0]
        assist_disc_ids = [int.from_bytes(raw[40 + i * 4 : 44 + i * 4], "big") for i in range(3)]
        assist_disc_ids = [d for d in assist_disc_ids if d > 0]

    has_heart_section = len(raw) >= 59 and raw[27] == 0xB7 and raw[52] == 0x00 and raw[53] == 0xC5
    mark_val = int.from_bytes(raw[54:59], "big") if has_heart_section else 0

    cat = catalog if catalog is not None else load_trekker_catalog()
    lang_norm = _normalize_lang(lang)
    trekkers_map = cat.get("trekkers") or {}
    cids = [int.from_bytes(raw[i * 4 : (i + 1) * 4], "big") for i in range(3)]
    bit_val = int.from_bytes(raw[12:27], "big")

    parsed_trekkers: list[dict[str, Any]] = []
    for idx, cid in enumerate(cids):
        tinfo = trekkers_map.get(str(cid))
        if not tinfo:
            raise ValueError(f"角色底表中未找到旅人 ID={cid}，请更新 tower8_trekker_catalog.json")
        loc_info = (tinfo.get("i18n") or {}).get(lang_norm) if lang_norm != "cn" else None
        t_name = str((loc_info or {}).get("name") or tinfo["name"])
        is_main = idx == 0
        blk = (bit_val >> ((2 - idx) * 40)) & ((1 << 40) - 1)
        if loc_info:
            core_pool = loc_info["master_cores"] if is_main else loc_info["assist_cores"]
            norm_pool = loc_info["master_normals"] if is_main else loc_info["assist_normals"]
        else:
            core_pool = tinfo["master_cores"] if is_main else tinfo["assist_cores"]
            norm_pool = tinfo["master_normals"] if is_main else tinfo["assist_normals"]

        pink_cores = [core_pool[i] for i in range(min(4, len(core_pool))) if (blk >> (39 - i)) & 1]
        m12 = (mark_val >> (4 + (2 - idx) * 12)) & 0xFFF if has_heart_section else 0
        heart_marked = [norm_pool[j] for j in range(min(12, len(norm_pool))) if (m12 >> (11 - j)) & 1]
        heart_set = set(heart_marked)
        lv6_cores: list[str] = []
        lv1_must_have: list[str] = []
        optionals: list[tuple[str, int]] = []
        for j in range(min(12, len(norm_pool))):
            lv = (blk >> (36 - (j + 1) * 3)) & 0x7
            nm = norm_pool[j]
            if lv >= 6:
                lv6_cores.append(nm)
            elif lv == 1 and nm in heart_set:
                lv1_must_have.append(nm)
            elif 1 <= lv <= 5:
                optionals.append((nm, lv))
        # 备选按预设等级 5>4>3>2>1 排先后，同级带 ♥ 心标者优先
        optionals.sort(key=lambda pair: (-pair[1], 0 if pair[0] in heart_set else 1))

        parsed_trekkers.append({
            "slot": idx,
            "role": "main" if is_main else f"assist{idx}",
            "id": cid,
            "name": t_name,
            "element": tinfo["element"],
            "element_melody": tinfo["element_melody"],
            "pink_cores": pink_cores,
            "lv6_cores": lv6_cores,
            "lv6_t0": [c for c in lv6_cores if c in heart_set],
            "lv6_t1": [c for c in lv6_cores if c not in heart_set],
            "lv1_must_have": lv1_must_have,
            "heart_marked": heart_marked,
            "optionals": optionals,
            "all_normals": list(norm_pool),
        })

    total_lv6_t0 = sum(len(t["lv6_t0"]) for t in parsed_trekkers)
    total_lv6_t1 = sum(len(t["lv6_t1"]) for t in parsed_trekkers)
    has_lv6_tier_split = total_lv6_t0 > 0 and total_lv6_t1 > 0

    main_t = parsed_trekkers[0]
    return {
        "code": cleaned,
        "lang": lang_norm,
        "element": main_t["element"],
        "master_melody": main_t["element_melody"],
        "main_trekker": main_t["name"],
        "trekkers": parsed_trekkers,
        "main_disc_ids": main_disc_ids,
        "assist_disc_ids": assist_disc_ids,
        "has_lv6_tier_split": has_lv6_tier_split,
    }


def build_priority_list_from_decoded(
    decoded: dict[str, Any],
    forbidden: set[str] | None = None,
) -> list[dict[str, Any]]:
    """根据解码后的预设码生成原生 json 处理器可用的 priority_list：
    - 核心粉卡: priority 0, no_upgrade=True
    - Lv.6 主力核心: 主控开卡 2 / 援护开卡 3 (level_span=2); 主控升级 5 / 援护升级 6; refresh=2 兜底 0->1 (12/13)
    - Lv.1~5 备选: 绝不占正常抓位、全条目 no_enhance=True；仅在该角色 Lv.6 核心全满 Lv.6 后解锁冲上限(9~13)，
      或在 refresh=2 兜底时按 5>4>3>2>1 顺序接盘(14~18)且不锁死 max_level，拿到多级可用于改档抽血。
    """
    bad = forbidden or set()
    rules: list[dict[str, Any]] = []

    # 1) 核心粉卡 (priority 0)
    for t in decoded["trekkers"]:
        pinks = [p for p in t["pink_cores"] if p not in bad]
        if pinks:
            rules.append({
                "trekker": t["name"],
                "potential": pinks,
                "priority": 0,
                "no_upgrade": True,
            })

    # 2) Lv.6 主力核心开卡 (0->2/3)
    # 若预设码中仅部分 Lv.6 打了 ♥ 心标，则自动分 T0(带♥, prio 2) > T1(无♥, 主控 4 / 援护 5)；
    # 若全标或全未标，则维持原平级规则 (主控 2 / 援护 3)。
    tier_split = bool(decoded.get("has_lv6_tier_split", False))
    if tier_split:
        for t in decoded["trekkers"]:
            t0 = [p for p in t.get("lv6_t0", []) if p not in bad]
            if t0:
                rules.append({
                    "trekker": t["name"],
                    "potential": t0,
                    "max_level": 1,
                    "level_span": 2,
                    "priority": 2,
                })
        for t in decoded["trekkers"]:
            t1 = [p for p in t.get("lv6_t1", []) if p not in bad]
            if t1:
                rules.append({
                    "trekker": t["name"],
                    "potential": t1,
                    "max_level": 1,
                    "level_span": 2,
                    "priority": 4 if t["slot"] == 0 else 5,
                })
    else:
        for t in decoded["trekkers"]:
            cores = [p for p in t["lv6_cores"] if p not in bad]
            if cores:
                rules.append({
                    "trekker": t["name"],
                    "potential": cores,
                    "max_level": 1,
                    "level_span": 2,
                    "priority": 2 if t["slot"] == 0 else 3,
                })

    # 2.5) Lv.1 + ♥ 必抓 1 级机制核：0->1 直接拿下 (priority 3, max_level=1, level_span=1, no_upgrade=True, no_enhance=True)
    # 排在 Lv.6 开卡 0->2/3 (actual 0~1) 之后、Lv.6 核心升级 (actual 5~8) 之前，确保 1 级机制必进包且拿到后绝不继续升级/不进强化机。
    # 8/7/7 常规位防锁门：常规位容量为主控 6 / 援护 5；仅当该角色 (Lv.6 核心数 + Lv.1+♥ 数) > 常规位容量时
    # （如 5 核援护+1 机制核=6>5 或 6 核主控+1 机制核=7>6），才延后至其全部 Lv.6 核心均已开卡(level>=1)后解锁，避免提前顶满上限锁死最后一张 Lv.6 核心；
    # 其余不超容构筑（如 4+1<=5）开局即可见 0->1 直接拿下，避免压低机制核成核率。
    for t in decoded["trekkers"]:
        cores = [p for p in t["lv6_cores"] if p not in bad]
        must1 = [p for p in t.get("lv1_must_have", []) if p not in bad]
        if must1:
            reg_cap = 6 if t["slot"] == 0 else 5
            entry_m1: dict[str, Any] = {
                "trekker": t["name"],
                "potential": must1,
                "max_level": 1,
                "level_span": 1,
                "priority": 3,
                "no_upgrade": True,
                "no_enhance": True,
            }
            if cores and len(cores) + len(must1) > reg_cap:
                entry_m1["condition"] = [
                    {"trekker": t["name"], "potential": c, "level_at_least": 1}
                    for c in cores
                ]
            rules.append(entry_m1)

    # 3) Lv.6 主力核心升级 (old >= 1):
    # 分档模式: T0 主控 5 / 援护 6，T1 主控 7 / 援护 8；平级模式: 主控 5 / 援护 6
    if tier_split:
        for t in decoded["trekkers"]:
            for cname in [p for p in t.get("lv6_t0", []) if p not in bad]:
                rules.append({
                    "trekker": t["name"],
                    "potential": cname,
                    "priority": 5 if t["slot"] == 0 else 6,
                    "condition": [{"trekker": t["name"], "potential": cname, "level_at_least": 1}],
                })
        for t in decoded["trekkers"]:
            for cname in [p for p in t.get("lv6_t1", []) if p not in bad]:
                rules.append({
                    "trekker": t["name"],
                    "potential": cname,
                    "priority": 7 if t["slot"] == 0 else 8,
                    "condition": [{"trekker": t["name"], "potential": cname, "level_at_least": 1}],
                })
    else:
        for t in decoded["trekkers"]:
            cores = [p for p in t["lv6_cores"] if p not in bad]
            for cname in cores:
                rules.append({
                    "trekker": t["name"],
                    "potential": cname,
                    "priority": 5 if t["slot"] == 0 else 6,
                    "condition": [
                        {"trekker": t["name"], "potential": cname, "level_at_least": 1}
                    ],
                })

    # 4) Lv.1~5 备选：仅在该角色全部 Lv.6 核心均已满级 Lv.6 后解锁（全条目 no_enhance=True，受全队替补总和<=6级上限约束）
    for t in decoded["trekkers"]:
        cores = [p for p in t["lv6_cores"] if p not in bad]
        opts = [(nm, lv) for nm, lv in t["optionals"] if nm not in bad]
        if not opts:
            continue
        by_lv: dict[int, list[str]] = {}
        for nm, lv in opts:
            by_lv.setdefault(lv, []).append(nm)
        full_cond = [{"trekker": t["name"], "potential": c, "level_at_least": 1} for c in cores]
        if cores:
            full_cond.append({"trekker": t["name"], "count_at_least": len(cores), "level_at_least": 6})
        for lv in (5, 4, 3, 2, 1):
            names = by_lv.get(lv)
            if not names:
                continue
            prio = 9 + (5 - lv)
            entry_open: dict[str, Any] = {
                "trekker": t["name"],
                "potential": names,
                "max_level": 1,
                "level_span": 2,
                "priority": prio,
                "no_enhance": True,
            }
            if full_cond:
                entry_open["condition"] = list(full_cond)
            rules.append(entry_open)
            for oname in names:
                entry_upg: dict[str, Any] = {
                    "trekker": t["name"],
                    "potential": oname,
                    "level_span": 2,
                    "priority": prio,
                    "no_enhance": True,
                    "condition": list(full_cond) + [{"trekker": t["name"], "potential": oname, "level_at_least": 1}],
                }
                rules.append(entry_upg)

    # 5) Lv.6 主力核心 refresh=2 放开 0->1 安全网 (分档时 T0 12/13, T1 13/14)
    if tier_split:
        for t in decoded["trekkers"]:
            t0 = [p for p in t.get("lv6_t0", []) if p not in bad]
            if t0:
                rules.append({
                    "trekker": t["name"],
                    "potential": t0,
                    "max_level": 1,
                    "level_span": 1,
                    "refresh": 2,
                    "priority": 12 if t["slot"] == 0 else 13,
                })
        for t in decoded["trekkers"]:
            t1 = [p for p in t.get("lv6_t1", []) if p not in bad]
            if t1:
                rules.append({
                    "trekker": t["name"],
                    "potential": t1,
                    "max_level": 1,
                    "level_span": 1,
                    "refresh": 2,
                    "priority": 13 if t["slot"] == 0 else 14,
                })
    else:
        for t in decoded["trekkers"]:
            cores = [p for p in t["lv6_cores"] if p not in bad]
            if cores:
                rules.append({
                    "trekker": t["name"],
                    "potential": cores,
                    "max_level": 1,
                    "level_span": 1,
                    "refresh": 2,
                    "priority": 12 if t["slot"] == 0 else 13,
                })

    # 6) Lv.1~5 替补 refresh>=2 接盘（按 5>4>3>2>1 顺序，全条目 no_enhance=True，运行时严格受「全队替补总和<=6级 + 优先升已有单张 + 禁抢+3」约束）
    for lv in (5, 4, 3, 2, 1):
        for t in decoded["trekkers"]:
            names = [nm for nm, olv in t["optionals"] if olv == lv and nm not in bad]
            if not names:
                continue
            rules.append({
                "trekker": t["name"],
                "potential": names,
                "refresh": 2,
                "priority": 15 + (5 - lv),
                "no_enhance": True,
            })

    return rules


# ---------------- 1. 通用 650 跨节点运行状态 ----------------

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
    bag_notes_verified: bool = False
    verified_note_ids: set[str] = set()
    potentials_reliable: bool = True
    stage_baseline_d_overrides: dict[Any, float] = {}

    # 开关与配置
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
    f19_refresh_min_net_coins: int = 1550
    f19_max_refreshes: int = 1
    optional_total_level_cap: int = 6
    max_refresh_general: int = 5
    max_refresh_specified_drink: int = 3

    # 单局运行态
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
    enhance_plus2_count: int = 0
    new_plus3_count: int = 0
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
        f19_refresh_min_net_coins: int = 1550,
        f19_max_refreshes: int = 1,
    ) -> None:
        cls.lang = _normalize_lang(decoded_preset.get("lang"))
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
        cls.master_note = str(decoded_preset.get("master_melody") or "")
        cls.core_note_ids = [cls.master_note] if cls.master_note else []
        cls.core_note_freq = {}
        cls.starting_note_counts = {}
        preset_disc_ids = decoded_preset.get("main_disc_ids") or []
        if len(preset_disc_ids) == 3:
            try:
                d_names, h_spec = _build_harmonies_spec_from_disc_ids(preset_disc_ids)
                if len(d_names) == 3 and len(h_spec) >= 3:
                    cls.set_discovered_concertos(d_names, h_spec)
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
        cls.f19_refresh_min_net_coins = int(f19_refresh_min_net_coins)
        cls.f19_max_refreshes = int(f19_max_refreshes)
        cls.completed_runs = 0
        cls.aborted_runs = 0
        (
            cls.hypercarry_main_mode,
            cls.hypercarry_full_mode,
            cls.hypercarry_light_mode,
            cls.hypercarry_shape,
        ) = _compute_hypercarry_mode()
        cls.base_note_tier = _compute_base_note_tier()
        cls.reset_run()

    @classmethod
    def reset_run(cls) -> None:
        cls.gamble_650_triggered = False
        cls.gamble_650_coins_before = -1
        cls.gamble_650_won = False
        cls.gamble_650_resolved = False
        cls.need_early_abort = False
        cls.abort_reason = ""
        cls.aborted_this_run = False
        cls.shop_visits = 0
        cls.shop_stage = "idle"
        cls.shop_visit_type = ""
        cls.shop_leave_attempts = 0
        cls.f19_refreshes_used = 0
        cls.f19_refresh_pending = 0
        cls.f1_spec_drink_attempted = False
        cls.f1_extra_260_attempted = False
        cls.shop_f19_refreshes_done = 0
        cls.shop_tier_locked_on_page = False
        cls.base_note_tier = _compute_base_note_tier()
        cls.effective_note_tier = _initial_effective_note_tier(cls.base_note_tier)
        cls.effective_note_tier_reason = "init"
        cls.event_note_tier = None
        cls.enhance_plus2_count = 0
        cls.new_plus3_count = 0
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
                "enhance_plus2_count": cls.enhance_plus2_count,
                "new_plus3_count": cls.new_plus3_count,
                "note_counts": {str(k): int(v) for k, v in cls.note_counts.items()},
                "starting_note_counts": {str(k): int(v) for k, v in cls.starting_note_counts.items()},
                "junk_note_count": int(cls.junk_note_count),
                "discovered_discs": list(cls.discovered_discs),
                "harmonies_spec": harmonies_snap,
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
        cls.f19_refreshes_used = max(0, int(data.get("f19_refreshes_used", 0)))
        cls.shop_f19_refreshes_done = cls.f19_refreshes_used
        cls.enhance_plus2_count = max(0, int(data.get("enhance_plus2_count", 0)))
        cls.new_plus3_count = max(0, int(data.get("new_plus3_count", 0)))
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
            pending if cls.shop_stage == "in_shop" and cls.shop_visits == 3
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
                cls.set_discovered_concertos(raw_discs, restored_spec)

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
                if not tn:
                    tn = cls.name_to_trekker.get(nm, "")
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

        cls.resumed_from_checkpoint = True
        cls.potentials_reliable = bool(data.get("potentials_reliable", True))
        if "resumed_without_checkpoint" in data:
            cls.resumed_without_checkpoint = bool(data["resumed_without_checkpoint"])
        else:
            # 兼容 070d19a 旧快照：缺该字段、潜能清单明确不可信且尚未进店时，恢复待首次进店校准状态
            cls.resumed_without_checkpoint = (not cls.potentials_reliable) and (cls.shop_visits == 0)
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
    ) -> None:
        if not harmonies_spec:
            return
        cls.concertos_discovered = True
        cls.discovered_discs = list(disc_names)
        cls.harmonies_spec = harmonies_spec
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


def _compute_harmonies_from_notes(
    note_counts: dict[str, int],
    harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]] | None = None,
) -> list[tuple[str, int]]:
    spec = harmonies_spec if harmonies_spec is not None else Universal650State.harmonies_spec
    out: list[tuple[str, int]] = []
    for name, lv_rows in spec:
        lv_hit = 0
        for lv, need in sorted(lv_rows, key=lambda x: x[0]):
            if need and all(note_counts.get(mid, 0) >= thr for mid, thr in need.items()):
                lv_hit = lv
            else:
                break
        out.append((name, lv_hit))
    return out


def _compute_harmony_sum(
    note_counts: dict[str, int],
    harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]] | None = None,
) -> int:
    return sum(lv for _, lv in _compute_harmonies_from_notes(note_counts, harmonies_spec))


class HarmonyPlan(NamedTuple):
    levels: int
    moved: int
    changes: dict[str, int]


def _plan_note_edit(
    note_counts: dict[str, int],
    harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]] | None = None,
) -> HarmonyPlan:
    """万籁之音：最大化协奏总级数，同级取搬运最少的可行方案。"""
    spec = Universal650State.harmonies_spec if harmonies_spec is None else harmonies_spec
    counts = {k: min(NOTE_COUNT_LIMIT, max(0, int(v))) for k, v in note_counts.items()}
    ids = sorted({k for _, rows in spec for _, need in rows for k in need})
    stock = tuple(counts.get(k, 0) for k in ids)
    total = sum(counts.values())
    # 每个状态是同时满足已处理协奏的最低库存。共享音符取最大需求，不能重复扣。
    zero = (0,) * len(ids)
    # 非协奏库存已够转出时，最优解总能保留全部原有核心音符，合并低档状态。
    lower = stock if total - sum(stock) >= NOTE_EDIT_LIMIT else zero
    states = {lower: 0}
    for _, rows in spec:
        merged = dict(states)  # 允许牺牲某条协奏，给另外几条同时跳档
        required = zero
        for level, need in sorted(rows, key=lambda row: row[0]):
            if not need:
                break
            required = tuple(max(prev, need.get(k, 0)) for k, prev in zip(ids, required))
            if any(n > NOTE_COUNT_LIMIT or n > cur + NOTE_EDIT_LIMIT for n, cur in zip(required, stock)):
                break
            for prev, value in states.items():
                target = tuple(map(max, prev, required))
                score = value + level
                if score <= merged.get(target, -1) or sum(target) > total:
                    continue
                if sum(n - cur for n, cur in zip(target, stock) if n > cur) <= NOTE_EDIT_LIMIT:
                    merged[target] = score
        states = merged

    # sum(target) <= total 保证现有库存里有足够的供体，包含非核心音符。
    def objective(pair):
        target, score = pair
        return score, -sum(n - cur for n, cur in zip(target, stock) if n > cur)

    target, score = max(states.items(), key=objective)
    floors = dict(zip(ids, target))
    changes = {k: n - counts.get(k, 0) for k, n in floors.items() if n > counts.get(k, 0)}
    moved = remaining = sum(changes.values())
    # 优先转出无关的体力、其他非协奏音符，最后才动有协奏需求的余量。
    for k in sorted(counts, key=lambda k: (k in floors, k != "melody_of_stamina", -counts[k], k)):
        if not remaining:
            break
        take = min(remaining, counts[k] - floors.get(k, 0))
        if take > 0:
            changes[k] = -take
            remaining -= take
    return HarmonyPlan(score, moved, changes)


def _load_merged_disc_rules() -> tuple[dict[int, dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """合并本体 note_catalog 与本插件自带 tower8_trekker_catalog.json 中的最新秘纹/协奏覆盖层，
    确保即使 MaaStellaSora 本体底表尚未更新新版本秘纹（如「掌间星芒」「谢幕时刻」），通用版也能开局零盲窗直认。"""
    disc_by_id: dict[int, dict[str, Any]] = {}
    cg_map: dict[str, Any] = {}
    cn_map: dict[str, Any] = {}

    try:
        from custom.climb_tower_neural.note_catalog import load_rules

        rules = load_rules() or {}
        for d in rules.get("discs") or []:
            if d.get("id") is not None:
                disc_by_id[int(d["id"])] = d
        cg_map.update({str(k): v for k, v in (rules.get("concerto_groups") or {}).items()})
        cn_map.update({str(k): v for k, v in (rules.get("concerto_names") or {}).items()})
    except Exception:
        pass

    try:
        overlay = (load_trekker_catalog().get("disc_catalog") or {})
        for d in overlay.get("discs") or []:
            if d.get("id") is not None:
                did = int(d["id"])
                if did not in disc_by_id:
                    disc_by_id[did] = dict(d)
                elif d.get("names"):
                    merged_d = dict(disc_by_id[did])
                    merged_d["names"] = dict(d["names"])
                    disc_by_id[did] = merged_d
        for k, v in (overlay.get("concerto_groups") or {}).items():
            cg_map.setdefault(str(k), v)
        for k, v in (overlay.get("concerto_names") or {}).items():
            ks = str(k)
            if ks not in cn_map:
                cn_map[ks] = dict(v)
            elif isinstance(v, dict) and v.get("names"):
                merged_cn = dict(cn_map[ks])
                merged_cn["names"] = dict(v["names"])
                cn_map[ks] = merged_cn
    except Exception:
        pass

    return disc_by_id, cg_map, cn_map


def _pick_localized_name(obj: dict[str, Any], lang: str | None = None, fallback: str = "") -> str:
    lg = _normalize_lang(lang if lang is not None else Universal650State.lang)
    names = obj.get("names")
    if isinstance(names, dict) and names.get(lg):
        return str(names[lg]).strip()
    if lg == "jp" and obj.get("name_ja"):
        return str(obj["name_ja"]).strip()
    return str(obj.get("name_zh") or fallback).strip()


def _resolve_disc_from_overlay(text: str, disc_by_id: dict[int, dict[str, Any]]) -> dict[str, Any] | None:
    """当本体 resolve_disc_name 未收录新秘纹或非简中服识别时，从合并后的 5 语秘纹表按精确/归一化/相似度匹配."""
    norm_q = re.sub(r"[\s·•,，。!！?？：:（）()\-_~～「」『』'\"’]", "", text or "").lower()
    if not norm_q:
        return None
    best: dict[str, Any] | None = None
    best_score = 0.0
    for d in disc_by_id.values():
        cand_names: list[str] = []
        if d.get("name_zh"):
            cand_names.append(str(d["name_zh"]))
        if d.get("name_ja"):
            cand_names.append(str(d["name_ja"]))
        if isinstance(d.get("names"), dict):
            cand_names.extend(str(v) for v in d["names"].values() if v)
        for nm in cand_names:
            norm_nm = re.sub(r"[\s·•,，。!！?？：:（）()\-_~～「」『』'\"’]", "", nm).lower()
            if not norm_nm:
                continue
            if norm_q == norm_nm:
                return d
            if len(norm_q) >= 2 and (norm_q in norm_nm or norm_nm in norm_q):
                score = min(len(norm_q), len(norm_nm)) / max(len(norm_q), len(norm_nm)) + 0.15
            else:
                score = SequenceMatcher(None, norm_q, norm_nm).ratio()
            if score > best_score:
                best_score = score
                best = d
    return best if best_score >= 0.72 else None


def _build_harmonies_spec_from_disc_ids(disc_ids: list[int], lang: str | None = None) -> tuple[list[str], list[tuple[str, list[tuple[int, dict[str, int]]]]]]:
    """根据新版 59 字节预设码中的主位秘纹 ID 查合并秘纹表，解析出对应区服秘纹名与全部 6 协奏 1~5 级精确阈值."""
    disc_by_id, cg_map, cn_map = _load_merged_disc_rules()
    lg = _normalize_lang(lang if lang is not None else Universal650State.lang)

    matched_names: list[str] = []
    harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]] = []
    seen: set[int] = set()
    for did in disc_ids:
        if did in seen or did not in disc_by_id:
            continue
        seen.add(did)
        disc = disc_by_id[did]
        matched_names.append(_pick_localized_name(disc, lg, fallback=str(did)))
        for gid in disc.get("secondary_group_ids") or []:
            gid_str = str(gid)
            rows = cg_map.get(gid_str) or []
            nm_obj = cn_map.get(gid_str) or {}
            h_name = _pick_localized_name(nm_obj, lg, fallback=f"协奏#{gid}")
            if rows:
                lv_rows = [
                    (int(r["level"]), {k: int(v) for k, v in (r.get("need") or {}).items()})
                    for r in rows
                ]
                harmonies_spec.append((h_name, lv_rows))
    return matched_names, harmonies_spec


def _build_harmonies_spec_from_disc_names(raw_names: list[str], lang: str | None = None) -> tuple[list[str], list[tuple[str, list[tuple[int, dict[str, int]]]]]]:
    """通过本体 note_setup_reader.resolve_disc_name + 合并最新 5 语秘纹覆盖层，将 3 张主秘纹名解析为全部 6 协奏 1~5 级精确阈值."""
    from custom.climb_tower_neural.note_setup_reader import resolve_disc_name

    disc_by_id, cg_map, cn_map = _load_merged_disc_rules()
    lg = _normalize_lang(lang if lang is not None else Universal650State.lang)

    matched_names: list[str] = []
    harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]] = []
    seen_disc_ids: set[int] = set()
    for txt in raw_names:
        if not txt or not txt.strip():
            continue
        disc, _, _ = resolve_disc_name(txt.strip())
        if not disc:
            disc = _resolve_disc_from_overlay(txt.strip(), disc_by_id)
        if not disc:
            continue
        did = disc.get("id")
        if did in seen_disc_ids:
            continue
        seen_disc_ids.add(did)
        matched_names.append(_pick_localized_name(disc_by_id.get(int(did), disc), lg, fallback=txt.strip()))
        for gid in disc.get("secondary_group_ids") or []:
            gid_str = str(gid)
            rows = cg_map.get(gid_str) or []
            nm_obj = cn_map.get(gid_str) or {}
            h_name = _pick_localized_name(nm_obj, lg, fallback=f"协奏#{gid}")
            if rows:
                lv_rows = [
                    (int(r["level"]), {k: int(v) for k, v in (r.get("need") or {}).items()})
                    for r in rows
                ]
                harmonies_spec.append((h_name, lv_rows))
    return matched_names, harmonies_spec


def _discover_concertos_from_setup_image(context: Context, norm_img) -> bool:
    """在「秘纹组合」（点开始战斗前）界面零点击读取：
    1) 左中 3 个主位秘纹白色名称条 -> 解析全部 6 协奏 Lv.1~5 精确阈值与核心音符；
    2) 右侧「总计」列 -> 复用本体 read_setup() 读取开局初始音符数量，彻底消除 1~4 层盲窗。
    """
    try:
        from custom.climb_tower_neural.note_setup_reader import read_setup

        raw_names: list[str] = []
        for roi in SETUP_MAIN_DISC_ROIS:
            hits = _ocr_region(context, norm_img, roi=roi, threshold=0.5)
            hits.sort(key=lambda r: r.box[0])
            txt = "".join((h.text or "").strip() for h in hits).strip()
            raw_names.append(txt)

        disc_names, harmonies_spec = _build_harmonies_spec_from_disc_names(raw_names)

        # 读取右侧开局初始音符供给（无论是否 3 张秘纹全命中，先读到的初始音符直接缓存）
        try:
            setup_res = read_setup(context, norm_img)
            supply = {
                k: int(v)
                for k, v in (setup_res.get("starting_supply") or {}).items()
                if v is not None
            }
            if supply:
                Universal650State.starting_note_counts = dict(supply)
                Universal650State.note_counts.update(supply)
        except Exception as exc_sup:
            logger.debug(f"[通用650] 开打前初始音符供给读取异常（不影响进塔）: {exc_sup}")

        # 3 张主秘纹全部在底表命中（通常产出 6 个协奏）才标记已完全识别；否则留到 5 层背包兜底补齐
        if len(disc_names) == 3 and len(harmonies_spec) >= 3:
            Universal650State.set_discovered_concertos(disc_names, harmonies_spec)
            # 把未在开局供给里出现的核心音符显式补 0，方便 1~4 层精确挑最短板
            for mid in Universal650State.core_note_ids:
                Universal650State.starting_note_counts.setdefault(mid, 0)
                Universal650State.note_counts.setdefault(mid, 0)
            core_cn = [
                f"{MELODY_ID_TO_CN.get(m, m)}:{Universal650State.note_counts.get(m, 0)}"
                for m in Universal650State.core_note_ids
            ]
            logger.info(
                f"[通用650] 开打前零点击识别主秘纹={disc_names} | 协奏={len(harmonies_spec)}个 | "
                f"母本={MELODY_ID_TO_CN.get(Universal650State.master_note, Universal650State.master_note)} | "
                f"开局核心音符={core_cn}"
            )
            return True

        logger.info(
            f"[通用650] 开打前主秘纹未全命中(OCR={raw_names}, 命中={disc_names})，将保留至 5 层商店背包自动识别"
        )
    except Exception as exc:
        logger.warning(f"[通用650] 开打前读取主秘纹异常（将保留至 5 层商店背包兜底）: {exc}")
    return False


def _discover_concertos_from_bag_image(context: Context, norm_img) -> bool:
    """复用本体 note_setup_reader.read_bag_skill_page + 合并 5 语秘纹表，
    从当前已打开的星塔背包截图直接读取 3 张主秘纹与全部协奏 1~5 级精确阈值。"""
    try:
        from custom.climb_tower_neural.note_setup_reader import read_bag_skill_page

        bag_info = read_bag_skill_page(context, norm_img)
        disc_by_id, cg_map, cn_map = _load_merged_disc_rules()
        lg = Universal650State.lang

        disc_names: list[str] = []
        for d in (bag_info.get("main_discs") or []):
            did = d.get("id")
            if did is not None and int(did) in disc_by_id:
                disc_names.append(_pick_localized_name(disc_by_id[int(did)], lg, fallback=str(d.get("name_zh") or d.get("text") or "")))
            else:
                disc_names.append((d.get("name_zh") or d.get("text") or f"秘纹#{d.get('slot', '?')}").strip())

        harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]] = []
        for card in bag_info.get("concertos") or []:
            gid = card.get("group_id")
            if gid is not None:
                gid_str = str(gid)
                rows = cg_map.get(gid_str) or cg_map.get(gid) or []
                nm_obj = cn_map.get(gid_str) or cn_map.get(gid) or {}
                h_name = _pick_localized_name(nm_obj, lg, fallback=f"协奏#{card.get('slot', '?')}")
                if rows:
                    lv_rows = [
                        (int(r["level"]), {k: int(v) for k, v in (r.get("need") or {}).items()})
                        for r in rows
                    ]
                    harmonies_spec.append((h_name, lv_rows))
                    continue
            # 兜底：若未来新版本秘纹尚未进 catalog，则直接用背包卡片当前显示的 need 推算标准阶梯
            disp_need = {k: int(v) for k, v in (card.get("displayed_need") or {}).items() if v is not None}
            if disp_need:
                h_name = f"协奏#{card.get('slot', '?')}"
                is_triple = len(disp_need) >= 3
                steps = (15, 30, 45, 60, 75) if is_triple else (10, 25, 40, 55, 70)
                lv_rows = [(i + 1, {m: thr for m in disp_need}) for i, thr in enumerate(steps)]
                harmonies_spec.append((h_name, lv_rows))

        if harmonies_spec:
            Universal650State.set_discovered_concertos(disc_names, harmonies_spec)
            core_cn = [MELODY_ID_TO_CN.get(m, m) for m in Universal650State.core_note_ids]
            logger.info(
                f"[通用650] 背包自动识别主秘纹={disc_names} | 协奏={len(harmonies_spec)}个 | "
                f"母本={MELODY_ID_TO_CN.get(Universal650State.master_note, Universal650State.master_note)} | "
                f"核心音符={core_cn}"
            )
            return True
    except Exception as exc:
        logger.warning(f"[通用650] 背包自动识别主秘纹/协奏异常（将沿用现有缓存/兜底）: {exc}")
    return False


# ---------------- 2. 事件自定义规则 ----------------

@custom_rule("u650_track_650_gamble")
def u650_track_650_gamble(
    context: Context,
    rule: dict,
    event_info: EventInfo,
    matched_choices: list[Choice],
) -> Choice | None:
    if not matched_choices:
        return None
    img = getattr(context.tasker.controller, "cached_image", None)
    if img is None:
        img = _capture(context)
    coins = _read_wallet_coins(context, img) if img is not None else -1
    Universal650State.gamble_650_triggered = True
    Universal650State.gamble_650_coins_before = coins
    Universal650State.gamble_650_won = False
    Universal650State.gamble_650_resolved = False
    Universal650State.save_checkpoint()
    logger.info(f"[通用650] 检测到 650 赌局事件，赌前金币={coins}，执行下注！")
    return matched_choices[0]


def _find_free_leave_choice(event_info: EventInfo | None) -> Choice | None:
    """在完整事件选项中查找明确免费的退出/无事发生项（绝不凭索引猜测付费或未知项）."""
    if event_info is None or not getattr(event_info, "choices", None):
        return None
    spend_kws = ("消耗", "spend", "消費", "소모", "120", "160", "180", "200")
    free_cons_kws = (
        "无事发生", "什么都不", "無事發生", "什麼都不",
        "nothing happens", "nothing",
        "何も起きない", "何も起こらない",
        "아무 일도", "아무것도",
        "离开", "離開", "leave", "去る", "떠나",
    )
    free_text_kws = (
        "离开", "離開", "算了", "不用了", "放弃", "放棄",
        "leave", "walk away", "never mind", "pass",
        "立ち去る", "やめておく", "離れる",
        "떠난다", "그만둔다", "지나친다",
    )
    for ch in event_info.choices:
        cons = (ch.consequence or "").strip()
        txt = (ch.text or "").strip()
        cons_low = cons.lower()
        txt_low = txt.lower()
        if any(sk in cons_low for sk in spend_kws) or any(sk in txt_low for sk in spend_kws):
            continue
        if any(fk in cons_low for fk in free_cons_kws):
            return ch
        if not cons and any(fk in txt_low for fk in free_text_kws):
            return ch
    return None


@custom_rule("u650_pick_event102_potential")
def u650_pick_event102_potential(
    context: Context,
    rule: dict,
    event_info: EventInfo,
    matched_choices: list[Choice],
) -> Choice | None:
    if not matched_choices:
        return None
    kw = LANG_EVENT_KEYWORDS.get(Universal650State.lang) or LANG_EVENT_KEYWORDS["cn"]
    sup_kws = kw["support"] + ("援护", "援護", "Support", "支援", "지원")
    main_kws = kw["main"] + ("主控", "Main", "主力", "메인")
    assist_choice = next((c for c in matched_choices if any(k in (c.consequence or "") for k in sup_kws)), None)
    main_choice = next((c for c in matched_choices if any(k in (c.consequence or "") for k in main_kws)), None)

    st = Universal650State
    if st.hypercarry_main_mode and st.hc_enable_event102_main:
        hp = _hypercarry_progress()
        if hp.reliable:
            if hp.main_full:
                logger.info(f"[通用650] Event102 偏主控主控已原生满级，回退优先120币援护潜能")
                return assist_choice or main_choice or matched_choices[0]
            # 主控原生未完成（可改档补满仍算原生未完成）：先读钱包，未知保持原事件逻辑
            coins = -1
            if context is not None:
                try:
                    img = getattr(context.tasker.controller, "cached_image", None)
                    if img is None:
                        img = _capture(context)
                    if img is not None:
                        coins = _read_wallet_coins(context, img)
                except Exception:
                    coins = -1
            if coins >= 0:
                if coins >= 160:
                    if main_choice is not None:
                        logger.info(
                            f"[通用650] Event102 偏主控优先160币主控潜能(金币={coins}, 主控缺级={hp.main_gap}, 未开={len(hp.missing_names)})"
                        )
                        return main_choice
                    return assist_choice or matched_choices[0]
                if coins >= 120:
                    if assist_choice is not None:
                        logger.info(f"[通用650] Event102 偏主控余额 {coins} in [120,159]，改选120币援护潜能")
                        return assist_choice
                    free_ch = _find_free_leave_choice(event_info)
                    if free_ch is not None:
                        logger.info(f"[通用650] Event102 偏主控余额 {coins} 不足160且无援护项，选免费退出项「{free_ch.text}」")
                        return free_ch
                    logger.warning(f"[通用650] Event102 偏主控余额 {coins} 不足160且无援护/免费退出项，风险回退")
                    return main_choice or matched_choices[0]
                free_ch = _find_free_leave_choice(event_info)
                if free_ch is not None:
                    logger.info(f"[通用650] Event102 偏主控余额 {coins}<120，选择明确免费退出项「{free_ch.text}」")
                    return free_ch
                logger.warning(f"[通用650] Event102 偏主控余额 {coins}<120 且未识别到明确免费退出项，沿用原回退(存在点付费项风险)")
                return assist_choice or main_choice or matched_choices[0]

    if not assist_choice:
        return main_choice or matched_choices[0]

    main_tk = Universal650State.main_trekker
    main_cores = list(Universal650State.trekker_core_targets.get(main_tk, [])) + list(
        Universal650State.trekker_lv1_must_targets.get(main_tk, [])
    )
    main_missing = [
        c for c in main_cores
        if State.owned_potentials.find_level(c, mode="EXACT", trekker_name=main_tk) <= 0
        and State.owned_potentials.find_level(c, mode="CONTAINS") <= 0
    ]
    if Universal650State.shop_visits >= 2 and main_missing and main_choice:
        logger.info(f"[通用650] Event102 过12层且主控「{main_tk}」仍缺核心 {main_missing}，切选160币主控潜能")
        return main_choice
    logger.info(f"[通用650] Event102 默认选120币援护潜能（省40币，主控未拥有核心={main_missing or '无'}）")
    return assist_choice


@custom_rule("u650_pick_lowest_core_note")
def u650_pick_lowest_core_note(
    context: Context,
    rule: dict,
    event_info: EventInfo,
    matched_choices: list[Choice],
) -> Choice | None:
    if not matched_choices:
        return None
    # 确定当前队伍的核心音符集合（5层店扫背包后精确锁定；首局1~4层用主控属性+常规输出音符兜底）
    if Universal650State.concertos_discovered and Universal650State.core_note_ids:
        active_core = list(Universal650State.core_note_ids)
    else:
        m0 = Universal650State.master_note
        active_core = [m for m in (m0, "melody_of_pummel", "melody_of_luck", "melody_of_ultimate", "melody_of_skill", "melody_of_burst", "melody_of_focus") if m]

    core_set = set(active_core)
    counts = dict(Universal650State.note_counts)
    # 顺手尝试读场景左下角音符条刷新实时库存（失败静默沿用上次缓存）
    try:
        img = getattr(context.tasker.controller, "cached_image", None) if context is not None else None
        if img is not None:
            from custom.climb_tower_neural.note_ocr import normalize_image, read_inventory
            norm_img = img if img.shape[:2] == (720, 1280) else normalize_image(img)
            inv = read_inventory(context, norm_img, "scene")
            for mid, val in (inv.get("counts") or {}).items():
                if mid in core_set and val is not None:
                    counts[mid] = int(val)
            if counts:
                Universal650State.note_counts.update(counts)
    except Exception:
        pass

    master_id = Universal650State.master_note
    master_cnt = counts.get(master_id, 0) if master_id else 0
    freq_map = Universal650State.core_note_freq or {}
    has_backbone = any(v >= 2 for v in freq_map.values())
    profile = _get_event_note_profile()
    paid_coins = -1

    candidates: list[tuple[int, int, int, int, str, Choice]] = []
    spend_kws = ("消耗", "Spend", "spend", "消費", "소모")
    for ch in matched_choices:
        cons = ch.consequence or ""
        is_paid = any(sk in cons for sk in spend_kws)
        matched_id = _match_melody_in_text(cons)
        if not matched_id or matched_id not in core_set:
            continue
        cur = counts.get(matched_id, 0)
        freq = int(freq_map.get(matched_id, 2 if not has_backbone else 1))
        is_fringe = has_backbone and freq <= 1 and matched_id != master_id
        if is_paid and counts:
            mode = profile.event108_paid_mode
            if mode == "strict":
                if is_fringe:
                    continue
                if cur > 30 or (matched_id != master_id and master_cnt > 0 and cur >= master_cnt):
                    continue
                if paid_coins < 0 and context is not None:
                    img_c = getattr(context.tasker.controller, "cached_image", None)
                    if img_c is not None:
                        paid_coins = _read_wallet_coins(context, img_c)
                if 0 <= paid_coins < 1200:
                    continue
            elif mode == "backbone_only":
                if is_fringe:
                    continue
                if matched_id != master_id and master_cnt > 0 and (cur >= master_cnt + 5 or cur >= 55):
                    continue
                if matched_id == master_id and cur >= 60:
                    continue
            elif mode == "aggressive":
                if is_fringe and cur >= 45:
                    continue
                if matched_id != master_id and master_cnt > 0 and (cur >= master_cnt + 10 or cur >= 68):
                    continue
                if matched_id == master_id and cur >= 70:
                    continue
            else:
                if is_fringe and cur >= 40:
                    continue
                if matched_id != master_id and master_cnt > 0 and (cur >= master_cnt + 10 or cur >= 68):
                    continue
                if matched_id == master_id and cur >= 70:
                    continue
        order_idx = active_core.index(matched_id) if matched_id in active_core else 99
        # 优先补喂多个协奏的主干音符 (freq>=2)，同档按库存最少、再按协奏复用频次高者优先
        tier = 1 if is_fringe else 0
        candidates.append((tier, cur, -freq, order_idx, matched_id, ch))

    if not candidates:
        return None
    candidates.sort(key=lambda x: (x[0], x[1], x[2], x[3]))
    _, cur_cnt, _, _, best_id, best_choice = candidates[0]
    cons_best = best_choice.consequence or ""
    m_add = re.search(r"(?:获得|獲得)\s*(\d+)", cons_best)
    if not m_add:
        m_add = re.search(r"(\d+)\s*(?:個獲得|個\s*獲得|개\s*획득|个|個|개)", cons_best)
    if not m_add:
        m_add = re.search(r"[×xX]\s*(\d+)\s*$", cons_best.strip())
    add_n = int(m_add.group(1)) if m_add else 0
    if add_n > 0:
        Universal650State.note_counts[best_id] = cur_cnt + add_n
    logger.info(f"[通用650] 动态核心音符选择 -> 「{cons_best}」(原{cur_cnt})")
    return best_choice


@custom_rule("u650_buy_random_notes_if_junk_low")
def u650_buy_random_notes_if_junk_low(
    context: Context,
    rule: dict,
    event_info: EventInfo,
    matched_choices: list[Choice],
) -> Choice | None:
    if not matched_choices:
        return None
    try:
        img = getattr(context.tasker.controller, "cached_image", None) if context is not None else None
        if img is not None and Universal650State.core_note_ids:
            from custom.climb_tower_neural.note_ocr import normalize_image, read_inventory
            norm_img = img if img.shape[:2] == (720, 1280) else normalize_image(img)
            inv = read_inventory(context, norm_img, "scene")
            core_set = set(Universal650State.core_note_ids)
            non_core = [int(v) for k, v in (inv.get("counts") or {}).items() if k not in core_set and v is not None]
            if inv.get("complete") or len(non_core) >= 4:
                Universal650State.junk_note_count = sum(non_core)
    except Exception:
        pass
    profile = _get_event_note_profile()
    junk_cap = int(profile.event108_junk_cap)
    if Universal650State.junk_note_count >= junk_cap:
        logger.info(
            f"[通用650] 当前杂音符已达 {Universal650State.junk_note_count} 枚(>={junk_cap}, 档位={profile.name})，跳过90币10随机音符"
        )
        return None
    if profile.tier >= 4 and context is not None:
        img_c = getattr(context.tasker.controller, "cached_image", None)
        coins = _read_wallet_coins(context, img_c) if img_c is not None else -1
        if 0 <= coins < 1500:
            logger.info(f"[通用650] 重核档金币偏紧({coins}<1500)，跳过90币10随机音符保留潜能预算")
            return None
    return matched_choices[0]


@custom_rule("u650_trade_notes_for_coins_if_needed")
def u650_trade_notes_for_coins_if_needed(
    context: Context,
    rule: dict,
    event_info: EventInfo,
    matched_choices: list[Choice],
) -> Choice | None:
    if not matched_choices:
        return None
    profile = _get_event_note_profile()
    keep_coins = int(profile.event103_keep_coins)
    if Universal650State.shop_visits >= 1:
        img = getattr(context.tasker.controller, "cached_image", None)
        if img is None:
            img = _capture(context)
        coins = _read_wallet_coins(context, img) if img is not None else -1
        if coins >= keep_coins:
            logger.info(
                f"[通用650] 金币充裕({coins}>={keep_coins}, 档位={profile.name})，跳过5随机音符换150币改保音符"
            )
            return None
    return matched_choices[0]


# ---------------- 3. 任务入口准备（预设码解码 + 自动切属性塔） ----------------

@AgentServer.custom_action("u650_prep")
class Universal650PreparationAction(CustomAction):
    """解码用户输入的潜能预设码，动态注入 priority_list、事件规则与主控对应属性塔."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        node_data = context.get_node_data(argv.node_name) or {}
        attach = node_data.get("attach", {})
        share_code = str(attach.get("preset_share_code", "") or "").strip()
        forbidden = parse_forbidden_list(str(attach.get("forbidden_potentials", "") or ""))
        if not share_code:
            logger.error("[自动毕业爬塔] 请先在任务选项「潜能预设码」中粘贴游戏内导出的预设码后再启动。")
            context.tasker.post_stop()
            return False

        # 自动识别当前资源区服（原生台/国际/日/韩资源包会在对话/商店节点注入 lang_type/lang）
        ev_node_data = context.get_node_data("星塔_节点_进行对话选择_agent") or {}
        shop_node_data = context.get_node_data("星塔_节点_商店_商店主流程_agent") or {}
        lang = _normalize_lang(
            ev_node_data.get("attach", {}).get("lang_type")
            or shop_node_data.get("attach", {}).get("lang")
            or attach.get("lang")
            or "cn"
        )

        try:
            decoded = decode_share_code(share_code, lang=lang)
            priority_list = build_priority_list_from_decoded(decoded, forbidden=forbidden)
        except Exception as exc:
            logger.error(f"[通用650] 预设码解析失败，任务中止: {exc}")
            context.tasker.post_stop()
            return False

        err = AscensionPreparation._validate_priority_list(priority_list)
        if err:
            logger.error(f"[通用650] 生成的潜能优先级列表校验失败: {err}")
            context.tasker.post_stop()
            return False

        enable_650_abort = bool(attach.get("enable_650_abort", True))
        enable_12f_abort = bool(attach.get("enable_12f_abort", True))
        god_roll_mode = bool(attach.get("god_roll_mode", True))
        f12_min_core_grabs = int(attach.get("f12_min_core_grabs", 20))
        f12_min_coins = int(attach.get("f12_min_coins", 1600))
        f12_min_core_notes = int(attach.get("f12_min_core_notes", 60))
        f12_max_junk_cards = int(attach.get("f12_max_junk_cards", 1))
        f12_skew_max_note_sum = int(attach.get("f12_skew_max_note_sum", 90))
        f12_skew_min_single_note = int(attach.get("f12_skew_min_single_note", 5))
        if god_roll_mode:
            f12_min_core_grabs = max(f12_min_core_grabs, 28)
            f12_min_coins = max(f12_min_coins, 2200)
            f12_min_core_notes = max(f12_min_core_notes, 85)
            f12_max_junk_cards = 0
            f12_skew_max_note_sum = max(f12_skew_max_note_sum, 100)
        f19_refresh_min_net_coins = int(attach.get("f19_refresh_min_net_coins", 1550))
        f19_max_refreshes = int(attach.get("f19_max_refreshes", 1))
        target_party = int(attach.get("target_party", 0))
        enable_telemetry_upload = bool(attach.get("enable_telemetry_upload", False))
        telemetry_endpoint = attach.get("telemetry_endpoint")
        log_path = str(attach.get("record_log_path", U650_DEFAULT_LOG_PATH) or U650_DEFAULT_LOG_PATH)

        Universal650State.reset_session(
            decoded_preset=decoded,
            forbidden_names=forbidden,
            enable_650_abort=enable_650_abort,
            enable_12f_abort=enable_12f_abort,
            god_roll_mode=god_roll_mode,
            target_party=target_party,
            enable_telemetry_upload=enable_telemetry_upload,
            telemetry_endpoint=telemetry_endpoint,
            log_file_path=log_path,
            f12_min_core_grabs=f12_min_core_grabs,
            f12_min_coins=f12_min_coins,
            f12_min_core_notes=f12_min_core_notes,
            f12_max_junk_cards=f12_max_junk_cards,
            f12_skew_max_note_sum=f12_skew_max_note_sum,
            f12_skew_min_single_note=f12_skew_min_single_note,
            f19_refresh_min_net_coins=f19_refresh_min_net_coins,
            f19_max_refreshes=f19_max_refreshes,
        )

        Universal650State.generated_priority_list = list(priority_list)

        # 加载事件规则（默认跟随当前区服自动选用对应官方语言规则包，缺失时安全回退 CN）
        cfg_dir = Path(__file__).resolve().parents[2] / "agent_config"
        event_rules_file = str(attach.get("event_rules", "ascension_event_universal650_cn.json"))
        if lang != "cn" and event_rules_file in (
            "ascension_event_universal650_cn.json",
            "ascension_event_universal650_cn",
        ):
            localized_file = f"ascension_event_universal650_{lang}.json"
            if (cfg_dir / localized_file).exists():
                event_rules_file = localized_file
        event_path = (cfg_dir / event_rules_file).with_suffix(".json")
        event_rules = AscensionPreparation._load_event_rules(event_path)
        if not event_rules:
            logger.error(f"[通用650] 事件规则加载失败: {event_path}")
            return False

        # 注意：必须先合并 FAST_POTENTIAL_PIPELINE_OVERRIDES 再往「星塔_节点_选择潜能_agent」写入 attach，
        # 绝不能用 overrides.update(FAST_POTENTIAL_PIPELINE_OVERRIDES) 浅覆盖把 priority_list 冲掉！
        overrides: dict[str, Any] = {k: dict(v) for k, v in FAST_POTENTIAL_PIPELINE_OVERRIDES.items()}
        overrides[U650_SHOP_ABORT_NODE] = {"enabled": False}
        pot_node_override = dict(overrides.get("星塔_节点_选择潜能_agent") or {})
        pot_node_override["attach"] = {
            "priority_list": priority_list,
            "max_refresh_count": Universal650State.max_refresh_general,
        }
        overrides["星塔_节点_选择潜能_agent"] = pot_node_override
        overrides["星塔_节点_进行对话选择_agent"] = {
            "attach": {
                "rules": event_rules,
                "lang_type": lang,
            }
        }
        if lang == "kr":
            # 保留韩服原生「星塔_韩服_开启自动前进_agent」跳回节点，防止任务级 pipeline_override 覆盖丢失
            flow_node = context.get_node_data("星塔_爬塔流程_agent") or {}
            flow_next = list(
                flow_node.get("next")
                or [
                    "[JumpBack]星塔_点击空白处关闭_agent",
                    "通用650_检测早退",
                    "星塔_节点_进入商店_agent",
                    "[JumpBack]星塔_节点_进入潜能选择_agent",
                    "[JumpBack]星塔_节点_进入对话_agent",
                ]
            )
            if "[JumpBack]星塔_韩服_开启自动前进_agent" not in flow_next:
                flow_next.append("[JumpBack]星塔_韩服_开启自动前进_agent")
            overrides["星塔_爬塔流程_agent"] = {"next": flow_next}

        # 按主控属性自动切换属性塔
        tower_info = ELEMENT_TO_TOWER.get(decoded["element"])
        if tower_info:
            tpl, active_mels = tower_info
            overrides["星塔_属性塔选择_agent"] = {
                "recognition": {"param": {"template": [tpl]}},
                "attach": {"active_melodies": active_mels},
            }

        context.override_pipeline(overrides)
        if attach.get("reset_state", True):
            State.reset()

        # 断点续行：检测「开始位置=进入星塔后」或存在同预设未完成对局快照
        skip_node = context.get_node_data("星塔_跳过进入星塔流程_agent") or {}
        is_mid_tower_start = bool(skip_node.get("enabled", False))
        enable_checkpoint = bool(attach.get("enable_checkpoint_resume", True))
        restored_cp = enable_checkpoint and Universal650State.try_restore_checkpoint()
        if restored_cp:
            g_str = (
                "已中" if Universal650State.gamble_650_won
                else ("未中" if Universal650State.gamble_650_resolved else ("待判" if Universal650State.gamble_650_triggered else "未遇"))
            )
            if is_mid_tower_start:
                logger.info(
                    f"[自动毕业爬塔] 断点续行已恢复本局状态 | 商店={Universal650State.shop_visits}次 | "
                    f"650={g_str} | 已持潜能={len(State.owned_potentials)}张 | "
                    f"+3={Universal650State.new_plus3_count}/10 | 强化+2={Universal650State.enhance_plus2_count}/5"
                )
            else:
                logger.info(
                    f"[自动毕业爬塔] 检测到未完成对局快照（商店={Universal650State.shop_visits}次, "
                    f"已持潜能={len(State.owned_potentials)}张），若继续塔内对局将自动续行，若全新开局将自动重置"
                )
        elif is_mid_tower_start:
            Universal650State.resumed_without_checkpoint = True
            Universal650State.potentials_reliable = False
            Universal650State.effective_note_tier = _initial_effective_note_tier(Universal650State.base_note_tier)
            Universal650State.effective_note_tier_reason = "cold_start"
            logger.info("[自动毕业爬塔] 从星塔内冷启动续行（无匹配断点快照）：已自动关闭误判早退，潜能状态标记为未完整校验，首次进店将同步音符与楼层阶段")

        team_desc = " / ".join(
            f"{t['name']}(Lv6核{len(t['lv6_cores'])}"
            + (f",必抓1级{len(t.get('lv1_must_have', []))}" if t.get("lv1_must_have") else "")
            + f",替补{len(t['optionals'])})"
            for t in decoded["trekkers"]
        )
        eff_prof = NOTE_WEIGHT_PROFILES.get(Universal650State.effective_note_tier, NOTE_WEIGHT_PROFILES[2])
        hc_tag = (
            f"完整偏主控{Universal650State.hypercarry_shape}" if Universal650State.hypercarry_full_mode
            else (f"轻度偏主控{Universal650State.hypercarry_shape}" if Universal650State.hypercarry_light_mode else "常规")
        )
        logger.info(
            f"[通用650] 初始化完成 | 区服={lang} | 事件包={event_rules_file} | 队伍={team_desc} | 主控属性={decoded['element']} | "
            f"构筑={hc_tag} | 音符档位={Universal650State.base_note_tier}->{Universal650State.effective_note_tier}({eff_prof.name}) | "
            f"模式={'冲大毕业' if god_roll_mode else '常规'} | 12层体检={'开启' if enable_12f_abort else '关闭'} | "
            f"禁抓={sorted(forbidden) or '无'} | 规则数={len(priority_list)}"
        )
        return True


def _detect_current_party_from_image(image) -> int | None:
    """从编队界面 1280×720 截图读取当前队伍编号 1~6：
    通过顶部 6 个圆点的亮度极差（当前队伍为高亮白点 ~240，其余为暗点 ~62）零 OCR 精准定位，不受自定义队伍改名影响。
    """
    if image is None or getattr(image, "ndim", 0) < 3:
        return None
    h, w = image.shape[:2]
    if (h, w) != (720, 1280):
        try:
            from custom.climb_tower_neural.note_ocr import normalize_image
            image = normalize_image(image)
            h, w = image.shape[:2]
        except Exception:
            pass
    if h < 75 or w < 670:
        return None

    lums: list[float] = []
    for cx, cy in PARTY_DOT_CENTERS:
        patch = image[cy - 2 : cy + 3, cx - 2 : cx + 3, :3]
        if patch.size == 0:
            lums.append(0.0)
            continue
        # OpenCV/MaaFramework 默认 BGR，亮度近似用均通道或 BGR 权重均可（白点三通道均 >230，暗点均 <90）
        lums.append(float(patch.mean()))

    ranked = sorted(enumerate(lums, start=1), key=lambda kv: kv[1], reverse=True)
    best_idx, best_lum = ranked[0]
    second_lum = ranked[1][1]
    if best_lum >= 165.0 and (best_lum - second_lum) >= 45.0:
        return best_idx
    return None


@AgentServer.custom_action("u650_select_party")
class Universal650SelectPartyAction(CustomAction):
    """编队界面自动切换队伍：
    - target_party == 0 : 保持当前队伍不动；
    - target_party in 1..6 : 零 OCR 圆点定位（OCR 兜底），自动点击左右箭头精准切到目标队伍 1~6；
    - target_party == -1 : 按预设码解码出的 3 名旅人自动匹配对应队伍。
    """

    NAME_ROIS: dict[str, list[int]] = {
        "main": [574, 500, 170, 55],
        "sub1": [235, 466, 170, 55],
        "sub2": [910, 466, 170, 55],
    }

    @staticmethod
    def _detect_party_with_fallback(context: Context, image) -> int | None:
        idx = _detect_current_party_from_image(image)
        if idx is not None:
            return idx
        try:
            hits = _ocr_region(context, image, roi=PARTY_TITLE_ROI, expected=_lang_ocr("party_title"), threshold=0.5)
            for hit in hits:
                m = re.search(r"([1-6])", hit.text or "")
                if m:
                    return int(m.group(1))
        except Exception:
            pass
        return None

    @staticmethod
    def _clean_name(txt: str) -> str:
        return re.sub(r"[\W_ー]+", "", txt or "")

    def _match_preset_party(self, context: Context) -> bool:
        order = Universal650State.trekker_order
        if len(order) < 3:
            return True
        want_main = self._clean_name(order[0])
        want_subs = {self._clean_name(order[1]), self._clean_name(order[2])}
        for step in range(6):
            if context.tasker.stopping:
                return False
            img = _capture(context)
            hits_ok = 0
            for pos, roi in self.NAME_ROIS.items():
                ocr_res = _ocr_region(context, img, roi=roi, threshold=0.55)
                rec = self._clean_name("".join(r.text for r in ocr_res))
                if not rec:
                    continue
                if pos == "main":
                    if rec == want_main or want_main in rec or rec in want_main:
                        hits_ok += 1
                else:
                    if any(rec == ws or ws in rec or rec in ws for ws in want_subs if ws):
                        hits_ok += 1
            if hits_ok >= 3:
                cur_idx = _detect_current_party_from_image(img)
                logger.info(f"[自动毕业爬塔] 已按预设码自动匹配到队伍{cur_idx or '?'} ({'+'.join(order)})")
                return True
            if step < 5:
                context.tasker.controller.post_click(*PARTY_RIGHT_ARROW).wait()
                time.sleep(0.65)
        logger.warning(f"[自动毕业爬塔] 遍历 6 个队伍未完全匹配预设({'+'.join(order)})，将沿用当前队伍继续")
        return True

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        target = int(Universal650State.target_party)
        if target == 0:
            return True
        if target == -1:
            return self._match_preset_party(context)
        if not (1 <= target <= 6):
            return True

        for _ in range(7):
            if context.tasker.stopping:
                return False
            img = _capture(context)
            cur = self._detect_party_with_fallback(context, img)
            if cur == target:
                logger.info(f"[自动毕业爬塔] 已确认位于目标队伍 {target}")
                return True
            if cur is None:
                logger.warning(f"[自动毕业爬塔] 未识别到当前队伍编号，向右尝试切换以寻找队伍 {target}")
                context.tasker.controller.post_click(*PARTY_RIGHT_ARROW).wait()
            elif cur < target:
                context.tasker.controller.post_click(*PARTY_RIGHT_ARROW).wait()
            else:
                context.tasker.controller.post_click(*PARTY_LEFT_ARROW).wait()
            time.sleep(0.55)

        logger.warning(f"[自动毕业爬塔] 切换队伍 {target} 达到重试上限，将沿用当前界面继续")
        return True


@AgentServer.custom_action("u650_read_setup_and_start")
class Universal650ReadSetupAndStartAction(CustomAction):
    """在「秘纹组合」（点「开始战斗」前）零点击读取 3 张主位秘纹与开局初始音符，再点击开始战斗进塔."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        # 抵达开打前「秘纹组合」屏即确认是全新 1 层开局：清理上次残余断点并从零计局
        if (
            Universal650State.resumed_from_checkpoint
            or Universal650State.resumed_without_checkpoint
            or Universal650State.shop_visits > 0
            or bool(State.owned_potentials)
        ):
            logger.info("[自动毕业爬塔] 检测到全新开局，已清空旧断点快照并重置单局状态")
            State.reset()
            Universal650State.reset_run()
            Universal650State.clear_checkpoint()

        need_discs = not Universal650State.concertos_discovered
        need_supply = not Universal650State.starting_note_counts
        if need_discs or need_supply:
            try:
                from custom.climb_tower_neural.note_ocr import normalize_image

                img = getattr(context.tasker.controller, "cached_image", None)
                if img is None:
                    img = _capture(context)
                if img is not None:
                    norm_img = img if img.shape[:2] == (720, 1280) else normalize_image(img)
                    if need_discs:
                        _discover_concertos_from_setup_image(context, norm_img)
                    elif need_supply:
                        from custom.climb_tower_neural.note_setup_reader import read_setup
                        setup_res = read_setup(context, norm_img)
                        supply = {k: int(v) for k, v in (setup_res.get("starting_supply") or {}).items() if v is not None}
                        if supply:
                            Universal650State.starting_note_counts = dict(supply)
                            Universal650State.note_counts.update(supply)
                            for mid in Universal650State.core_note_ids:
                                Universal650State.starting_note_counts.setdefault(mid, 0)
                                Universal650State.note_counts.setdefault(mid, 0)
            except Exception as exc:
                logger.warning(f"[通用650] 开打前秘纹/供给读取流程异常，直接点击开始战斗: {exc}")

        Universal650State.save_checkpoint()
        target_box = argv.box if argv.box else [1070, 640, 180, 50]
        _click_box_center(context, target_box)
        return True


# ---------------- 4. 弹窗检测与早退触发 ----------------

def _evaluate_650_from_coins_u650(coins_now: int, *, after_popup: bool = False) -> tuple[bool | None, str]:
    """结合赌局前后金币差与塔8阶段1金币区间，判定 650 赌局胜负."""
    if not Universal650State.gamble_650_triggered or Universal650State.gamble_650_resolved or coins_now < 0:
        return None, ""

    before = Universal650State.gamble_650_coins_before
    if before >= 0:
        # 防弹窗过渡期 OCR 截断误读（例如 530 -> 8）：650 赌输只扣 200 币，不可能瞬掉 >300 币
        if before >= 300 and coins_now < max(50, before - 300):
            return None, ""
        delta = coins_now - before
        if delta >= 400:
            Universal650State.gamble_650_won = True
            Universal650State.gamble_650_resolved = True
            Universal650State.save_checkpoint()
            return True, f"650赌局命中(金币 {before}->{coins_now}, +{delta})"
        if delta <= -100 or (after_popup and delta < 400):
            Universal650State.gamble_650_won = False
            Universal650State.gamble_650_resolved = True
            Universal650State.save_checkpoint()
            return False, f"650赌局未中(金币 {before}->{coins_now})"
        return None, ""

    if coins_now >= 950:
        Universal650State.gamble_650_won = True
        Universal650State.gamble_650_resolved = True
        Universal650State.save_checkpoint()
        return True, f"当前金币 {coins_now}>=950，判定命中650"
    if coins_now < 750:
        Universal650State.gamble_650_won = False
        Universal650State.gamble_650_resolved = True
        Universal650State.save_checkpoint()
        return False, f"650赌局未中(当前金币 {coins_now}<750)"
    return None, ""


@AgentServer.custom_action("u650_popup_click")
class Universal650PopupClickAction(CustomAction):
    """检测 650 赌局结果，未中时领完所有音符弹窗后再触发早退."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        if argv.box:
            _click_box_center(context, argv.box)
        if not Universal650State.gamble_650_triggered or Universal650State.gamble_650_resolved:
            return True

        time.sleep(0.45)
        img = _capture(context)
        coins_after = _read_wallet_coins(context, img)
        won, reason = _evaluate_650_from_coins_u650(coins_after, after_popup=True)
        if won is True:
            logger.info(f"[通用650] {reason}，继续爬塔！")
        elif won is False:
            logger.info(f"[通用650] {reason}，领完当前层音符后中止自动过层并退出分解")
            if Universal650State.enable_650_abort:
                Universal650State.need_early_abort = True
                Universal650State.abort_reason = reason
                for _ in range(5):
                    time.sleep(0.35)
                    img2 = _capture(context)
                    hit_blank = context.run_recognition("星塔_点击空白处关闭_agent", img2)
                    if hit_blank and hit_blank.hit and hit_blank.best_result:
                        _click_box_center(context, hit_blank.best_result.box)
                        continue
                    hit_tacit = context.run_recognition("星塔_默契提升_agent", img2)
                    if hit_tacit and hit_tacit.hit and hit_tacit.best_result:
                        _click_box_center(context, hit_tacit.best_result.box)
                        continue
                    break
        return True


@AgentServer.custom_recognition("u650_early_abort_check")
class Universal650EarlyAbortRecognition(CustomRecognition):
    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg) -> CustomRecognition.AnalyzeResult:
        if Universal650State.need_early_abort and not Universal650State.aborted_this_run:
            return CustomRecognition.AnalyzeResult(
                box=[0, 0, 1, 1],
                detail={"reason": Universal650State.abort_reason},
            )
        return CustomRecognition.AnalyzeResult(box=None, detail={})


# ---------------- 5. 12 层通用体检与动态商店决策 ----------------

def _scaled_f12_note_thresholds(num_core_notes: int) -> tuple[int, int]:
    """按核心音符种数缩放 12 层音符门槛（以 4 核为基准 1.00）：
    - n<=3: 0.96x (冲顶 82 / 常规 58，偏科上限 96 / 86)
    - n==4: 1.00x (冲顶 85 / 常规 60，偏科上限 100 / 90)
    - n>=5 (多核协奏互搏队，掉落分散且边缘音符前期控支出): 按每多 1 核下调 6% (下限 0.88x)
      - n=5 -> 0.94x (冲顶 80 / 常规 56，偏科上限 94 / 85)
      - n=6 -> 0.88x (冲顶 75 / 常规 53，偏科上限 88 / 79)
    """
    n = max(1, int(num_core_notes))
    if n < 4:
        scale = max(0.88, 1.0 - 0.04 * (4 - n))
    elif n > 4:
        scale = max(0.88, 1.0 - 0.06 * (n - 4))
    else:
        scale = 1.0
    min_notes = int(round(Universal650State.f12_min_core_notes * scale))
    skew_cap = int(round(Universal650State.f12_skew_max_note_sum * scale))
    return min_notes, skew_cap


def _evaluate_12f_checkpoint_universal(
    coins: int,
    bag_notes_verified: bool,
) -> tuple[bool, str, dict[str, Any]]:
    core_grabs = 0
    junk_cards: list[str] = []
    forbidden_hit: list[str] = []
    allowed_names = (
        Universal650State.all_core_target_names
        | Universal650State.all_lv1_must_names
        | Universal650State.optional_names
    )
    for p in State.owned_potentials:
        nm = (p.name or "").strip()
        if p.core:
            # 只统计当前已拿到的粉卡，每张 1 抓。
            core_grabs += 1
            continue
        if p.level <= 0:
            continue
        if any(bad in nm for bad in Universal650State.forbidden_names):
            forbidden_hit.append(nm)
        if any(AssistantPriorityHandler._match_potential_name(nm, c) for c in Universal650State.all_core_target_names):
            core_grabs += max(0, int(p.level))
        elif any(AssistantPriorityHandler._match_potential_name(nm, c) for c in Universal650State.all_lv1_must_names):
            # 必抓 1 级保机制卡只计 1 抓有效核心进度（多余级仅作改档血包，不虚高核心抓数）
            core_grabs += 1
        elif not any(AssistantPriorityHandler._match_potential_name(nm, c) for c in allowed_names):
            junk_cards.append(f"{nm} Lv.{p.level}")

    core_ids = Universal650State.core_note_ids or ([Universal650State.master_note] if Universal650State.master_note else [])
    n_core = len(core_ids)
    core_note_vals = [int(Universal650State.note_counts.get(k, 0)) for k in core_ids]
    core_note_sum = sum(core_note_vals)
    eff_min_notes, eff_skew_cap = _scaled_f12_note_thresholds(n_core) if core_ids else (0, 0)

    # 偏科检查对象：n<=4 时查全部核心音符（单色<=5触发）；n>=5 多核互搏队查主干音符且至少 2 种主干 <=5 才触发，避免单色未掉误杀
    if n_core >= 5 and Universal650State.core_note_freq:
        skew_ids = [m for m in core_ids if Universal650State.core_note_freq.get(m, 0) >= 2] or core_ids
    else:
        skew_ids = core_ids
    skew_pairs = [(m, int(Universal650State.note_counts.get(m, 0))) for m in skew_ids]
    low_skew_pairs = [
        (m, cnt) for m, cnt in skew_pairs
        if cnt <= Universal650State.f12_skew_min_single_note
    ]
    min_skew_needed = 2 if n_core >= 5 else 1

    total_lv6_cores = len(Universal650State.all_core_target_names)
    eff_min_grabs = Universal650State.f12_min_core_grabs
    if 0 < total_lv6_cores < 12:
        # 对 9~11 核瘦身队按每少 1 核适度下调 2 抓，避免按 12~13 核标定的 28 抓门槛误杀瘦身队
        eff_min_grabs = max(14, eff_min_grabs - (12 - total_lv6_cores) * 2)

    reasons: list[str] = []
    if forbidden_hit:
        reasons.append(f"误抓禁抓陷阱卡({', '.join(forbidden_hit)})")
    if len(junk_cards) > Universal650State.f12_max_junk_cards:
        reasons.append(f"废卡污染({len(junk_cards)}张: {', '.join(junk_cards)})")
    if Universal650State.potentials_reliable and State.owned_potentials and core_grabs < eff_min_grabs:
        reasons.append(f"有效核心进度过低({core_grabs}<{eff_min_grabs}抓)")
    if 0 <= coins < Universal650State.f12_min_coins:
        reasons.append(f"金币过少({coins}<{Universal650State.f12_min_coins})")
    if bag_notes_verified and core_ids:
        if core_note_sum < eff_min_notes:
            reasons.append(f"核心音符崩盘({core_note_sum}<{eff_min_notes}枚, {n_core}核标定)")
        elif len(low_skew_pairs) >= min_skew_needed and core_note_sum < eff_skew_cap:
            low_desc = "/".join(f"{MELODY_ID_TO_CN.get(m, m)}{cnt}枚" for m, cnt in low_skew_pairs)
            reasons.append(
                f"核心音符严重偏科({low_desc}且{n_core}核总计{core_note_sum}<{eff_skew_cap}枚)"
            )

    hp = _hypercarry_progress()
    metrics = {
        "core_grabs": core_grabs,
        "coins": coins,
        "core_note_sum": core_note_sum,
        "core_note_count": n_core,
        "eff_min_notes": eff_min_notes,
        "eff_skew_cap": eff_skew_cap,
        "eff_min_grabs": eff_min_grabs,
        "junk_cards": junk_cards,
        "hypercarry_mode": (
            "full" if Universal650State.hypercarry_full_mode
            else ("light" if Universal650State.hypercarry_light_mode else "normal")
        ),
        "main_opened": hp.opened,
        "main_maxed": hp.maxed,
        "main_regular": hp.regular,
        "main_upgradable": hp.upgradable,
        "main_gap": hp.main_gap,
        "main_padding": hp.padding,
    }
    return bool(reasons), "；".join(reasons), metrics


def _current_core_note_counts_u650(data) -> dict[str, int]:
    counts: dict[str, int] = {}
    melodies = getattr(data, "melodies", None)
    core_ids = Universal650State.core_note_ids or ([Universal650State.master_note] if Universal650State.master_note else [])
    for mid in core_ids:
        m = melodies.get(mid) if melodies is not None else None
        if m is not None and m.count >= 0:
            counts[mid] = int(m.count)
        else:
            counts[mid] = int(Universal650State.note_counts.get(mid, 0))
    return counts


class CoreProgress(NamedTuple):
    missing: int
    unopened: tuple[str, ...]
    movable: int
    after_edit: int
    changes: dict[str, int]


def _core_progress(*, suggest: bool = False) -> CoreProgress:
    """只计算不牺牲其他必需潜能的改档点。结算时额外生成一组转移明细。"""
    st = Universal650State
    if not State.owned_potentials or not (st.trekker_core_targets or st.trekker_lv1_must_targets):
        return CoreProgress(-1, (), 0, -1, {})
    missing = 0
    gaps = {}
    unopened = []
    for targets, goal in ((st.trekker_core_targets, 6), (st.trekker_lv1_must_targets, 1)):
        for tk, names in targets.items():
            for name in names:
                lv = State.owned_potentials.find_level(name, mode="EXACT", trekker_name=tk)
                if lv <= 0:
                    lv = State.owned_potentials.find_level(name, mode="CONTAINS")
                gap = max(0, goal - max(0, lv))
                missing += gap
                if lv <= 0:
                    unopened.append(name)
                elif gap:
                    gaps[name] = gap
    # 只信已确认的替补和机制卡溢出，OCR 未匹配卡不作为可用供体。
    donors = st.optional_names | st.all_lv1_must_names
    surplus = {
        p.name: min(p.level, 6) - 1 for p in State.owned_potentials
        if not p.core and p.level > 1 and p.name in donors and p.name not in st.all_core_target_names
    }
    movable = min(POTENTIAL_EDIT_LIMIT, sum(surplus.values()))
    used = min(movable, sum(gaps.values()))
    changes = {}
    if suggest and used:
        # 优先转出机制卡多余等级和低优先级替补，补心标，再按预设顺序补其他目标。
        left = used
        for name in sorted(surplus, key=lambda k: st.optional_level_map.get(k, 0)):
            changes[name] = -min(left, surplus[name])
            left += changes[name]
            if not left:
                break
        left = used
        for name in sorted(gaps, key=lambda k: k in st.t1_core_names):
            changes[name] = min(left, gaps[name])
            left -= changes[name]
            if not left:
                break
    return CoreProgress(missing, tuple(unopened), movable, missing - used, changes)


def _missing_core_levels_u650() -> int:
    return _core_progress().missing


class NoteWeightProfile(NamedTuple):
    tier: int                  # 0=已毕业, 1=精简(<=10核), 2=均衡(11~12核), 3=高负载(13核), 4=重核(>=14核)
    name: str
    cushion: int               # 常规店潜能安全垫（币）
    final_raw_cap: int         # 尾页直接升档预算（币/级）
    final_edit_cap: int        # 尾页改档净增预算（币/级）
    urgent_drink_gap: int      # 全开卡后尾页剩余特饮优先缺口（改档后）
    backbone_80_lead: int      # 八折主干相对 eff_master 的允许超前量
    backbone_full_max: int     # 原价主干上限（0=跳过，-1=沿用 eff_master 均衡基线）
    fringe_80_max: int         # 八折边缘上限（0=跳过）
    fringe_50_max: int         # 五折边缘上限
    fringe_50_cushion: bool    # 45币五折边缘是否受安全垫约束
    backbone_80_cushion: bool  # 72币八折主干是否受安全垫约束
    event108_paid_mode: str    # aggressive / normal / backbone_only / strict
    event108_junk_cap: int     # Event108 90币随机音符杂音符上限
    event103_keep_coins: int   # Event103 过5层店保留音符金币线


NOTE_WEIGHT_PROFILES: dict[int, NoteWeightProfile] = {
    0: NoteWeightProfile(
        tier=0, name="已毕业", cushion=0, final_raw_cap=400, final_edit_cap=320, urgent_drink_gap=99,
        backbone_80_lead=6, backbone_full_max=55, fringe_80_max=45, fringe_50_max=55,
        fringe_50_cushion=False, backbone_80_cushion=False,
        event108_paid_mode="aggressive", event108_junk_cap=25, event103_keep_coins=1200,
    ),
    1: NoteWeightProfile(
        tier=1, name="精简", cushion=120, final_raw_cap=360, final_edit_cap=280, urgent_drink_gap=6,
        backbone_80_lead=4, backbone_full_max=45, fringe_80_max=35, fringe_50_max=55,
        fringe_50_cushion=False, backbone_80_cushion=False,
        event108_paid_mode="aggressive", event108_junk_cap=20, event103_keep_coins=1500,
    ),
    2: NoteWeightProfile(
        tier=2, name="均衡", cushion=200, final_raw_cap=320, final_edit_cap=240, urgent_drink_gap=4,
        backbone_80_lead=2, backbone_full_max=-1, fringe_80_max=0, fringe_50_max=55,
        fringe_50_cushion=False, backbone_80_cushion=False,
        event108_paid_mode="normal", event108_junk_cap=20, event103_keep_coins=1800,
    ),
    3: NoteWeightProfile(
        tier=3, name="高负载", cushion=280, final_raw_cap=280, final_edit_cap=200, urgent_drink_gap=3,
        backbone_80_lead=0, backbone_full_max=28, fringe_80_max=0, fringe_50_max=35,
        fringe_50_cushion=True, backbone_80_cushion=False,
        event108_paid_mode="backbone_only", event108_junk_cap=15, event103_keep_coins=2100,
    ),
    4: NoteWeightProfile(
        tier=4, name="重核", cushion=360, final_raw_cap=240, final_edit_cap=160, urgent_drink_gap=2,
        backbone_80_lead=-4, backbone_full_max=0, fringe_80_max=0, fringe_50_max=25,
        fringe_50_cushion=True, backbone_80_cushion=True,
        event108_paid_mode="strict", event108_junk_cap=10, event103_keep_coins=2400,
    ),
}

# 同构筑同阶段离店后改档缺口中位数基准（按 (构筑键=(属性, 三人Lv.6核数分布), 商店阶段) 精确索引；
# 目前仅水队 5/5/3 经 18 局通关样本标定 12/19 层，20 层与其他构筑无可靠基准时自动回退基础档）
NOTE_TIER_POST_SHOP_BASELINE_D: dict[tuple[tuple[str, tuple[int, ...]], int], float] = {
    (("水", (5, 5, 3)), 2): 41.5,
    (("水", (5, 5, 3)), 3): 24.0,
}


def _parse_valid_note_tier(raw: Any) -> int | None:
    """严格校验持久化档位：仅接受有效档位表内的非布尔整数 (0..4)，拒绝 bool / float / str / dict / 越界值."""
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return raw if raw in NOTE_WEIGHT_PROFILES else None


def _current_build_key() -> tuple[str, tuple[int, ...]]:
    """构造当前预设的构筑签名 (主控属性, (主控Lv6核数, 援护1Lv6核数, 援护2Lv6核数))."""
    st = Universal650State
    shape = tuple(len(st.trekker_core_targets.get(tn, [])) for tn in st.trekker_order)
    return (st.element, shape)


def _count_total_lv6_cores() -> int:
    """按旅人逐张汇总禁抓过滤后的 Lv.6 目标数 N（避免跨旅人同名通用潜能在 set 中被去重少算）."""
    return sum(len(v) for v in Universal650State.trekker_core_targets.values())


def _compute_base_note_tier() -> int:
    """按禁抓过滤后的全队 Lv.6 核心数 N 决定基础档 (1=<=10, 2=11~12, 3=13, 4=>=14)."""
    n_lv6 = _count_total_lv6_cores()
    if n_lv6 <= 0:
        return 2
    if n_lv6 <= 10:
        tier = 1
    elif n_lv6 <= 12:
        tier = 2
    elif n_lv6 == 13:
        tier = 3
    else:
        tier = 4
    return tier


class HypercarryProgress(NamedTuple):
    opened: int
    maxed: int
    missing_names: tuple[str, ...]
    missing_lv1_must: tuple[str, ...]
    regular: int
    upgradable: int
    padding: int
    main_gap: int
    main_full: bool
    reliable: bool


def _compute_hypercarry_mode() -> tuple[bool, bool, bool, tuple[int, int, int]]:
    """按禁抓过滤后的常规 Lv.6 目标数 (M, A, B) 派生偏主控模式（粉卡、Lv.1♥、替补不计）."""
    st = Universal650State
    if len(st.trekker_order) < 3 or not st.main_trekker or st.trekker_order[0] != st.main_trekker:
        return False, False, False, (0, 0, 0)
    m = len(st.trekker_core_targets.get(st.trekker_order[0], []))
    a = len(st.trekker_core_targets.get(st.trekker_order[1], []))
    b = len(st.trekker_core_targets.get(st.trekker_order[2], []))
    shape = (m, a, b)
    if m >= 7:
        return True, True, False, shape
    if m == 6 and m >= 2 * (a + b):
        return True, False, True, shape
    return False, False, False, shape


def _hypercarry_progress() -> HypercarryProgress:
    """无副作用的单一主控进度计算入口：按角色与规范卡名去重，绝不借用其他角色同名牌推断主控开齐或腾位."""
    st = Universal650State
    main_tk = st.main_trekker
    main_targets = list(st.trekker_core_targets.get(main_tk, []))
    main_lv1_must = list(st.trekker_lv1_must_targets.get(main_tk, []))

    trekkers = (st.decoded_preset or {}).get("trekkers") or []
    main_info = next((t for t in trekkers if t.get("name") == main_tk), None)
    main_normals_pool: list[str] = list((main_info or {}).get("all_normals") or [])
    main_pinks_pool: list[str] = list((main_info or {}).get("pink_cores") or [])
    other_normals_pool: list[str] = []
    for t in trekkers:
        if t.get("name") != main_tk:
            other_normals_pool.extend(t.get("all_normals") or [])

    reliable = bool(st.potentials_reliable) and not bool(st.resumed_without_checkpoint) and bool(main_tk) and bool(main_info)

    def _canonical_in_pool(raw_name: str, pool: list[str]) -> str | None:
        if not raw_name or not pool:
            return None
        for cname in pool:
            if raw_name == cname:
                return cname
        hits = [cname for cname in pool if AssistantPriorityHandler._match_potential_name(raw_name, cname)]
        if len(hits) == 1:
            return hits[0]
        return None

    main_regular_levels: dict[str, int] = {}
    for p in State.owned_potentials:
        lv = int(getattr(p, "level", 0) or 0)
        if getattr(p, "core", False) or lv <= 0:
            continue
        raw_nm = str(getattr(p, "name", "") or "").strip()
        if not raw_nm:
            reliable = False
            continue
        tk_obj = getattr(p, "trekker", None)
        tk_name = str(getattr(tk_obj, "name", "") or "").strip() if tk_obj is not None else ""
        tk_is_main = bool(getattr(tk_obj, "is_main", False)) if tk_obj is not None else False

        belongs_to_main = False
        if tk_name:
            if tk_name == main_tk:
                belongs_to_main = True
            else:
                continue
        else:
            in_main = _canonical_in_pool(raw_nm, main_normals_pool)
            in_other = _canonical_in_pool(raw_nm, other_normals_pool)
            if in_main is not None and in_other is None:
                belongs_to_main = True
            elif in_other is not None and in_main is None:
                continue
            elif tk_is_main:
                belongs_to_main = True
            else:
                # 归属不明（跨角色同名缺角色归属或未知卡缺角色归属）：标记不可信，绝不误判开齐或腾位
                reliable = False
                continue

        if not belongs_to_main:
            continue
        # 防粉卡误标 rarity="" 混入常规位
        if _canonical_in_pool(raw_nm, main_pinks_pool) is not None and _canonical_in_pool(raw_nm, main_normals_pool) is None:
            continue

        canon = _canonical_in_pool(raw_nm, main_normals_pool) or re.sub(r"\W", "", raw_nm) or raw_nm
        main_regular_levels[canon] = max(main_regular_levels.get(canon, 0), min(6, lv))

    opened = 0
    maxed = 0
    missing_names: list[str] = []
    lv6_gap = 0
    for cname in main_targets:
        lv = main_regular_levels.get(cname, 0)
        if lv <= 0:
            # 容错：规范名键未直接命中时仅在主控已去重常规池内二次匹配
            for k, v in main_regular_levels.items():
                if AssistantPriorityHandler._match_potential_name(k, cname) or AssistantPriorityHandler._match_potential_name(cname, k):
                    lv = max(lv, v)
        if lv >= 1:
            opened += 1
        else:
            missing_names.append(cname)
        if lv >= 6:
            maxed += 1
        lv6_gap += max(0, 6 - lv)

    missing_lv1_must: list[str] = []
    for mname in main_lv1_must:
        lv = main_regular_levels.get(mname, 0)
        if lv <= 0:
            for k, v in main_regular_levels.items():
                if AssistantPriorityHandler._match_potential_name(k, mname) or AssistantPriorityHandler._match_potential_name(mname, k):
                    lv = max(lv, v)
        if lv <= 0:
            missing_lv1_must.append(mname)

    regular = len(main_regular_levels)
    upgradable = sum(1 for lv in main_regular_levels.values() if 1 <= lv < 6)
    padding = max(0, 3 - upgradable) if regular >= 6 else 0
    main_gap = lv6_gap + len(missing_lv1_must)
    has_any_target = bool(main_targets or main_lv1_must)
    main_full = has_any_target and main_gap == 0 and not missing_lv1_must
    return HypercarryProgress(
        opened=opened,
        maxed=maxed,
        missing_names=tuple(missing_names),
        missing_lv1_must=tuple(missing_lv1_must),
        regular=regular,
        upgradable=upgradable,
        padding=padding,
        main_gap=main_gap,
        main_full=main_full,
        reliable=reliable,
    )


def _is_hypercarry_main_unopened() -> bool:
    """极端偏主控构筑（完整模式 M >= 7，如光队尘沙 7/2/1）在主控常规 Lv.6 目标尚未全部开卡前保护开卡机会，
    避免按全队总数 <=10 核误走精简档的积极音符策略；轻度模式 (6/2/1) 不扩大原音符保护范围。"""
    st = Universal650State
    if not st.hypercarry_full_mode:
        return False
    hp = _hypercarry_progress()
    if not hp.reliable:
        return True
    return bool(hp.missing_names)


def _initial_effective_note_tier(base_tier: int) -> int:
    if base_tier < 2 and _is_hypercarry_main_unopened():
        return 2
    return base_tier


def _count_unopened_t0_cores(progress: CoreProgress | None = None) -> int:
    st = Universal650State
    if not st.has_lv6_tier_split:
        return 0
    prog = progress if progress is not None else _core_progress()
    if prog.missing < 0 or not prog.unopened:
        return 0
    unopened_set = set(prog.unopened)
    return sum(
        1
        for t0s in st.t0_core_targets.values()
        for cname in t0s
        if cname in unopened_set
    )


def _get_stage_baseline_d(
    n_lv6: int,
    shop_visits: int,
    data=None,
    *,
    in_shop: bool = False,
    enhanced_this_shop: bool = False,
) -> float | None:
    """按 (构筑键, 商店阶段) 精确读取同阶段改档缺口基准 D；绝不跨楼层（如 20 层借用 19 层）或跨构筑套用。
    若在店内尚未强化，加上本店剩余常规强化期望有效增量以对齐时点。"""
    build_key = _current_build_key()
    overrides = Universal650State.stage_baseline_d_overrides
    if (build_key, shop_visits) in overrides:
        base_d = float(overrides[(build_key, shop_visits)])
    elif (n_lv6, shop_visits) in overrides:
        base_d = float(overrides[(n_lv6, shop_visits)])
    elif (build_key, shop_visits) in NOTE_TIER_POST_SHOP_BASELINE_D:
        base_d = float(NOTE_TIER_POST_SHOP_BASELINE_D[(build_key, shop_visits)])
    else:
        return None
    if in_shop and data is not None and int(getattr(data, "enhance_error", 0) or 0) == 0:
        enh_cnt = min(4, max(0, int(getattr(data, "total_enhancement_count", 0) or 0)))
        if enh_cnt > 0:
            per_enh = 1.35 if Universal650State.enhance_plus2_count < 5 else 1.0
            base_d += enh_cnt * per_enh
    return base_d


def _resolve_effective_note_tier(
    data=None,
    *,
    in_shop: bool = False,
    enhanced_this_shop: bool = False,
) -> tuple[int, str, dict[str, Any]]:
    """方案 B（4 基础档 + 独立 0 档毕业）：
    - 仅确认潜能状态完整可信 (potentials_reliable)、全必需卡已开且 D==0 时进入 0 档；
    - 极端偏主控 (>=7 核) 在主控未开齐前不降到 1 档；
    - 5 层保持基础档；12/19 层（及未来标定的同阶段）仅存在同构筑同阶段基准时，按 L = baseline_D - D 相对基础档平移至多 ±1 档（限制在 1~4，绝不累积、绝不进 0 档）；
    - 20 层不跨阶段借用 19 层基准；无匹配基准时安全回退基础档；
    - 19 层起仍缺 T0 心标主核时，禁止下调放松档位。
    """
    st = Universal650State
    base_tier = _compute_base_note_tier()
    st.base_note_tier = base_tier
    n_lv6 = _count_total_lv6_cores()
    progress = _core_progress()
    unopened_t0 = _count_unopened_t0_cores(progress)
    info: dict[str, Any] = {
        "n_lv6": n_lv6,
        "build_key": _current_build_key(),
        "base_tier": base_tier,
        "missing": progress.missing,
        "after_edit": progress.after_edit,
        "unopened": len(progress.unopened),
        "unopened_t0": unopened_t0,
        "baseline_d": None,
        "lead": None,
    }

    # 冷启动/潜能清单不完整：退回基础档（兼顾偏主控保护），绝不判落后或毕业
    if progress.missing < 0 or st.resumed_without_checkpoint or not st.potentials_reliable:
        eff = _initial_effective_note_tier(base_tier)
        reason = "hypercarry_guard" if eff != base_tier else "base_unreliable"
        return eff, reason, info

    # 毕业判定：全必需卡已开且改档后缺口为 0（区分为原生毕业 / 改档可毕业）
    if not progress.unopened and progress.after_edit == 0:
        reason = "native_graduated" if progress.missing == 0 else "edit_graduated"
        return 0, reason, info

    # 极端偏主控构筑主控尚未开齐：保底均衡档 (>=2)
    hypercarry_guard = _is_hypercarry_main_unopened()
    if st.shop_visits <= 1:
        eff = max(2, base_tier) if hypercarry_guard else base_tier
        return eff, ("hypercarry_guard" if eff != base_tier else "f5_base"), info

    # 严格按当前实际商店阶段匹配同构筑基准（20 层 shop_visits==4 不借用 19 层基准）
    baseline_d = _get_stage_baseline_d(
        n_lv6,
        st.shop_visits,
        data=data if st.shop_visits in (2, 3) else None,
        in_shop=in_shop and st.shop_visits in (2, 3),
        enhanced_this_shop=enhanced_this_shop,
    )
    info["baseline_d"] = baseline_d
    if baseline_d is None:
        eff = max(2, base_tier) if hypercarry_guard else base_tier
        return eff, ("hypercarry_guard" if eff != base_tier else "no_baseline"), info

    lead = baseline_d - float(progress.after_edit)
    info["lead"] = round(lead, 2)
    if lead >= 3.0:
        eff = max(1, base_tier - 1)
        reason = "ahead"
    elif lead <= -3.0:
        eff = min(4, base_tier + 1)
        reason = "behind"
    else:
        eff = base_tier
        reason = "on_pace"

    if st.shop_visits >= 3 and unopened_t0 > 0 and eff < base_tier:
        eff = base_tier
        reason = "t0_unopened_guard"
    if hypercarry_guard and eff < 2:
        eff = 2
        reason = "hypercarry_guard"
    return eff, reason, info


def _get_event_note_profile() -> NoteWeightProfile:
    """事件节点 (Event 103 / 108) 严格沿用最近一次可信离店档位（未离店或旧快照无值时用初始基础档），绝不拿过期楼层基准现场重判或改写档位."""
    st = Universal650State
    tier = st.event_note_tier if st.event_note_tier is not None else _initial_effective_note_tier(st.base_note_tier)
    return NOTE_WEIGHT_PROFILES.get(tier, NOTE_WEIGHT_PROFILES[2])


def _get_active_note_profile(data=None) -> NoteWeightProfile:
    """获取商店内生效的离散音符权重档位：
    - 同页商店锁档时直接沿用已判档，避免连续买音符反复切档；
    - 独立调用且传入 shop data 时实时判档；
    - 商店外调用 (data is None) 仅读取已保存档位，不重跑楼层基准。
    """
    st = Universal650State
    if st.shop_tier_locked_on_page or data is None:
        tier = st.effective_note_tier
    else:
        tier, reason, _ = _resolve_effective_note_tier(data=data, in_shop=True)
        st.effective_note_tier = tier
        st.effective_note_tier_reason = reason
    return NOTE_WEIGHT_PROFILES.get(tier, NOTE_WEIGHT_PROFILES[2])


def _is_edit_graduated(progress: CoreProgress | None = None) -> bool:
    """改档可毕业：目标全开、改档后缺口为 0，但原生仍缺级（允许高收益音符先于原价特饮，仍保留特饮省道具机会）."""
    if Universal650State.resumed_without_checkpoint or not Universal650State.potentials_reliable:
        return False
    prog = progress if progress is not None else _core_progress()
    return prog.missing > 0 and not prog.unopened and prog.after_edit == 0


def _high_price_drink_u650(items: list, data) -> Any:
    """改档可毕业时让原价特饮暂时让位于高收益音符；其余情况沿用原生高价特饮策略."""
    if _is_edit_graduated():
        return None
    return shop_pipeline.all_drink(items, data)


def _post_note_high_price_drink_u650(items: list, data) -> Any:
    """仅改档可毕业状态下，在音符策略选购完毕后用余钱补买原价特饮以节省改档道具/释放改档点."""
    if not _is_edit_graduated():
        return None
    return shop_pipeline.all_drink(items, data)


def _u650_sort_drink(items: list) -> list:
    """12/19 层完整偏主控且主控未开齐并已有补位时，在同一可买折扣类别内优先定向，再按价格升序."""
    st = Universal650State
    if st.hypercarry_full_mode and st.shop_visits in (2, 3):
        hp = _hypercarry_progress()
        if hp.reliable and bool(hp.missing_names) and hp.padding > 0:
            items.sort(key=lambda g: (not g.trekker_specified, g.price, g.grid_num))
            return items
    return shop_pipeline.sort_drink(items)


def _hc_f20_spec_drink_u650(items: list, data) -> Any:
    """20 层完整偏主控且主控仍缺常规开卡时，可负担且保留 E 的定向特饮（含原价与尾页）优先于普通特饮和音符."""
    st = Universal650State
    if not (st.hypercarry_full_mode and st.hc_enable_f20_spec_drink):
        return None
    if getattr(data, "shop_type", "") != "final":
        return None
    hp = _hypercarry_progress()
    if not (hp.reliable and bool(hp.missing_names)):
        return None
    reserved_coin = int(getattr(data, "total_enhancement_cost", 0) or 0)
    cands = [
        it for it in items
        if it.internal_name == "potential_drink"
        and it.trekker_specified
        and not it.bought
        and it.price > 0
        and (int(data.current_coin) - reserved_coin) >= int(it.price)
    ]
    if not cands:
        return None
    cands.sort(key=lambda it: (it.price, it.grid_num))
    return cands[0]


U650_HC_F20_SPEC_DRINK_STRATEGY = shop_pipeline.BuyPipeline(
    name="偏主控20层定向特饮优先策略",
    sorter=lambda items: list(items),
    filterer=_hc_f20_spec_drink_u650,
    buyer=shop_pipeline.buy_general,
)

U650_DRINK_BUY_STRATEGY = shop_pipeline.BuyPipeline(
    name="潜能特饮策略",
    sorter=_u650_sort_drink,
    filterer=shop_pipeline.drink,
    buyer=shop_pipeline.buy_general,
)

U650_HIGH_PRICE_DRINKS_STRATEGY = shop_pipeline.BuyPipeline(
    name="高价特饮策略",
    sorter=_u650_sort_drink,
    filterer=_high_price_drink_u650,
    buyer=shop_pipeline.buy_general,
)

U650_POST_NOTE_HIGH_PRICE_DRINKS_STRATEGY = shop_pipeline.BuyPipeline(
    name="改档毕业后补特饮策略",
    sorter=shop_pipeline.sort_drink,
    filterer=_post_note_high_price_drink_u650,
    buyer=shop_pipeline.buy_general,
)


def _urgent_remaining_drink_u650(items: list, data) -> Any:
    """最后一页：未开卡优先；已开卡按当前有效档位缺口阈值 (6/4/3/2, 0档不插队) 决定是否抢买."""
    if data.shop_type != "final" or data.should_refresh:
        return None
    progress = _core_progress()
    if progress.unopened:
        return shop_pipeline.remaining_drink(items, data)
    profile = _get_active_note_profile(data)
    if progress.after_edit < profile.urgent_drink_gap:
        return None
    return shop_pipeline.remaining_drink(items, data)


URGENT_REMAINING_DRINKS_STRATEGY = shop_pipeline.BuyPipeline(
    name="核心缺口紧急特饮策略",
    sorter=shop_pipeline.sort_drink,
    filterer=_urgent_remaining_drink_u650,
    buyer=shop_pipeline.buy_general,
)


def _select_final_notes(
    items: list,
    counts: dict[str, int],
    budget: int,
    *,
    raw_cap: int | None = None,
    edit_cap: int | None = None,
) -> Any:
    """按改档后协奏净增、花费、未改档收益选择组合，预算上限按当前有效档位动态取值。每次购买后用真实余额重算。"""
    profile = _get_active_note_profile()
    eff_raw_cap = int(raw_cap if raw_cap is not None else profile.final_raw_cap)
    eff_edit_cap = int(edit_cap if edit_cap is not None else profile.final_edit_cap)
    base = _compute_harmony_sum(counts)
    before = _plan_note_edit(counts)
    best_key = None
    choice = None
    for size in range(1, len(items) + 1):
        for group in itertools.combinations(items, size):
            cost = sum(it.price for it in group)
            if cost > budget:
                continue
            sim = counts.copy()
            for it in group:
                mid = it.internal_name
                sim[mid] = min(NOTE_COUNT_LIMIT, sim.get(mid, 0) + int(it.quantity))
            raw_gain = _compute_harmony_sum(sim) - base
            after = _plan_note_edit(sim)
            gain = after.levels - before.levels
            if raw_gain <= 0 and gain <= 0:
                continue
            if cost > max(raw_gain * eff_raw_cap, gain * eff_edit_cap):
                continue
            key = (gain, -cost, raw_gain, -after.moved)
            if best_key is None or key > best_key:
                best_key = key
                # 先买大包，避免单独重算时剩下的昂贵一包被单级预算拦下。
                choice = min(group, key=lambda it: (-it.price, it.grid_num))
    if choice is not None:
        logger.info(
            f"[通用650] 最终页选中 {choice.display_name}×{choice.quantity}（档位={profile.name}, "
            f"上限={eff_raw_cap}/{eff_edit_cap}），组合花费{-best_key[1]}币，协奏直接+{best_key[2]}，共享15枚改档后净增+{best_key[0]}"
        )
    return choice


def _f19_next_post_regular_enhance_cost(data) -> int:
    """推算 19 层常规强化 (<=max_enhancement_cost) 执行完后的下一档强化费用（用于判断是否将触发 260 币额外强化）."""
    if int(getattr(data, "enhance_error", 0) or 0) > 0:
        return -1
    cur_cost = int(getattr(data, "current_enhancement_cost", -1) or -1)
    if cur_cost < 0:
        return -1
    reg_cnt = max(0, int(getattr(data, "total_enhancement_count", 0) or 0))
    if reg_cnt == 0:
        return cur_cost
    calc = getattr(data, "_enhancement_calculator", None)
    params = getattr(data, "params", None)
    init_cost = int(getattr(params, "initial_enhancement_cost", 60) or 60) if params is not None else 60
    if calc is not None and hasattr(calc, "_enhancement_cost_stream"):
        stream = calc._enhancement_cost_stream(cur_cost, init_cost)
        for _ in range(reg_cnt):
            next(stream, -1)
        return int(next(stream, -1))
    return -1


def _f19_hypercarry_refresh_blocked(data) -> bool:
    """19 层完整偏主控且主控未开齐时：默认只剩 1 次刷新留给 20 层（可配置全部留给 20 层对照）；开齐或进度不可信不拦."""
    st = Universal650State
    if not (st.hypercarry_full_mode and st.hc_enable_f19_save_refresh):
        return False
    if getattr(data, "shop_type", "") != "regular" or st.shop_visits != 3:
        return False
    hp = _hypercarry_progress()
    if not (hp.reliable and bool(hp.missing_names)):
        return False
    if st.hc_f19_save_all_refreshes:
        return True
    refresh_rem = int(getattr(data, "refresh_remaining", 0) or 0)
    return refresh_rem <= 1


def _would_break_critical_refresh(item, data, budget: int, progress: CoreProgress, profile: NoteWeightProfile) -> bool:
    """保护关键经济门槛（安全垫豁免不等于门槛豁免；三条门槛各自独立判断，绝不相加预留）：
    1) 19 层允许刷新且仍有富余刷新次数且未毕业时，禁止单笔音符把净余额买破 1550 刷新线（若本次不准刷，不为它挡音符）；
    2) 19 层常规强化后将触达 260 币额外强化且仍有可强化潜能时，禁止普通小包把净余额买破 1600 额外强化线（独立于刷新线）；
    3) 20 层仍可刷新且仍有必需卡未开时，禁止单笔音符把余额买破本体 refresh_threshold + total_enhancement_cost。
    """
    st = Universal650State
    refresh_rem = int(getattr(data, "refresh_remaining", 0) or 0)
    if (
        data.shop_type == "regular"
        and st.shop_visits == 3
        and refresh_rem > 0
        and not st.f19_refresh_pending
        and not _f19_hypercarry_refresh_blocked(data)
        and st.shop_f19_refreshes_done < st.f19_max_refreshes
        and profile.tier > 0
        and int(getattr(data, "current_coin", 0) or 0) >= max(0, int(getattr(data, "refresh_cost", 0) or 0))
    ):
        if budget >= st.f19_refresh_min_net_coins and (budget - int(item.price)) < st.f19_refresh_min_net_coins:
            return True

    if (
        data.shop_type == "regular"
        and st.shop_visits == 3
        and profile.tier > 0
        and _f19_next_post_regular_enhance_cost(data) == 260
        and (not State.owned_potentials or any(not p.core and 1 <= p.level < 6 for p in State.owned_potentials))
    ):
        if budget >= 1600 and (budget - int(item.price)) < 1600:
            return True

    if (
        data.shop_type == "final"
        and bool(getattr(data, "should_refresh", False))
        and refresh_rem > 0
        and bool(progress.unopened)
    ):
        ref_thr = getattr(data, "refresh_threshold", None)
        if ref_thr is not None:
            need = int(ref_thr) + int(getattr(data, "total_enhancement_cost", 0) or 0)
            if int(data.current_coin) >= need and (int(data.current_coin) - int(item.price)) < need:
                return True
    return False


def _are_final_notes_verified(core_ids: set[str]) -> bool:
    """调用 20 层 15 枚改档求解器前，核验 6 组协奏完整且本次进店背包已实读全部核心音符（区分显式 0 与漏读缺失）."""
    st = Universal650State
    return (
        len(st.harmonies_spec) == 6
        and bool(core_ids)
        and st.bag_notes_verified
        and all(m in st.verified_note_ids for m in core_ids)
    )


def _universal650_select_melody_item(items: list, data) -> Any:
    """两阶段选音符：
    - 常规页 (5/12/19F 及 20F 仍可刷新页)：按 5 级有效档位、安全垫（45 币五折主干豁免、200 币大包受约束）、关键刷新/额外强化保护与库存短板筛选；
    - 实际尾页 (20F 且 not data.should_refresh 且关键库存已实读验证)：用 15 枚改档求解器按有效档位预算比较整页组合，信息不齐时安全回退常规筛选。
    """
    if data.params.buy_melody_at_final_only and data.shop_type != "final":
        return None

    budget = max(0, int(data.current_coin) - int(data.total_enhancement_cost))
    if budget <= 0:
        return None

    core_list = Universal650State.core_note_ids or ([Universal650State.master_note] if Universal650State.master_note else [])
    if not core_list:
        return None
    core_ids = set(core_list)
    master_id = Universal650State.master_note or core_list[0]
    partner_ids = [m for m in core_list if m != master_id]

    counts = _current_core_note_counts_u650(data)
    core_items = [
        it for it in items
        if it.internal_name in core_ids and not it.bought and it.price > 0
    ]
    if not core_items:
        return None

    profile = _get_active_note_profile(data)
    progress = _core_progress()

    if data.shop_type == "final" and not data.should_refresh and _are_final_notes_verified(core_ids):
        # 背包实读的非协奏音符也可转出。未实读的字段不作为免费供体。
        for mid, _ in ALL_MELODY_CN_NAMES:
            if mid not in core_ids:
                if mid in Universal650State.verified_note_ids:
                    m = data.melodies.get(mid) if getattr(data, "melodies", None) is not None else None
                    counts[mid] = m.count if m is not None and m.count >= 0 else Universal650State.note_counts.get(mid, 0)
                else:
                    counts[mid] = 0
        return _select_final_notes(
            core_items,
            counts,
            budget,
            raw_cap=profile.final_raw_cap,
            edit_cap=profile.final_edit_cap,
        )

    # 阶段一：常规商店 (5/12/19F) 或最终商店仍有刷新 -> 母本音符天花板 × 折扣分档 × 协奏复用频次 × 有效档位
    master_cnt = counts.get(master_id, 0)
    # 防止开局辅助秘纹不送母本音符（例如暗之音前期仅 3~8 枚）把强攻/绝招/幸运等高复用主干音符锁死不买
    eff_master = max(master_cnt, 30 if Universal650State.shop_visits <= 2 else 35)
    freq_map = Universal650State.core_note_freq or {}
    has_backbone = any(v >= 2 for v in freq_map.values())
    backbone_partners = [p for p in partner_ids if not has_backbone or freq_map.get(p, 1) >= 2] or partner_ids
    max_partner = max((counts.get(p, 0) for p in backbone_partners), default=master_cnt)
    backbone_vals = sorted(counts.get(m, 0) for m in ([master_id] + backbone_partners))
    second_lowest = backbone_vals[1] if len(backbone_vals) >= 2 else backbone_vals[0]
    cushion = profile.cushion if data.shop_type == "regular" else (profile.cushion if profile.tier >= 3 else 0)
    lead_cap_80 = profile.backbone_80_lead + (2 if profile.tier == 2 and Universal650State.shop_visits >= 3 else 0)
    eligible: list[Any] = []

    for it in core_items:
        if it.price > budget:
            continue
        mid = it.internal_name
        cur = counts.get(mid, 0)
        disc = it.discount
        qty = int(it.quantity)
        if cur >= 75:
            continue
        if _would_break_critical_refresh(it, data, budget, progress, profile):
            continue

        freq = int(freq_map.get(mid, 2 if not has_backbone else 1))
        is_fringe = has_backbone and freq <= 1 and mid != master_id

        # 商品级安全垫检查：45 币五折主干 ×5 豁免安全垫；200 币大包 / 原价 / 八折边缘必检安全垫
        needs_cushion = False
        if qty == 15:
            needs_cushion = True
        elif disc > 0.85:
            needs_cushion = True
        elif is_fringe:
            needs_cushion = (disc > 0.55) or profile.fringe_50_cushion
        elif disc > 0.55:
            needs_cushion = profile.backbone_80_cushion
        if needs_cushion and (budget - it.price) < cushion:
            continue

        if mid == master_id:
            if Universal650State.shop_visits <= 2:
                cap_5 = max(45, min(60, max_partner + 20))
                cap_15 = max(40, min(55, max_partner + 15))
            else:
                cap_5 = max(45, min(68, max_partner + 12))
                cap_15 = max(40, min(55, max_partner + 8))
            if qty == 5:
                if disc <= 0.55:
                    if cur < cap_5:
                        eligible.append(it)
                elif disc <= 0.85:
                    master_80_cap = min(cap_5, max(30, max_partner + 4)) if profile.tier >= 4 else cap_5
                    if cur < master_80_cap:
                        eligible.append(it)
                else:
                    if profile.backbone_full_max == 0:
                        pass
                    elif profile.backbone_full_max > 0:
                        if cur < profile.backbone_full_max and cur <= max(profile.backbone_full_max, max_partner + 5):
                            eligible.append(it)
                    elif cur < 55 and cur <= max(40, max_partner + 5):
                        eligible.append(it)
            elif qty == 15:
                if disc <= 0.55 and cur <= cap_15:
                    eligible.append(it)
                elif data.shop_type == "final" and disc <= 0.85 and cur <= min(55, max(40, max_partner + 5)):
                    eligible.append(it)
        elif is_fringe:
            if qty == 5:
                if disc <= 0.55 and cur <= min(eff_master + 5, profile.fringe_50_max):
                    eligible.append(it)
                elif disc <= 0.85 and profile.fringe_80_max > 0 and cur <= min(eff_master, profile.fringe_80_max):
                    eligible.append(it)
            elif qty == 15:
                if disc <= 0.55 and profile.tier <= 2 and cur <= min(eff_master, 45):
                    eligible.append(it)
        else:
            if qty == 5:
                if disc <= 0.55:
                    if cur <= eff_master + 10:
                        eligible.append(it)
                elif disc <= 0.85:
                    cap_80 = max(20, eff_master + lead_cap_80) if lead_cap_80 < 0 else (eff_master + lead_cap_80)
                    if cur <= cap_80:
                        eligible.append(it)
                else:
                    if profile.backbone_full_max == 0:
                        pass
                    elif profile.backbone_full_max > 0:
                        cap_full = max(eff_master, profile.backbone_full_max) if profile.tier <= 1 else min(eff_master, profile.backbone_full_max)
                        if cur < cap_full:
                            eligible.append(it)
                    elif cur < eff_master:
                        if Universal650State.shop_visits >= 3 or cur < 30 or cur <= second_lowest:
                            eligible.append(it)
            elif qty == 15:
                if disc <= 0.55:
                    if cur <= eff_master + 8 and cur < 68:
                        eligible.append(it)
                elif data.shop_type == "final" and disc <= 0.85:
                    if cur < eff_master + max(0, lead_cap_80) and cur < 65:
                        eligible.append(it)

    if not eligible:
        return None
    eligible.sort(
        key=lambda it: (
            1 if (has_backbone and int(freq_map.get(it.internal_name, 1)) <= 1 and it.internal_name != master_id) else 0,
            0 if counts.get(it.internal_name, 0) < eff_master else 1,
            it.price / max(1, int(it.quantity)),
            -int(freq_map.get(it.internal_name, 1)),
            counts.get(it.internal_name, 0),
            it.grid_num,
        )
    )
    return eligible[0]


UNIVERSAL650_MELODY_STRATEGY = shop_pipeline.BuyPipeline(
    name="通用动态音符策略",
    sorter=lambda items: list(items),
    filterer=_universal650_select_melody_item,
    buyer=shop_pipeline.buy_general,
)


class Universal650ShopHandler(ShopHandler):
    """继承原生 ShopHandler：
    1) 进店单次开背包同时自动识别 3 张主秘纹 + 6 协奏阈值 + 全 9 音符与杂音符库存（0 额外点击）；
    2) 接入两阶段动态买音符策略 UNIVERSAL650_MELODY_STRATEGY；
    3) 分楼层控卡池强化时机 + 19F 富余刷新 & 260 币暴富强化 + 主控满级跳过主控定向特饮。
    """

    strategies = [
        U650_HC_F20_SPEC_DRINK_STRATEGY,
        U650_DRINK_BUY_STRATEGY,
        U650_HIGH_PRICE_DRINKS_STRATEGY,
        URGENT_REMAINING_DRINKS_STRATEGY,
        UNIVERSAL650_MELODY_STRATEGY,
        U650_POST_NOTE_HIGH_PRICE_DRINKS_STRATEGY,
        shop_pipeline.REMAINING_DRINKS_STRATEGY,
        shop_pipeline.FINAL_REMAINDER_STRATEGY,
    ]

    def __init__(self, interactor: ShopInteractor, data):
        super().__init__(interactor, data)
        self.bag_notes_verified: bool = False
        self.f19_refreshes_done: int = (
            int(Universal650State.f19_refreshes_used) if Universal650State.shop_visits == 3 else 0
        )
        self.enhanced_this_shop: bool = False
        self.page_index: int = 0
        self._page_tier: int | None = None
        self._page_pot_sig: tuple[tuple[str, int], ...] | None = None
        self._f1_prephase_done: bool = False
        self._hc_enhanced_first_on_page: bool = False
        Universal650State.shop_f19_refreshes_done = self.f19_refreshes_done
        Universal650State.shop_tier_locked_on_page = False
        Universal650State.bag_notes_verified = False
        Universal650State.verified_note_ids = set()

    def _is_main_trekker_fully_maxed(self) -> bool:
        hp = _hypercarry_progress()
        if not hp.reliable:
            return False
        return hp.main_full

    @staticmethod
    def _has_upgradeable_main_target() -> bool:
        """检查主控当前是否持有未满级 (1<=lv<6) 的 Lv.6 核心目标（按角色去重，绝不误把援护/粉卡算进主控）."""
        st = Universal650State
        main_tk = st.main_trekker
        targets = st.trekker_core_targets.get(main_tk, [])
        if not main_tk or not targets:
            return False
        for cname in targets:
            lv = State.owned_potentials.find_level(cname, mode="EXACT", trekker_name=main_tk)
            if 1 <= lv < 6:
                return True
        # 容错：若持有记录缺 trekker_name，仅在属于主控唯一池的记录中查找
        hp = _hypercarry_progress()
        return hp.reliable and hp.opened > hp.maxed

    def _has_single_enhance_main_finish_target(self) -> bool:
        """检查主控是否存在可由单次常规强化直接升满 Lv.6 的目标（Lv.5，或仍有 +2 时 Lv.4）."""
        st = Universal650State
        main_tk = st.main_trekker
        targets = st.trekker_core_targets.get(main_tk, [])
        min_lv = 4 if st.enhance_plus2_count < 5 else 5
        for cname in targets:
            lv = State.owned_potentials.find_level(cname, mode="EXACT", trekker_name=main_tk)
            if min_lv <= lv < 6:
                return True
        return False

    def _activate_discovered_melodies_in_context(self, parsed_counts: dict[str, int]) -> None:
        core_ids = Universal650State.core_note_ids or ([Universal650State.master_note] if Universal650State.master_note else [])
        for mid in core_ids:
            m = self.data.melodies.get(mid)
            if m is not None and m.required_count <= 0:
                m.required_count = 75
        verified_keys = {
            k for k, v in (parsed_counts or {}).items()
            if v is not None and 0 <= int(v) <= NOTE_COUNT_LIMIT
        }
        Universal650State.verified_note_ids = verified_keys
        Universal650State.bag_notes_verified = (
            len(Universal650State.harmonies_spec) == 6
            and bool(core_ids)
            and all(m in verified_keys for m in core_ids)
        )
        self.bag_notes_verified = Universal650State.bag_notes_verified
        if parsed_counts:
            self.data.melodies.update_from_count_dict(parsed_counts)

    def _update_current_melodies(self) -> None:
        """无条件单次开背包：首次自动识别 3 主秘纹与 6 协奏，并一次性读全 9 音符与杂音符总数."""
        from custom.climb_tower import climb_tower_melody_scan as mscan

        self.bag_notes_verified = False
        Universal650State.bag_notes_verified = False
        Universal650State.verified_note_ids = set()

        ctx = self.interactor.context
        if not mscan._open_melody_detail(ctx):
            return
        parsed: dict[str, int] = {}
        try:
            bag_img = getattr(ctx.tasker.controller, "cached_image", None)
            if bag_img is None:
                bag_img = _capture(ctx)
            if bag_img is not None:
                from custom.climb_tower_neural.note_ocr import normalize_image, read_inventory

                norm_img = bag_img if bag_img.shape[:2] == (720, 1280) else normalize_image(bag_img)
                if not Universal650State.concertos_discovered:
                    _discover_concertos_from_bag_image(ctx, norm_img)

                inv = read_inventory(ctx, norm_img, "bag")
                parsed = {
                    k: int(v) for k, v in (inv.get("counts") or {}).items()
                    if v is not None and 0 <= int(v) <= NOTE_COUNT_LIMIT
                }

            # 若统一背包读数缺核心音符，原地补扫核心音符
            core_ids = Universal650State.core_note_ids or ([Universal650State.master_note] if Universal650State.master_note else [])
            missing_core = [m for m in core_ids if m not in parsed]
            if missing_core:
                fallback_counts = mscan.scan_melody_counts(ctx, missing_core)
                for k, v in fallback_counts.items():
                    if v is not None and 0 <= v <= NOTE_COUNT_LIMIT:
                        parsed[k] = int(v)

            if parsed:
                Universal650State.note_counts.update(parsed)
                core_set = set(core_ids)
                non_core_vals = [cnt for k, cnt in parsed.items() if k not in core_set]
                if len(non_core_vals) >= 4 or len(parsed) >= 9:
                    Universal650State.junk_note_count = sum(non_core_vals)
                self.bag_notes_verified = (
                    len(Universal650State.harmonies_spec) == 6
                    and bool(core_ids) and all(m in parsed for m in core_ids)
                )
        except Exception as exc:
            logger.warning(f"[通用650] 背包音符/协奏统一读取异常: {exc}")
        finally:
            mscan._close_bag(ctx)

        self._activate_discovered_melodies_in_context(parsed)

    def _should_enhance_first(self) -> bool:
        if not State.owned_potentials or self.data.total_enhancement_count <= 0 or self.data.enhance_error > 0:
            return False
        if self.data.shop_type != "regular" or Universal650State.shop_visits <= 1:
            return False
        # 12/19 层完整偏主控：主控未开齐且尚差一次升满形成补位 (regular>=6, upgradable==3)，先常规强化一次再重评货架与牌池
        if (
            Universal650State.hypercarry_full_mode
            and Universal650State.shop_visits in (2, 3)
            and not self._hc_enhanced_first_on_page
        ):
            hp = _hypercarry_progress()
            if (
                hp.reliable
                and bool(hp.missing_names)
                and hp.regular >= 6
                and hp.upgradable == 3
                and self._has_single_enhance_main_finish_target()
            ):
                self._hc_enhanced_first_on_page = True
                floor_tag = "12层" if Universal650State.shop_visits == 2 else "19层"
                logger.info(
                    f"[通用650] {floor_tag}偏主控优先强化腾位：regular={hp.regular}, upgradable=3，先常规强化1次冲击补位再重评货架"
                )
                return True
        non_maxed = [p for p in State.owned_potentials if not p.core and 1 <= p.level < 6]
        if len(non_maxed) < 4:
            return False
        target_lv = 4 if Universal650State.enhance_plus2_count < 5 else 5
        ready_cnt = sum(1 for p in non_maxed if p.level == target_lv)
        if ready_cnt / len(non_maxed) >= 0.33:
            floor_tag = "12层" if Universal650State.shop_visits == 2 else "19层"
            logger.info(
                f"[通用650] {floor_tag}商店优先强化控池：未满级中 Lv.{target_lv} 占 {ready_cnt}/{len(non_maxed)}，先强化腾池再买特饮"
            )
            return True
        return False

    def can_afford_refresh(self) -> bool:
        if Universal650State.shop_visits == 3 and Universal650State.f19_refresh_pending:
            return False
        if _f19_hypercarry_refresh_blocked(self.data):
            logger.info(
                f"[通用650] 19层偏主控留刷新给20层：主控未开齐且实读余次={self.data.refresh_remaining}，跳过19层刷新"
            )
            return False
        if (
            self.data.shop_type == "regular"
            and Universal650State.shop_visits == 3
            and self.f19_refreshes_done < Universal650State.f19_max_refreshes
            and self.data.refresh_remaining > 0
            and int(self.data.current_coin) >= max(0, int(self.data.refresh_cost))
        ):
            net_after_enhance = int(self.data.current_coin) - int(self.data.total_enhancement_cost)
            if net_after_enhance >= Universal650State.f19_refresh_min_net_coins:
                logger.info(
                    f"[通用650] 19层商店富余刷新({self.f19_refreshes_done + 1}/{Universal650State.f19_max_refreshes})："
                    f"金币 {self.data.current_coin} - 强化预留 {self.data.total_enhancement_cost} = {net_after_enhance} "
                    f">= {Universal650State.f19_refresh_min_net_coins}，多开1页货架补特饮/核心"
                )
                return True
        return super().can_afford_refresh()

    def refresh(self):
        st = Universal650State
        if self.data.shop_type == "regular" and st.shop_visits == 3:
            # 父类刷新成功和中途停止都返回 None。点击前落盘，下一页读到真实余次后再结算。
            st.f19_refresh_pending = self.data.refresh_remaining
            st.save_checkpoint()
        super().refresh()
        self._page_tier = None
        Universal650State.shop_tier_locked_on_page = False

    def reconcile_f19_refresh(self) -> None:
        """在下一页或重入后的第一页核对刷新扣次，绝不根据 stopping 猜测点击结果。"""
        st = Universal650State
        before = st.f19_refresh_pending
        if not before or st.shop_visits != 3 or self.data.shop_type != "regular":
            return
        remaining = self.data.refresh_remaining
        # 本体 OCR 未命中时也返回 0。余次未变也需复核，避免用刷新前的旧帧再点一次。
        if not 0 < remaining < before:
            for _ in range(2):
                if self.interactor.context.tasker.stopping:
                    return
                time.sleep(0.2)
                self.interactor.screenshot()
                current = self.interactor.get_refresh_remaining()
                if 0 < current < before or current == remaining == before:
                    remaining = current
                    break
                remaining = current
            else:
                # 持续读到 0 或矛盾值时禁止再次刷新。保留待核对记录供中断重入时复查。
                self.data.refresh_remaining = 0
                logger.info("[通用650] 19层刷新余次未能核实，本店暂停追加刷新")
                return
        self.data.refresh_remaining = remaining
        if remaining == before and self.page_index > 1:
            # 同一次购物中，父类可能将动画漏读的 0 当成成功。只在重入首页允许重试。
            logger.info("[通用650] 19层刷新后余次未变，保留待核对记录，停止本次追加刷新")
            return
        if remaining < before:
            self.f19_refreshes_done += 1
            st.f19_refreshes_used = self.f19_refreshes_done
            st.shop_f19_refreshes_done = self.f19_refreshes_done
        st.f19_refresh_pending = 0
        st.save_checkpoint()

    def _enhance(self) -> bool:
        ok = super()._enhance()
        if ok:
            self.enhanced_this_shop = True
            self._page_tier = None
            Universal650State.shop_tier_locked_on_page = False
        return ok

    def _should_buy_f19_260_enhance(self) -> bool:
        if (
            self.data.shop_type != "regular"
            or Universal650State.shop_visits != 3
            or self.data.enhance_error > 0
            or int(self.data.current_enhancement_cost) != 260
            or int(self.data.current_coin) < 1600
        ):
            return False
        if State.owned_potentials and not any(not p.core and 1 <= p.level < 6 for p in State.owned_potentials):
            return False
        return True

    def enhance_all(self):
        # 父类收尾会重新计算次数。首店前置强化未确认时，本店不再补点。
        if self._f1_prephase_done and (self.data.enhance_error or self.interactor.context.tasker.stopping):
            return
        super().enhance_all()
        if self._should_buy_f19_260_enhance():
            logger.info(
                f"[通用650] 19层暴富溢出局触发 260 币强化：常规强化后仍余 {self.data.current_coin} 币(>=1600)，顺手补 1 抓核心"
            )
            self._enhance()

    def _update_shop_type(self) -> None:
        # 计层与父类购物共享同一份已确认读数。独立使用处理器时仍允许本体识别。
        if self.data.shop_type not in ("regular", "final"):
            super()._update_shop_type()

    def read_shop_page_info(self) -> None:
        super().read_shop_page_info()
        self._sync_notes_to_state()

    def _mask_unneeded_specified_drinks(self) -> None:
        if not Universal650State.potentials_reliable:
            return
        if _missing_core_levels_u650() == 0:
            for item in self.data.items:
                if item.internal_name == "potential_drink" and not item.bought:
                    item.bought = True
                    logger.info(
                        f"[通用650] 全队核心潜能已全满，跳过潜能特饮 (格子 {item.grid_num}, {item.price}币)"
                    )
            return
        if not self._is_main_trekker_fully_maxed():
            return
        for item in self.data.items:
            if item.internal_name == "potential_drink" and item.trekker_specified and not item.bought:
                item.bought = True
                logger.info(
                    f"[通用650] 主控「{Universal650State.main_trekker}」Lv.6核心已全满，跳过主控定向特饮 (格子 {item.grid_num}, {item.price}币)"
                )

    def _sync_page_note_tier(self) -> None:
        """统一采样点判档并保持同页稳定：
        - 进店/刷新换页首次判档；
        - 同页单纯买音符期间锁档不抖动；
        - 潜能变化（买特饮/强化）或达到毕业条件时立即重判。
        """
        pot_sig = tuple((p.name, int(p.level)) for p in State.owned_potentials)
        prog = _core_progress()
        just_graduated = (
            not Universal650State.resumed_without_checkpoint
            and Universal650State.potentials_reliable
            and prog.missing >= 0
            and not prog.unopened
            and prog.after_edit == 0
            and self._page_tier != 0
        )
        if self._page_tier is None or pot_sig != self._page_pot_sig or just_graduated:
            tier, reason, info = _resolve_effective_note_tier(
                data=self.data,
                in_shop=True,
                enhanced_this_shop=self.enhanced_this_shop,
            )
            self._page_tier = tier
            self._page_pot_sig = pot_sig
            Universal650State.effective_note_tier = tier
            Universal650State.effective_note_tier_reason = reason
            Universal650State.shop_f19_refreshes_done = self.f19_refreshes_done
            Universal650State.shop_tier_locked_on_page = True
            prof = NOTE_WEIGHT_PROFILES.get(tier, NOTE_WEIGHT_PROFILES[2])
            logger.info(
                f"[通用650] 音符权重判档 | 第{Universal650State.shop_visits}店P{max(1, self.page_index)} | "
                f"N={info['n_lv6']}核 基础={info['base_tier']} -> 有效={tier}({prof.name}, {reason}) | "
                f"D={info['after_edit']} 基准={info['baseline_d']} 领先={info['lead']} 未开={info['unopened']}(T0:{info['unopened_t0']})"
            )
        else:
            Universal650State.effective_note_tier = self._page_tier
            Universal650State.shop_f19_refreshes_done = self.f19_refreshes_done
            Universal650State.shop_tier_locked_on_page = True

    def read_goods_page_info(self) -> None:
        super().read_goods_page_info()
        self.page_index += 1
        self._page_tier = None
        self._hc_enhanced_first_on_page = False
        Universal650State.shop_tier_locked_on_page = False
        for item in self.data.items:
            _sanitize_shop_item_price(item)
        self._mask_unneeded_specified_drinks()

    def _f1_enhance_once(self) -> bool:
        """首店每次只发一次请求。费用与余额未确认时只复读，不重发。"""
        data = self.data
        stream = data._enhancement_calculator._enhancement_cost_stream(
            data.current_enhancement_cost, data.params.initial_enhancement_cost
        )
        expected_coin = data.current_coin - next(stream)
        expected_cost = next(stream)
        if not self._enhance():
            return False  # 本体已累加 enhance_error
        for attempt in range(3):
            if self.interactor.context.tasker.stopping:
                return False
            if attempt:
                time.sleep(0.2)
                self.interactor.update_image()
                self._update_enhancement_cost()
                self.update_coin()
            if data.current_enhancement_cost == expected_cost and data.current_coin == expected_coin:
                return True
        data.enhance_error += 1
        logger.warning(
            f"[通用650] 首店强化后费用/余额未确认，预期 {expected_cost}/{expected_coin}，"
            f"实读 {data.current_enhancement_cost}/{data.current_coin}，停止本店强化"
        )
        return False

    def _run_f1_hypercarry_prephase(self) -> None:
        """第 1 店（5 层）完整偏主控前置阶段：
        可负担的主控定向特饮 (C-price>=E, 仅一次) -> 常规强化 -> 符合预算的 260 档 (实余>=540, 仅一次) -> 重进货架回原循环。
        """
        st = Universal650State
        if self._f1_prephase_done:
            return
        if (
            self.data.shop_type != "regular"
            or st.shop_visits != 1
            or not st.hypercarry_full_mode
            or self.interactor.context.tasker.stopping
        ):
            return
        self._f1_prephase_done = True

        hp = _hypercarry_progress()
        if not (hp.reliable and bool(hp.missing_names)):
            return

        if self.data.current_enhancement_cost < 0:
            self.data.enhance_error += 1
            return

        # 1) 首瓶可负担主控定向特饮（含原价 200 币），优先于更便宜的普通特饮，最多试一次
        if st.hc_enable_f1_spec_drink and not st.f1_spec_drink_attempted:
            cur_coin = int(getattr(self.data, "current_coin", -1) or -1)
            enh_reserve = int(getattr(self.data, "total_enhancement_cost", 0) or 0)
            if cur_coin > 0 and enh_reserve >= 0:
                spec_cands = [
                    it for it in self.data.items
                    if it.internal_name == "potential_drink"
                    and it.trekker_specified
                    and not it.bought
                    and it.price > 0
                    and (cur_coin - int(it.price)) >= enh_reserve
                ]
                if spec_cands:
                    spec_cands.sort(key=lambda it: (it.price, it.grid_num))
                    target = spec_cands[0]
                    st.f1_spec_drink_attempted = True
                    if not st.save_checkpoint():
                        st.f1_spec_drink_attempted = False
                        logger.warning("[通用650] 5层偏主控前置：首瓶定向特饮写盘失败，跳过本次前置购买")
                    else:
                        logger.info(
                            f"[通用650] 5层偏主控前置：优先买主控定向特饮 格子{target.grid_num} "
                            f"({target.price}币, 金币={cur_coin}, 强化预留={enh_reserve})"
                        )
                        bought_ok = shop_pipeline.buy_general(target, self)
                        self._page_tier = None
                        st.shop_tier_locked_on_page = False
                        st.save_checkpoint()
                        logger.info(
                            f"[通用650] 5层首瓶定向特饮尝试完成(结果={'成功' if bought_ok else '失败'}, 余币={self.data.current_coin})"
                        )

        if self.interactor.context.tasker.stopping:
            return
        hp = _hypercarry_progress()
        if not (hp.reliable and bool(hp.missing_names)):
            return

        # 2) 若有可升主控目标且常规强化费用可读，先完成常规强化，再评估唯一一次额外 260 档
        if not self._has_upgradeable_main_target():
            return

        did_enhance = False
        # 0 是免费档。以购买后的首次可负担次数为上限，每档再核实实时条件。
        for _ in range(self.data.total_enhancement_count):
            if (
                self.interactor.context.tasker.stopping
                or self.data.enhance_error
                or self.data.total_enhancement_count <= 0
                or not self._has_upgradeable_main_target()
            ):
                break
            did_enhance = True
            if not self._f1_enhance_once():
                break

        if self.interactor.context.tasker.stopping:
            return
        hp = _hypercarry_progress()
        min_coins_260 = int(st.hc_f1_extra_260_min_coins)
        if (
            st.hc_enable_f1_extra_260
            and not st.f1_extra_260_attempted
            and self.data.enhance_error == 0
            and int(getattr(self.data, "current_enhancement_cost", -1) or -1) == 260
            and int(getattr(self.data, "current_coin", -1) or -1) >= min_coins_260
            and hp.reliable
            and bool(hp.missing_names)
            and self._has_upgradeable_main_target()
        ):
            st.f1_extra_260_attempted = True
            if not st.save_checkpoint():
                st.f1_extra_260_attempted = False
                logger.warning("[通用650] 5层偏主控前置：额外260强化写盘失败，跳过本次额外强化")
            else:
                logger.info(
                    f"[通用650] 5层偏主控前置：触发单次额外260币强化 "
                    f"(实余={self.data.current_coin}>={min_coins_260}, 主控缺卡={len(hp.missing_names)})"
                )
                ok_260 = self._f1_enhance_once()
                did_enhance = True
                st.save_checkpoint()
                logger.info(
                    f"[通用650] 5层额外260强化尝试完成(结果={'成功' if ok_260 else '失败'}, "
                    f"余币={self.data.current_coin}, 下档费用={self.data.current_enhancement_cost})"
                )

        # 3) 若执行过强化（已退回商店主界面），重新进入购物并刷新货架、余额与档位，禁止复用旧坐标或旧购买标记
        if did_enhance and not self.interactor.context.tasker.stopping:
            saved_page_idx = self.page_index
            self.read_goods_page_info()
            self.page_index = max(1, saved_page_idx)

    def _buy_plan_generator(self):
        # 每笔购买后从高优策略重扫，确保：1) 买特饮触发毕业立即切档；2) 20 层买音符导致 should_refresh 翻转时立刻重检紧急剩余特饮；
        # 3) 同页单纯买音符期间档位保持锁定不抖动。
        while not self.interactor.context.tasker.stopping:
            self._mask_unneeded_specified_drinks()
            self._sync_page_note_tier()
            picked = None
            for buy_plan in self.strategies:
                plan = buy_plan.get_plan(self)
                if plan.target_item:
                    picked = plan
                    break
            if picked is None:
                return
            yield picked

    def execute_buy_plan(self):
        try:
            self._run_f1_hypercarry_prephase()
            super().execute_buy_plan()
        finally:
            Universal650State.shop_tier_locked_on_page = False
            self._sync_notes_to_state()

    def _sync_notes_to_state(self) -> None:
        try:
            core_ids = Universal650State.core_note_ids or ([Universal650State.master_note] if Universal650State.master_note else [])
            # 本体初始化库存为 0，只有背包实读才能作为早退依据。
            for mid in core_ids:
                m = self.data.melodies.get(mid)
                if m is not None and m.count >= 0:
                    Universal650State.note_counts[mid] = int(m.count)
        except Exception:
            pass


@AgentServer.custom_action("u650_shop_action")
class Universal650ShopAction(CustomAction):
    """通用 650 商店主动作：5F 无 650 熔断 + 5F 首次自动识别秘纹/协奏 + 12F 进店体检熔断 + 无 19F 终审."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        interactor = ShopInteractor(context)
        shop_type = interactor.check_shop_type()
        # 类型识别失败返回空串。未确认前不得计层、跑体检或覆盖同店快照。
        for _ in range(2):
            if shop_type in ("regular", "final") or context.tasker.stopping:
                break
            time.sleep(0.2)
            interactor.screenshot()
            shop_type = interactor.check_shop_type()
        if context.tasker.stopping:
            return False
        if shop_type not in ("regular", "final"):
            logger.warning("[通用650] 商店类型识别失败，保留当前进度并停止本次购物")
            return False
        prev_stage = Universal650State.shop_stage
        reentering_same_shop = (
            prev_stage in ("in_shop", "pending_exit")
            and Universal650State.shop_visit_type == shop_type
            and Universal650State.shop_visits > 0
        )

        # 上次已完成本店购物与强化、尚未点「上楼/离开星塔」前中断：重入同一商店直接放行离开，绝不重复计层
        if reentering_same_shop and prev_stage == "pending_exit":
            context.override_pipeline({U650_SHOP_ABORT_NODE: {"enabled": False}})
            logger.info(
                f"[通用650] 检测到第 {Universal650State.shop_visits} 店({shop_type})已完成购物待离开，跳过重复计次并直接离开商店"
            )
            return not context.tasker.stopping

        if reentering_same_shop:
            logger.info(
                f"[通用650] 断点续行重入同一商店(第 {Universal650State.shop_visits} 店, {shop_type})，"
                f"保持访问序号与 19F 已用刷新={Universal650State.f19_refreshes_used}"
            )
        coins_before = interactor.get_current_coin()
        if context.tasker.stopping:
            return False

        cold_resume_shop = Universal650State.resumed_without_checkpoint
        if cold_resume_shop and shop_type == "final":
            Universal650State.gamble_650_won = True
            Universal650State.gamble_650_resolved = True
            Universal650State.resumed_without_checkpoint = False
            logger.info("[自动毕业爬塔] 冷启动续行直接命中 20 层最终商店，已自动校准阶段=4并跳过前期早退")

        # 若 650 赌局结果仍未定，用进店金币做最终复核
        if Universal650State.gamble_650_triggered and not Universal650State.gamble_650_resolved:
            won, _ = _evaluate_650_from_coins_u650(coins_before, after_popup=True)
            if won is None and coins_before >= 1100:
                Universal650State.gamble_650_won = True
                Universal650State.gamble_650_resolved = True

        # 650 复核可能自行写盘，待其完成再推进访问序号，避免写出已计次却仍为 idle 的快照。
        if not reentering_same_shop:
            Universal650State.confirm_shop_exited()
            Universal650State.f1_spec_drink_attempted = False
            Universal650State.f1_extra_260_attempted = False
            if shop_type == "final":
                Universal650State.shop_visits = 4
            else:
                Universal650State.shop_visits += 1

        # 5F 未命中/未遇 650 跳过购物直接早退分解（无快照塔内冷启动续行或同店重入时不误杀）
        if (
            Universal650State.enable_650_abort
            and not cold_resume_shop
            and not reentering_same_shop
            and shop_type == "regular"
            and Universal650State.shop_visits == 1
            and not Universal650State.gamble_650_won
        ):
            Universal650State.need_early_abort = True
            Universal650State.abort_reason = "到达5层商店仍未遇到/未命中650赌局"
            logger.info(f"[通用650] {Universal650State.abort_reason}，跳过购物直接退出并分解纪录！")
            context.override_pipeline({U650_SHOP_ABORT_NODE: {"enabled": True}})
            return True

        context.override_pipeline({U650_SHOP_ABORT_NODE: {"enabled": False}})
        data = ShopAction._init_data(context, argv.node_name)
        data.shop_type = shop_type
        handler = Universal650ShopHandler(interactor, data)
        handler.read_shop_page_info()

        # 无快照塔内冷启动：首次常规店结合背包音符总量与金币安全推断楼层阶段，并放行本层不误早退
        if cold_resume_shop and shop_type == "regular":
            inferred_visit = _infer_cold_resume_shop_visit(coins_before)
            Universal650State.shop_visits = max(Universal650State.shop_visits, inferred_visit)
            Universal650State.gamble_650_won = True
            Universal650State.gamble_650_resolved = True
            Universal650State.resumed_without_checkpoint = False
            logger.info(
                f"[自动毕业爬塔] 冷启动续行常规商店阶段校准 -> 第 {Universal650State.shop_visits} 次进店 "
                f"(金币={coins_before}, 核心音符={sum(Universal650State.note_counts.get(m, 0) for m in Universal650State.core_note_ids)}枚)"
            )
        # 12F 商店进店天谴体检熔断（无 19F 终审，过 12F 全部打完 20F；冷启动续行或同店重入时不误杀）
        if (
            Universal650State.enable_12f_abort
            and not cold_resume_shop
            and not reentering_same_shop
            and shop_type == "regular"
            and Universal650State.shop_visits == 2
        ):
            should_abort, reason, metrics = _evaluate_12f_checkpoint_universal(
                coins_before, bag_notes_verified=handler.bag_notes_verified
            )
            Universal650State.checkpoint_12f_record = {
                "passed": not should_abort,
                "reason": reason,
                "coins": coins_before,
                "core_grabs": metrics.get("core_grabs"),
                "core_note_sum": metrics.get("core_note_sum"),
                "min_grabs": metrics["eff_min_grabs"],
                "min_notes": metrics["eff_min_notes"],
                "notes_verified": handler.bag_notes_verified,
                "junk_count": len(metrics.get("junk_cards") or []),
                "hypercarry_mode": metrics.get("hypercarry_mode"),
                "main_opened": metrics.get("main_opened"),
                "main_maxed": metrics.get("main_maxed"),
                "main_regular": metrics.get("main_regular"),
                "main_upgradable": metrics.get("main_upgradable"),
                "main_gap": metrics.get("main_gap"),
                "main_padding": metrics.get("main_padding"),
            }
            Universal650State.trace_add("checkpoint_12f", dict(Universal650State.checkpoint_12f_record))
            if should_abort:
                Universal650State.need_early_abort = True
                Universal650State.abort_reason = f"12层商店天谴熔断({reason})"
                logger.info(f"[通用650] {Universal650State.abort_reason}，跳过12层购物直接退出并分解重开！")
                context.override_pipeline({U650_SHOP_ABORT_NODE: {"enabled": True}})
                return True
            logger.info(
                f"[通用650] 12层商店体检通过 | 金币={coins_before} | Lv.6核心={metrics['core_grabs']}抓 | "
                f"废卡={len(metrics['junk_cards'])}张 | 核心音符={metrics['core_note_sum']}枚 -> 继续冲刺20层"
            )

        # 标记正式进入本店购物阶段并落盘，确保店内任意时点中断重启重入同一商店均不会重复计层
        Universal650State.shop_stage = "in_shop"
        Universal650State.shop_visit_type = shop_type
        Universal650State.save_checkpoint()

        shop_refreshes = 0
        shop_bought: list[dict[str, Any]] = []
        while not interactor.context.tasker.stopping:
            handler.read_goods_page_info()
            handler.reconcile_f19_refresh()
            if interactor.context.tasker.stopping:
                break
            pre_bought = {id(it) for it in handler.data.items if it.bought}
            handler.execute_buy_plan()
            for it in handler.data.items:
                if it.bought and id(it) not in pre_bought:
                    shop_bought.append({"item": it.display_name or it.internal_name, "qty": it.quantity, "price": it.price})
            if interactor.context.tasker.stopping or not handler.can_afford_refresh():
                break
            handler.refresh()
            shop_refreshes += 1

        # 若购物期间收到任务停止请求：保留 shop_stage="in_shop" 不提交离店档位，重入同店可继续完成购物与强化
        if interactor.context.tasker.stopping:
            Universal650State.shop_tier_locked_on_page = False
            Universal650State.save_checkpoint()
            return False

        handler.enhance_all()
        if interactor.context.tasker.stopping:
            Universal650State.shop_tier_locked_on_page = False
            Universal650State.save_checkpoint()
            return False

        if interactor.back_to_main_page() is False or context.tasker.stopping:
            Universal650State.save_checkpoint()
            return False
        Universal650State.trace_add(
            "shop",
            {
                "visit": Universal650State.shop_visits,
                "type": shop_type,
                "coins_in": coins_before,
                "coins_out": int(getattr(handler.data, "current_coin", -1)),
                "refreshes": shop_refreshes,
                "bought": shop_bought,
                "enh_cost_end": int(getattr(handler.data, "current_enhancement_cost", -1)),
            },
        )
        # 购物与强化完整结束，回到商店主界面待离开：固化离店事件档位，标记 pending_exit 等待离开动作确认
        Universal650State.shop_tier_locked_on_page = False
        eff_t, eff_reason, _ = _resolve_effective_note_tier(data=None, in_shop=False)
        Universal650State.effective_note_tier = eff_t
        Universal650State.effective_note_tier_reason = f"post_shop:{eff_reason}"
        Universal650State.event_note_tier = eff_t
        Universal650State.shop_stage = "pending_exit"
        Universal650State.shop_visit_type = shop_type
        Universal650State.save_checkpoint()
        return True


@AgentServer.custom_action("u650_leave_shop")
class Universal650LeaveShopAction(CustomAction):
    """只提交上楼请求。下一层选牌、事件或最终商店才是离店证据。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        st = Universal650State
        if context.tasker.stopping or not argv.box or st.shop_stage != "pending_exit":
            return False
        x, y, w, h = map(int, argv.box)
        if w <= 0 or h <= 0 or st.shop_leave_attempts >= 2:
            logger.warning("[通用650] 上楼位置无效或重试已达上限，保留待离店状态")
            return False
        st.shop_leave_attempts += 1
        job = context.tasker.controller.post_click(x + w // 2, y + h // 2).wait()
        return job.succeeded and not context.tasker.stopping


def _infer_cold_resume_shop_visit(coins_before: int) -> int:
    """无断点快照从星塔内冷启动首次进入常规商店时，按背包音符总量与金币安全推断楼层阶段 (1=5F, 2=12F, 3=19F)."""
    core_ids = Universal650State.core_note_ids or ([Universal650State.master_note] if Universal650State.master_note else [])
    core_sum = sum(int(Universal650State.note_counts.get(m, 0)) for m in core_ids)
    all_sum = sum(int(v) for v in Universal650State.note_counts.values())
    if core_sum >= 135 or all_sum >= 180:
        return 3
    if core_sum >= 75 or coins_before >= 1650:
        return 2
    return 1


# ---------------- 6. 独立早退分解状态机与循环控制器 ----------------

@AgentServer.custom_action("u650_abort_and_decompose")
class Universal650AbortAndDecomposeAction(CustomAction):
    """独立早退与高分自动解锁分解状态机（零外部脚本依赖）：
    - 选潜能界面直接点左上角退出；
    - 过层走廊先确认关闭「自动前进中」、防音符弹窗竞态与误入背包自愈后再点左上角退出；
    - 结算页先检测并解锁高分自动「已锁定」，再点垃圾桶/放弃纪录并确认。
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        logger.info(f"[通用650] 开始执行早退分解流程，原因: {Universal650State.abort_reason}")
        context.override_pipeline({U650_SHOP_ABORT_NODE: {"enabled": False}})

        exited_tower = False

        # 阶段 A: 退出星塔进入结算页（优先快速模板匹配，合并弹窗 OCR，缩短空等）
        for _ in range(55):
            if context.tasker.stopping:
                return False
            img = _capture(context)

            if self._is_outside_tower(context, img):
                exited_tower = True
                logger.info("[通用650] 已退回星塔外入口")
                break

            save_btn_fast = context.run_recognition("星塔_保存记录_agent", img)
            if save_btn_fast and save_btn_fast.hit:
                logger.info("[通用650] 已进入结算页，准备分解/放弃纪录")
                break

            if self._dismiss_reward_popup(context, img):
                time.sleep(0.25)
                continue

            # 单次弹窗区 OCR 同时识别「放弃」与「确认」，省去每帧重复扫大区域
            modal_hits = _ocr_region(
                context,
                img,
                roi=[150, 220, 980, 460],
                expected=_lang_ocr("modal_give_up") + _lang_ocr("modal_confirm"),
                threshold=0.55,
            )
            if modal_hits:
                give_up_kws = ("放弃", "放棄", "结束", "結束", "give up", "abandon", "撤退", "諦める", "포기")
                give_up_hit = next(
                    (h for h in modal_hits if any(k in (h.text or "").lower() for k in give_up_kws)),
                    None,
                )
                hit_use = give_up_hit or modal_hits[0]
                logger.info(f"[通用650] 点击弹窗按钮: {hit_use.text}")
                _click_box_center(context, hit_use.box)
                time.sleep(0.35)
                continue

            # 新版 UI：选潜能弹窗自带左上角退出，直接点退出弹放弃菜单
            take_pot = context.run_recognition("星塔_节点_进入潜能选择_agent", img)
            if take_pot and take_pot.hit:
                back_btn = self._find_top_left_exit(context, img)
                target_box = back_btn if back_btn is not None else [46, 20, 36, 36]
                logger.info(f"[通用650] 早退途中处于潜能选卡界面，直接点击左上角退出 {target_box}")
                _click_box_center(context, target_box)
                time.sleep(0.35)
                continue

            if self._is_settlement_page(context, img):
                logger.info("[通用650] 已进入结算页，准备分解/放弃纪录")
                break

            auto_running_box = self._find_auto_advance_running(context, img)
            if auto_running_box is not None:
                logger.info(f"[通用650] 检测到右下角「自动前进中」，点击暂停自动前进 {auto_running_box}")
                _click_box_center(context, auto_running_box)
                time.sleep(0.2)
                continue

            if self._clear_blocking_overlay_for_abort(context, img):
                time.sleep(0.3)
                continue

            if self._can_click_top_left_exit(context, img):
                fresh_img = _capture(context)
                if self._dismiss_reward_popup(context, fresh_img):
                    time.sleep(0.25)
                    continue
                note_banner = _ocr_region(
                    context,
                    fresh_img,
                    roi=[450, 15, 380, 75],
                    expected=_lang_ocr("note_banner"),
                    threshold=0.6,
                )
                if note_banner:
                    _click_box_center(context, [640, 645, 40, 20])
                    time.sleep(0.25)
                    continue
                if self._find_auto_advance_running(context, fresh_img) is not None:
                    continue

                back_btn = self._find_top_left_exit(context, fresh_img)
                target_box = back_btn if back_btn is not None else [46, 20, 36, 36]
                logger.info(f"[通用650] 自动前进已停止(或商店层)，点击左上角退出 {target_box}")
                _click_box_center(context, target_box)
                time.sleep(0.35)
                continue

            time.sleep(0.25)

        # 阶段 B: 结算页高分自动解锁 + 销毁/分解纪录
        if not exited_tower:
            trash_clicks = 0
            for _ in range(25):
                if context.tasker.stopping:
                    return False
                img = _capture(context)

                if self._is_outside_tower(context, img):
                    logger.info("[通用650] 已退出并完成纪录分解，准备重开下一局")
                    break

                if self._dismiss_reward_popup(context, img):
                    time.sleep(0.25)
                    continue

                if self._click_confirm_if_present(context, img):
                    trash_clicks = 0
                    time.sleep(0.35)
                    continue

                save_btn = context.run_recognition("星塔_保存记录_agent", img)
                if save_btn and save_btn.hit:
                    locked_hits = _ocr_region(
                        context,
                        img,
                        roi=[30, 615, 190, 75],
                        expected=_lang_ocr("locked"),
                        threshold=0.5,
                    )
                    if locked_hits:
                        logger.info(f"[通用650] 检测到高分纪录自动「{locked_hits[0].text}」，先点击解锁再销毁")
                        _click_box_center(context, locked_hits[0].box)
                        trash_clicks = 0
                        time.sleep(0.3)
                        continue
                    if trash_clicks >= 2:
                        _click_box_center(context, [60, 638, 110, 34])
                        trash_clicks = 0
                        time.sleep(0.3)
                        continue

                    pref_hits = _ocr_region(
                        context,
                        img,
                        roi=[200, 620, 160, 70],
                        expected=_lang_ocr("favorite"),
                        threshold=0.55,
                    )
                    if pref_hits:
                        px, py, _, _ = pref_hits[0].box
                        trash_box = [max(400, int(px + 174)), max(620, int(py - 11)), 36, 36]
                    else:
                        trash_box = [432, 637, 30, 33]
                    logger.info(f"[通用650] 点击结算页销毁纪录垃圾桶图标 {trash_box}")
                    _click_box_center(context, trash_box)
                    trash_clicks += 1
                    time.sleep(0.4)
                    continue

                decomp = _ocr_region(
                    context,
                    img,
                    roi=[0, 500, 1020, 220],
                    expected=_lang_ocr("decomp"),
                    threshold=0.5,
                )
                if decomp:
                    logger.info(f"[通用650] 点击分解/放弃纪录按钮: {decomp[0].text}")
                    _click_box_center(context, decomp[0].box)
                    time.sleep(0.35)
                    continue

                time.sleep(0.25)

        Universal650State.aborted_this_run = True
        Universal650State.aborted_runs += 1
        Universal650State.clear_checkpoint()
        return True

    @staticmethod
    def _dismiss_reward_popup(context: Context, image) -> bool:
        for dismiss_node in ("星塔_点击空白处关闭_agent", "星塔_默契提升_agent"):
            d = context.run_recognition(dismiss_node, image)
            if d and d.hit and d.best_result:
                _click_box_center(context, d.best_result.box)
                return True
        return False

    @staticmethod
    def _find_auto_advance_running(context: Context, image) -> list[int] | None:
        running = context.run_recognition("星塔_神经网络_暂停自动前进", image)
        if not (running and running.hit):
            txt = context.run_recognition("星塔_神经网络_自动前进中", image)
            if not (txt and txt.hit):
                ocr_hits = _ocr_region(
                    context,
                    image,
                    roi=[1100, 630, 180, 85],
                    expected=_lang_ocr("auto_running"),
                    threshold=0.65,
                )
                if not ocr_hits:
                    return None
        ctrl = context.run_recognition("星塔_神经网络_自动前进控件", image)
        if ctrl and ctrl.hit and ctrl.best_result:
            return list(ctrl.best_result.box)
        return [1167, 591, 64, 56]

    @staticmethod
    def _can_click_top_left_exit(context: Context, image) -> bool:
        shop_main = context.run_recognition("星塔_节点_商店_回到商店层_agent", image)
        if shop_main and shop_main.hit:
            return True
        for node in ("星塔_神经网络_自动前进已关闭文字", "星塔_神经网络_恢复自动前进", "星塔_神经网络_自动前进已关闭图标"):
            res = context.run_recognition(node, image)
            if res and res.hit:
                return True
        stopped_ocr = _ocr_region(
            context,
            image,
            roi=[1100, 630, 180, 85],
            expected=_lang_ocr("auto_paused"),
            threshold=0.7,
        )
        return bool(stopped_ocr)

    @staticmethod
    def _clear_blocking_overlay_for_abort(context: Context, image) -> bool:
        bag_title = context.run_recognition("星塔_背包_核实背包界面_agent", image)
        bag_tip = None
        if not (bag_title and bag_title.hit):
            bag_tip = _ocr_region(
                context,
                image,
                roi=[300, 300, 420, 80],
                expected=_lang_ocr("bag_tip"),
                threshold=0.6,
            )
        if (bag_title and bag_title.hit) or bag_tip:
            back = context.run_recognition("星塔_背包_点击退出按钮_agent", image)
            close_box = list(back.best_result.box) if (back and back.hit and back.best_result) else [46, 21, 37, 36]
            logger.info(f"[通用650] 早退途中检测到误入星塔背包，点击返回关闭背包 {close_box}")
            _click_box_center(context, close_box)
            return True

        choice_pos = context.run_recognition("星塔_节点_对话选择_定位选项位置_agent", image)
        if choice_pos and choice_pos.hit and choice_pos.filtered_results:
            _click_box_center(context, list(choice_pos.filtered_results[-1].box))
            return True

        next_line = _ocr_region(
            context,
            image,
            roi=[1100, 650, 180, 70],
            expected=_lang_ocr("next_skip"),
            threshold=0.65,
        )
        if next_line:
            _click_box_center(context, [640, 360, 40, 40])
            return True

        dlg_icon = context.run_recognition("星塔_节点_进入对话_agent", image)
        if dlg_icon and dlg_icon.hit and dlg_icon.best_result:
            _click_box_center(context, dlg_icon.best_result.box)
            return True
        return False

    @staticmethod
    def _is_outside_tower(context: Context, image) -> bool:
        for node in ("星塔_快速战斗按钮_agent", "星塔_进入星塔按钮_agent", "星塔_星塔探索按钮_agent", "通用_主页标记"):
            res = context.run_recognition(node, image)
            if res and res.hit:
                return True
        return False

    @staticmethod
    def _is_settlement_page(context: Context, image) -> bool:
        save_btn = context.run_recognition("星塔_保存记录_agent", image)
        if save_btn and save_btn.hit:
            return True
        decomp = _ocr_region(
            context,
            image,
            roi=[0, 520, 1020, 200],
            expected=_lang_ocr("decomp"),
            threshold=0.55,
        )
        return bool(decomp)

    @staticmethod
    def _click_confirm_if_present(context: Context, image) -> bool:
        tpl = context.run_recognition("星塔_确认_agent", image)
        if tpl and tpl.hit and tpl.best_result:
            _click_box_center(context, tpl.best_result.box)
            return True
        ocr_hits = _ocr_region(
            context,
            image,
            roi=[300, 320, 760, 300],
            expected=_lang_ocr("modal_confirm"),
            threshold=0.58,
        )
        if ocr_hits:
            _click_box_center(context, ocr_hits[0].box)
            return True
        return False

    @staticmethod
    def _find_top_left_exit(context: Context, image) -> list[int] | None:
        detail = context.run_recognition(
            "星塔_背包_点击退出按钮_agent",
            image,
            {
                "星塔_背包_点击退出按钮_agent": {
                    "recognition": {
                        "type": "TemplateMatch",
                        "param": {
                            "template": [
                                "ClimbTower_agent/爬塔_背包返回__34_16_54_49__0_0_138_115.png",
                                "ClimbTower_agent/星塔_商店_返回__50_17_37_38__0_0_137_105.png",
                                "Base/通用_返回按钮_圆形.png",
                                "Base/通用_返回按钮_方形.png",
                            ],
                            "roi": [0, 0, 160, 110],
                            "threshold": 0.72,
                        },
                    }
                }
            },
        )
        if detail and detail.hit and detail.best_result:
            return list(detail.best_result.box)
        return None


@AgentServer.custom_action("u650_loop")
class Universal650LoopAction(CustomAction):
    """早退重开不扣目标局数；完整通关重置单局状态并交由 AscensionLoop 计次."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        context.override_pipeline({U650_SHOP_ABORT_NODE: {"enabled": False}})
        if Universal650State.aborted_this_run:
            logger.info(f"[通用650] 本局为早退重开({Universal650State.abort_reason})，不消耗剩余目标局数，继续下一局！")
            Universal650State.finalize_and_upload_trace(
                outcome="aborted",
                summary={"notes": dict(Universal650State.note_counts)},
            )
            State.reset()
            Universal650State.reset_run()
            Universal650State.clear_checkpoint()
            context.override_pipeline(HOME_NODE_OFF)
            return True

        Universal650State.reset_run()
        Universal650State.clear_checkpoint()
        node_data = context.get_node_data(argv.node_name) or {}
        attach = node_data.get("attach", {})
        if attach.get("record_level", 0) < 0:
            attach["record_level"] = 0
        if attach.get("potential_count", 0) < 0:
            attach["potential_count"] = 0
        context.override_pipeline({argv.node_name: {"attach": attach}})
        return AscensionLoop().run(context, argv)


# ---------------- 7. 完整结算文字日志（全属性通用） ----------------

@AgentServer.custom_action("u650_record_log")
class Universal650RecordLogAction(CustomAction):
    """完整通关结算页读取评级、潜能、全部音符与 6 协奏并追加写入文字日志."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        image = _capture(context)
        if context.tasker.stopping:
            return False

        # 1) 兼容原生爬塔目标判断
        rec_level = RecordScanAction._read_record_level(context, image, LEVEL_NODE)
        pot_parts = RecordScanAction._read_potential_counts(
            context, image, POTENTIAL_LOCATION_NODE, POTENTIAL_RECOGNITION_NODE
        )
        total_pot_count = sum(pot_parts) if pot_parts else UNKNOWN
        attach = (context.get_node_data(LOOP_NODE) or {}).get("attach", {})
        if RecordScanAction._is_options_active(context, LOOP_NODE):
            attach["record_level"] = rec_level
            attach["potential_count"] = total_pot_count
            context.override_pipeline({LOOP_NODE: {"attach": attach}})

        # 2) 切换结算页右侧到「秘纹技能」标签后读取全量音符与协奏
        tab_hits = _ocr_region(
            context,
            image,
            roi=[835, 45, 400, 60],
            expected=_lang_ocr("disc_skills_tab"),
            threshold=0.55,
        )
        if tab_hits:
            _click_box_center(context, tab_hits[0].box)
            time.sleep(0.55)
            skill_img = _capture(context)
            note_counts, concertos_ocr, panel_score = self._read_settlement_notes_and_concertos(context, skill_img)
        else:
            note_counts, concertos_ocr, panel_score = self._read_settlement_notes_and_concertos(context, image)

        settlement_notes_read = bool(note_counts)
        if not note_counts and Universal650State.note_counts:
            note_counts = dict(Universal650State.note_counts)

        Universal650State.completed_runs += 1

        # 3) 按预设码的 3 旅人顺序分组输出潜能
        grouped: dict[str, list] = {}
        for p in State.owned_potentials:
            tn = getattr(p.trekker, "name", "") if p.trekker is not None else ""
            if not tn:
                tn = Universal650State.name_to_trekker.get((p.name or "").strip(), "未分组")
            grouped.setdefault(tn, []).append(p)

        order_map = {tn: i for i, tn in enumerate(Universal650State.trekker_order)}
        pot_lines: list[str] = []
        total_grabs = 0
        for tn in sorted(grouped.keys(), key=lambda x: (order_map.get(x, 99), x)):
            items = grouped[tn]
            cores = [p.name for p in items if p.core]
            normals = sorted([p for p in items if not p.core], key=lambda x: (-x.level, x.name))
            t_grabs = len(cores) + sum(p.level for p in normals)
            total_grabs += t_grabs
            c_str = f"核心({', '.join(cores)})" if cores else "核心(无)"
            n_str = ", ".join(f"{p.name} Lv.{p.level}" for p in normals) if normals else "无"
            pot_lines.append(f"  {tn} ({t_grabs}抓): {c_str} | {n_str}")

        note_parts = [f"{cn}:{note_counts[mid]}" for mid, cn in ALL_MELODY_CN_NAMES if mid in note_counts and note_counts[mid] > 0]
        total_notes = sum(note_counts.values())

        calc_h = _compute_harmonies_from_notes(note_counts) if (note_counts and Universal650State.harmonies_spec) else []
        conc_lines: list[str] = []
        if concertos_ocr and any(lv is not None for _, lv in concertos_ocr):
            ocr_sum = sum(lv for _, lv in concertos_ocr if lv is not None)
            conc_lines.append(f"  实测({ocr_sum}级): " + " | ".join(f"{nm} Lv.{lv if lv is not None else '?'}" for nm, lv in concertos_ocr))
        if calc_h:
            calc_sum = sum(lv for _, lv in calc_h)
            conc_lines.append(f"  底表核对({calc_sum}级): " + " | ".join(f"{nm} Lv.{lv}" for nm, lv in calc_h))
        if not conc_lines:
            conc_lines.append("  (未读取到协奏技能)")

        can_edit = panel_score is None or panel_score >= 5800
        progress = _core_progress(suggest=True)
        if not can_edit:
            conc_lines.append("【改档估算】读取的评分低于 5800，跳过改档建议。")
        if can_edit and progress.missing >= 0:
            conc_lines.append(
                f"【潜能改档估算】目标缺{progress.missing}级，替补及机制卡可转{progress.movable}级，"
                f"转后仍缺{progress.after_edit}级 | 未开卡：{'、'.join(progress.unopened) or '无'}"
            )
            if progress.changes:
                conc_lines.append("  按预设补级 | " + " / ".join(f"{k}{v:+d}" for k, v in progress.changes.items()))
        if (
            can_edit and settlement_notes_read and len(calc_h) == 6
            and all(mid in note_counts for mid in Universal650State.core_note_ids)
        ):
            plan = _plan_note_edit(note_counts)
            changes = " / ".join(f"{MELODY_ID_TO_CN.get(k, k)}{v:+d}" for k, v in plan.changes.items())
            conc_lines.append(
                f"【音符改档估算】按已读库存，协奏总级数 {calc_sum}→{plan.levels}，"
                f"搬运{plan.moved}/15枚 | {changes or '无需调整'}（仅按总级数，非伤害排名）"
            )

        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        lv_str = f"Lv.{rec_level}" if rec_level != UNKNOWN else "Lv.?"
        score_str = f"{panel_score}分" if panel_score is not None else "分数未知"
        discs_str = " / ".join(Universal650State.discovered_discs) if Universal650State.discovered_discs else "未识别"
        entry = "\n".join([
            "=" * 72,
            f"[{ts}] 第 {Universal650State.completed_runs} 条完整纪录 (早退 {Universal650State.aborted_runs} 次) | "
            f"队伍: {'+'.join(Universal650State.trekker_order)} ({Universal650State.element}) | {lv_str} | {score_str} | 总抓 {total_grabs}",
            f"【主秘纹】{discs_str}",
            "【潜能】",
            *pot_lines,
            f"【音符】(共 {total_notes} 枚)",
            "  " + (" | ".join(note_parts) if note_parts else "(未读取)"),
            "【协奏】",
            *conc_lines,
            "=" * 72,
            "",
        ])

        log_path = Path(Universal650State.log_file_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(entry)
        logger.info(f"[通用650] 已保存第 {Universal650State.completed_runs} 条完整文字纪录 -> {log_path}")
        Universal650State.clear_checkpoint()

        pot_summary: dict[str, dict[str, int]] = {}
        for tn, items in grouped.items():
            pot_summary[tn] = {p.name: (1 if p.core else int(p.level)) for p in items if p.name}
        Universal650State.finalize_and_upload_trace(
            outcome="completed",
            summary={
                "record_level": None if rec_level == UNKNOWN else int(rec_level),
                "panel_score": panel_score,
                "total_grabs": total_grabs,
                "potentials": pot_summary,
                "notes": dict(note_counts),
                "concertos_calc": {nm: int(lv) for nm, lv in calc_h},
                "concertos_ocr": {nm: lv for nm, lv in concertos_ocr},
            },
        )
        return True

    @staticmethod
    def _read_settlement_notes_and_concertos(
        context: Context, image
    ) -> tuple[dict[str, int], list[tuple[str, int | None]], int | None]:
        note_counts: dict[str, int] = {}
        concertos_ocr: list[tuple[str, int | None]] = []
        panel_score: int | None = None
        try:
            from custom.climb_tower_neural.note_ocr import normalize_image, read_inventory
            from custom.climb_tower_neural.note_setup_reader import read_settlement

            norm_img = image if image.shape[:2] == (720, 1280) else normalize_image(image)
            inv = read_inventory(context, norm_img, "settlement")
            for k, v in (inv.get("counts") or {}).items():
                if v is not None and 0 <= int(v) <= NOTE_COUNT_LIMIT:
                    note_counts[k] = int(v)

            settle = read_settlement(context, norm_img, concerto_order=None)
            panel_score = settle.get("score")
            if panel_score is None or panel_score < 2000:
                wide_hits = _ocr_region(
                    context,
                    norm_img,
                    roi=[230, 86, 145, 42],
                    expected=[r"\d+"],
                    threshold=0.5,
                    only_rec=False,
                )
                candidates = []
                for h in wide_hits:
                    digits = re.sub(r"\D", "", (h.text or "").replace(",", ""))
                    if digits:
                        candidates.append(int(digits))
                if candidates:
                    best_score = max(candidates)
                    if panel_score is None or best_score > panel_score:
                        panel_score = best_score
            for row in settle.get("actual_concertos") or []:
                nm = (row.get("name") or f"协奏#{row.get('slot', '?')}").strip()
                concertos_ocr.append((nm, row.get("level")))
        except Exception as exc:
            logger.warning(f"[通用650] 结算页音符/协奏读取异常 (将保留已读部分): {exc}")
        return note_counts, concertos_ocr, panel_score


# ---------------- 8. 通用高速选牌（10× +3 保护 + 强化机 5× +2 防雷 + Lv.1~5 备选隔离） ----------------

class Universal650PriorityHandler(AssistantPriorityHandler):
    """通用高速选牌器：单次宽幅 3 卡 OCR + 10 次 +3 保护 + 5 次强化 +2 防雷排序 + 禁抓过滤."""

    def __init__(self, screen, data):
        super().__init__(screen, data)
        self._cached_select_boxes: list[list[int]] | None = getattr(screen, "_u650_cached_select_boxes", None)
        self._prev_roll_sig: tuple[tuple[str, int, int], ...] | None = None

    def wait_for_item_list_gone(self):
        if self.data.params.potential_source in ("drink", "specified_drink", "enhance"):
            return
        for _ in range(16):
            if self.screen.check_item_list_visibility():
                time.sleep(0.25)
                self.screen.screenshot()
                continue
            break

    def initialize_potentials(self):
        if self._cached_select_boxes:
            potential_layouts = self.data.params.potential_layouts[self.data.potential_count]
            potentials = [Potential(potential_layouts[i]) for i in range(self.data.potential_count)]
            hit_x = self._cached_select_boxes[0][0]
            matched = next((i for i, (lo, hi) in enumerate(self.data.x_bounds) if lo <= hit_x <= hi), 0)
            self.data.selected_potential_index = matched
            self._cached_select_boxes = None
            for i, p in enumerate(potentials):
                p.index = i
                p.rarity = self.data.potential_rarities[i]
                if i == matched:
                    p.selected = True
                if p.core:
                    p.old_level = 0
                    p.new_level = 1
            self.data.potentials = potentials
            return
        super().initialize_potentials()

    def _fast_parse_3card_band(self) -> tuple[list[str], list[tuple[int, int]]]:
        names = ["", "", ""]
        levels: list[tuple[int, int]] = [(-1, -1), (-1, -1), (-1, -1)]
        hits = _ocr_region(self.screen.context, self.screen.image, roi=[175, 350, 935, 115], threshold=0.55)
        if not hits:
            return names, levels
        x_bounds = self.data.x_bounds
        sel_idx = self.data.selected_potential_index
        name_chunks: list[list[tuple[int, int, str]]] = [[], [], []]
        level_chunks: list[list[tuple[int, int, str]]] = [[], [], []]
        for hit in hits:
            txt = (hit.text or "").strip()
            if not txt:
                continue
            bx, by, bw, bh = hit.box
            cx, cy = bx + bw / 2.0, by + bh / 2.0
            card_idx = next((i for i, (lo, hi) in enumerate(x_bounds) if lo <= cx <= hi), -1)
            if card_idx < 0 or card_idx >= 3:
                continue
            if self.data.core_potential:
                y_min, y_max = (362.0, 428.0) if card_idx == sel_idx else (398.0, 463.0)
                if y_min <= cy <= y_max:
                    name_chunks[card_idx].append((by, bx, txt))
            else:
                if card_idx == sel_idx:
                    n_lo, n_hi, l_lo, l_hi = 352.0, 394.0, 394.0, 427.0
                else:
                    n_lo, n_hi, l_lo, l_hi = 388.0, 429.0, 429.0, 462.0
                if (
                    n_lo <= cy <= n_hi
                    and not txt.startswith(("等级", "等級", "レベル"))
                    and not re.match(r"^[lL][vV]\.?\s*\d", txt)
                ):
                    name_chunks[card_idx].append((by, bx, txt))
                elif l_lo < cy <= l_hi:
                    level_chunks[card_idx].append((by, bx, txt))
        for i in range(3):
            if name_chunks[i]:
                name_chunks[i].sort(key=lambda t: (t[0], t[1]))
                top_y = name_chunks[i][0][0]
                names[i] = "".join(t[2] for t in name_chunks[i] if t[0] <= top_y + 20).strip()
            if not self.data.core_potential and level_chunks[i]:
                level_chunks[i].sort(key=lambda t: (t[0], t[1]))
                top_lv_y = level_chunks[i][0][0]
                raw_lv = "".join(t[2] for t in level_chunks[i] if t[0] <= top_lv_y + 14)
                digits = re.sub(r"\D", "", re.sub(r"\+\d", "", raw_lv))
                if len(digits) == 1:
                    levels[i] = (0, int(digits[0]))
                elif len(digits) >= 2:
                    levels[i] = (int(digits[0]), int(digits[1]))
        return names, levels

    def read_potentials_info(self):
        self.data.parsed_priority_list = self._parse_priority_raw_list(
            self.data.params.priority_list, State.owned_potentials
        )
        # 国际服(英文多行断词)与韩服(专用 KoreanPotentialInteractor)直接走原生逐卡识别，避免宽幅单行截断
        if (
            Universal650State.lang in ("en", "kr")
            or self.data.potential_count != 3
            or self.screen is None
            or getattr(self.screen, "image", None) is None
        ):
            self._update_names()
            self._update_levels()
            return
        names, levels = self._fast_parse_3card_band()
        if self._prev_roll_sig is not None:
            cur_sig = tuple(
                (names[i], 0 if self.data.core_potential else levels[i][0], 1 if self.data.core_potential else levels[i][1])
                for i in range(3)
            )
            if cur_sig == self._prev_roll_sig and any(names):
                time.sleep(0.25)
                self.screen.screenshot()
                names, levels = self._fast_parse_3card_band()
            self._prev_roll_sig = None

        base_name_rois = self.data.core_potential_name_rois if self.data.core_potential else self.data.general_potential_name_rois
        adj_name_rois = self._get_adjusted_rois(base_name_rois)
        adj_level_rois = None if self.data.core_potential else self._get_adjusted_rois(self.data.general_potential_level_rois)
        max_fast_len = 14 if Universal650State.lang == "jp" else 8
        for i in range(3):
            if 2 <= len(names[i]) <= max_fast_len:
                self.data.potentials[i].name = names[i]
            else:
                self.data.potentials[i].name = self.screen.get_potential_name(adj_name_rois[i])
            if not self.data.core_potential:
                old_lv, new_lv = levels[i]
                span = new_lv - old_lv
                valid_lv = (
                    (old_lv == 0 and 1 <= new_lv <= 3 and self.data.params.potential_source != "enhance")
                    or (1 <= old_lv < new_lv <= 6 and 1 <= span <= 2)
                )
                if valid_lv and old_lv > 0 and self.data.params.potential_source != "enhance":
                    nm = self.data.potentials[i].name
                    if nm and any(AssistantPriorityHandler._match_potential_name(nm, c) for c in Universal650State.all_core_target_names):
                        if State.owned_potentials.find_level(nm, mode="CONTAINS") == 0:
                            valid_lv = False
                if valid_lv:
                    self.data.potentials[i].old_level, self.data.potentials[i].new_level = old_lv, new_lv
                else:
                    self.data.potentials[i].old_level, self.data.potentials[i].new_level = self.screen.get_potential_level(adj_level_rois[i])

    def refresh(self) -> bool:
        self._prev_roll_sig = tuple((p.name, p.old_level, p.new_level) for p in self.data.potentials)
        Universal650State.trace_add(
            "pot_refresh",
            {
                "src": getattr(self.data.params, "potential_source", ""),
                "cnt": int(getattr(self.data, "refresh_count", 0)) + 1,
                "coin": int(getattr(self.data, "current_coin", -1)),
                "offers": [f"{p.name}:{p.old_level}->{p.new_level}" for p in self.data.potentials],
            },
        )
        btn = self.screen.context.run_recognition("星塔_节点_选择潜能_识别刷新按钮_agent", self.screen.image)
        if not (btn and btn.hit and btn.best_result):
            return super().refresh()
        _click_box_center(self.screen.context, btn.best_result.box)
        time.sleep(0.22)
        new_coin = -1
        for _ in range(45):
            if self.screen.context.tasker.stopping:
                return False
            self.screen.screenshot()
            if new_coin < 0:
                coin = self.screen.get_current_coin()
                if 0 <= coin < self.data.current_coin:
                    new_coin = coin
                    time.sleep(0.36)
                    self.screen.screenshot()
            if new_coin >= 0:
                boxes = self.screen.get_select_button()
                if boxes:
                    self._cached_select_boxes = boxes
                    self.data.current_coin = new_coin
                    self.data.refresh_count += 1
                    return True
            time.sleep(0.12)
        return False

    def pick(self, potential) -> bool:
        if potential.selected:
            return True
        ok = self.screen.click_potential(potential.box)
        if ok:
            time.sleep(0.10)
        return ok

    @staticmethod
    def _count_missing_lv6_cores() -> int:
        missing = 0
        for tk, targets in Universal650State.trekker_core_targets.items():
            for cname in targets:
                if (
                    State.owned_potentials.find_level(cname, mode="EXACT", trekker_name=tk) <= 0
                    and State.owned_potentials.find_level(cname, mode="CONTAINS") <= 0
                ):
                    missing += 1
        return missing

    @staticmethod
    def _count_unmaxed_lv6_cores() -> int:
        unmaxed = 0
        for tk, targets in Universal650State.trekker_core_targets.items():
            for cname in targets:
                lv = max(
                    State.owned_potentials.find_level(cname, mode="EXACT", trekker_name=tk),
                    State.owned_potentials.find_level(cname, mode="CONTAINS"),
                )
                if lv < 6:
                    unmaxed += 1
        return unmaxed

    @staticmethod
    def _is_optional_potential(pot_name: str | None) -> bool:
        if not pot_name or not Universal650State.optional_names:
            return False
        return any(
            AssistantPriorityHandler._match_potential_name(pot_name, nm)
            for nm in Universal650State.optional_names
        )

    @staticmethod
    def _current_optional_total_levels() -> int:
        """统计当前全队替补总级数（含 Lv.1+♥ 保机制卡超出 1 级的多余改档级，防重复刷溢出 5 点改档上限）."""
        total = 0
        for p in State.owned_potentials:
            if p.core or p.level <= 0:
                continue
            if Universal650PriorityHandler._is_optional_potential(p.name):
                total += int(p.level)
            elif any(
                AssistantPriorityHandler._match_potential_name(p.name, nm)
                for nm in Universal650State.all_lv1_must_names
            ):
                total += max(0, int(p.level) - 1)
        return total

    def _exceeds_optional_level_cap(self, potential) -> bool:
        """全队替补总等级封顶 6 级（精准对齐 5 点改档上限，超额即拒选继续刷新找核心）；
        仅当全队全部 Lv.6 核心均已满级 Lv.6 后才放开限制。"""
        if (
            self.data.core_potential
            or self.data.params.potential_source == "enhance"
            or not self._is_optional_potential(getattr(potential, "name", ""))
        ):
            return False
        if self._count_unmaxed_lv6_cores() == 0:
            return False
        cap = int(Universal650State.optional_total_level_cap)
        cur_total = self._current_optional_total_levels()
        projected = cur_total + max(0, int(potential.level_span))
        if projected > cap:
            logger.info(
                f"[通用650] 替补总量封顶保护(当前{cur_total}级 + {potential.level_span} = {projected} > {cap}级)："
                f"跳过替补「{potential.name}」继续刷有效核心"
            )
            return True
        return False

    def _should_protect_plus3_quota(self, pot_name: str, potential) -> bool:
        """全局 10 次新潜能 0->3 保护：
        1) 任何 Lv.6 核心未齐前，禁止 Lv.1~5 替补偷吃 0->3 额度；
        2) 若启用了 ♥ 心标 T0/T1 分档，且剩余 +3 额度 <= 未拥有 T0(♥) 核心数时，
           保留最后几个 +3 给 T0(♥) 核心，禁止 T1(无♥) 尾核偷吃 0->3。
        """
        if (
            self.data.core_potential
            or self.data.params.potential_source == "enhance"
            or potential.old_level != 0
            or potential.level_span < 3
        ):
            return False
        plus3_left = max(0, 10 - Universal650State.new_plus3_count)
        if plus3_left <= 0:
            return False
        missing_lv6 = self._count_missing_lv6_cores()
        if missing_lv6 > 0 and any(
            AssistantPriorityHandler._match_potential_name(pot_name, nm) for nm in Universal650State.optional_names
        ):
            logger.info(f"[通用650] +3额度保护(剩{plus3_left}次, 缺{missing_lv6}个Lv.6核心)：拒绝备选「{pot_name}」(0->3)")
            return True
        if (
            missing_lv6 > 0
            and any(
                AssistantPriorityHandler._match_potential_name(pot_name, nm)
                for nm in Universal650State.all_lv1_must_names
            )
        ):
            logger.info(
                f"[通用650] +3额度保护(剩{plus3_left}次, 缺Lv.6核{missing_lv6}张)："
                f"跳过必抓1级机制卡「{pot_name}」(0->3)，把+3留给Lv.6核、等0->1/2再拿"
            )
            return True
        if Universal650State.has_lv6_tier_split and any(
            AssistantPriorityHandler._match_potential_name(pot_name, nm) for nm in Universal650State.t1_core_names
        ):
            missing_t0 = sum(
                1
                for tk, t0s in Universal650State.t0_core_targets.items()
                for c in t0s
                if State.owned_potentials.find_level(c, mode="EXACT", trekker_name=tk) <= 0
                and State.owned_potentials.find_level(c, mode="CONTAINS") <= 0
            )
            if missing_t0 > 0 and plus3_left <= missing_t0:
                logger.info(
                    f"[通用650] +3额度保护(剩{plus3_left}次<=缺T0心标核{missing_t0}张)："
                    f"保留最后+3给♥主核，跳过无心标尾核「{pot_name}」(0->3)"
                )
                return True
        return False

    @staticmethod
    def _should_lock_missing_core_lv1(trekker: str | None, pot_name: str, source: str) -> bool:
        if not trekker or trekker not in Universal650State.trekker_core_targets:
            return False
        targets = Universal650State.trekker_core_targets[trekker]
        if not any(AssistantPriorityHandler._match_potential_name(pot_name, c) for c in targets):
            return False
        # 完整偏主控模式 (M>=7)：regular >= 6 且主控仍有 Lv.6 目标未开时，候选出现该缺核直接放开 0->1（即使 padding==0）
        if (
            Universal650State.hypercarry_full_mode
            and Universal650State.hc_enable_lock_7th
            and trekker == Universal650State.main_trekker
        ):
            hp = _hypercarry_progress()
            if (
                hp.reliable
                and hp.regular >= 6
                and bool(hp.missing_names)
                and any(AssistantPriorityHandler._match_potential_name(pot_name, m) for m in hp.missing_names)
            ):
                logger.info(
                    f"[通用650] 偏主控补位接核：regular={hp.regular}, upgradable={hp.upgradable}, "
                    f"padding={hp.padding}，直接锁定主控缺核「{pot_name}」(0->1)"
                )
                return True
        if Universal650State.shop_visits >= 3:
            return True
        levels = [State.owned_potentials.find_level(c, mode="EXACT", trekker_name=trekker) for c in targets]
        owned_cnt = sum(1 for lv in levels if lv >= 1)
        maxed_cnt = sum(1 for lv in levels if lv >= 6)
        if source == "specified_drink" and trekker == Universal650State.main_trekker and (owned_cnt >= 3 or maxed_cnt >= 2):
            return True
        if Universal650State.shop_visits >= 2 and owned_cnt >= len(targets) - 1:
            if maxed_cnt >= max(1, len(targets) - 2):
                return True
            # 仅给最后一张心标主核开保险。过早收大量 0→1 会损失后续 0→3 机会。
            if Universal650State.has_lv6_tier_split and any(
                AssistantPriorityHandler._match_potential_name(pot_name, name)
                for name in Universal650State.t0_core_targets.get(trekker, [])
            ):
                return True
        return False

    def _is_trekker_restricted_draw(self) -> bool:
        """判断本次潜能抽取是否锁定单一角色（限定援护/限定主控/定向特饮/强化均不可通过刷新切换角色）."""
        src = (getattr(self.data.params, "potential_source", "") or "").lower()
        if src in ("enhance", "specified_drink") or "support" in src or "main" in src:
            return True
        if src == "drink" or getattr(self.data, "level_upped", False):
            return False
        scopes = set(getattr(self.data, "potential_scopes", []) or [])
        if "main" in scopes or "support" in scopes:
            return True
        return False

    def _can_hypercarry_hunt_refresh(self) -> bool:
        """5层前找主控 / 保护援护0->3 共用的单次刷新准入检查."""
        if self.data.core_potential or self._is_trekker_restricted_draw():
            return False
        if int(getattr(self.data, "refresh_count", 0) or 0) != 0:
            return False
        if not self.data.refreshable:
            return False
        ref_cost = int(getattr(self.data, "refresh_cost", -1) or -1)
        cur_coin = int(getattr(self.data, "current_coin", -1) or -1)
        reserved = int(getattr(self.data.params, "reserved_coin", 0) or 0)
        if ref_cost <= 0 or cur_coin < 0:
            return False
        return (cur_coin - ref_cost) >= reserved

    def _is_entry_valid(self, entry: dict, potential) -> bool:
        if any(bad in (potential.name or "") for bad in Universal650State.forbidden_names):
            return False
        if self._exceeds_optional_level_cap(potential):
            return False
        if self._should_protect_plus3_quota(potential.name, potential):
            return False
        if super()._is_entry_valid(entry, potential):
            return True
        if (
            not self.data.core_potential
            and self.data.params.potential_source != "enhance"
            and potential.old_level == 0
            and potential.level_span == 1
            and entry["max_level"] == 1
            and entry["level_span"] >= 2
            and entry["refresh"] == 0
            and self._should_lock_missing_core_lv1(entry.get("trekker"), potential.name, self.data.params.potential_source)
        ):
            logger.info(f"[通用650] 后期/残核保护触发：直接锁定缺失Lv.6核心「{potential.name}」(0->1)")
            return True
        return False

    @staticmethod
    def _enhance_friendly_tier(p) -> int:
        if p.level_span == 1 and p.old_level >= 1:
            if p.old_level == 5:
                return 0
            if p.old_level == 4:
                return 2
        return 1

    @property
    def best_potential(self):
        valid = [p for p in self.data.potentials if p.in_preset]
        if not valid:
            return None
        st = Universal650State
        has_plus2 = st.enhance_plus2_count < 5

        def _heart_tier(p) -> int:
            if not st.has_lv6_tier_split:
                return 0
            tn = p.trekker.name
            is_t0 = any(self._match_potential_name(p.name, nm) for nm in st.t0_core_targets.get(tn, []))
            return 0 if is_t0 else 1

        def _is_main_lv6_target(p) -> bool:
            if p.trekker.name != st.main_trekker:
                return False
            return any(self._match_potential_name(p.name, c) for c in st.trekker_core_targets.get(st.main_trekker, []))

        def _is_any_lv1_must(p) -> bool:
            return any(self._match_potential_name(p.name, c) for c in st.all_lv1_must_names)

        if self.data.params.potential_source == "enhance":
            if st.hypercarry_full_mode:
                hp = _hypercarry_progress()
                if hp.reliable and bool(hp.missing_names) and st.shop_visits < 3:
                    assist_slow_max = st.hc_enable_assist_yield
                    allow_cross_slot = st.hc_enable_cross_span_slot and hp.regular >= 6 and hp.upgradable == 3
                    if allow_cross_slot:
                        def _hc_enh_slot_key(p):
                            is_main_fin = _is_main_lv6_target(p) and p.new_level >= 6
                            is_assist_fin = assist_slow_max and p.trekker.name != st.main_trekker and p.new_level >= 6
                            return (
                                _heart_tier(p),
                                0 if is_main_fin else 1,
                                -p.level_span,
                                0 if _is_main_lv6_target(p) else 1,
                                1 if is_assist_fin else 0,
                                self._enhance_friendly_tier(p) if has_plus2 else (0 if (p.level_span == 1 and p.old_level == 5) else 1),
                                p.rank,
                                p.sub_rank,
                            )
                        chosen = min(valid, key=_hc_enh_slot_key)
                        max_span_all = max(p.level_span for p in valid)
                        if _is_main_lv6_target(chosen) and chosen.new_level >= 6 and chosen.level_span < max_span_all:
                            logger.info(
                                f"[通用650] 偏主控强化跨跨度腾位(3->2)：选「{chosen.name}」({chosen.old_level}->{chosen.new_level})，"
                                f"放弃跨度+{max_span_all}以争取首个补位(regular={hp.regular}, upgradable={hp.upgradable})"
                            )
                        return chosen

                    def _hc_enh_keep_span_key(p):
                        is_main_fin = hp.regular >= 6 and _is_main_lv6_target(p) and p.new_level >= 6
                        is_assist_fin = assist_slow_max and p.trekker.name != st.main_trekker and p.new_level >= 6
                        return (
                            -p.level_span,
                            _heart_tier(p),
                            0 if is_main_fin else 1,
                            0 if _is_main_lv6_target(p) else 1,
                            1 if is_assist_fin else 0,
                            self._enhance_friendly_tier(p) if has_plus2 else (0 if (p.level_span == 1 and p.old_level == 5) else 1),
                            p.rank,
                            p.sub_rank,
                        )
                    return min(valid, key=_hc_enh_keep_span_key)
            elif st.hypercarry_light_mode:
                # 轻度偏主控 (6/2/1)：仅对同档同跨度强化优先主控，不锁援护不牺牲跨度
                return min(
                    valid,
                    key=lambda p: (
                        0 if p.level_span >= 2 else 1,
                        _heart_tier(p),
                        0 if p.trekker.name == st.main_trekker else 1,
                        self._enhance_friendly_tier(p) if has_plus2 else (0 if (p.level_span == 1 and p.old_level == 5) else 1),
                        p.rank,
                        p.sub_rank,
                    ),
                )

            main_count = len(st.trekker_core_targets.get(st.main_trekker, []))
            if st.shop_visits >= 2 and 0 < main_count <= 5 and main_count <= len(st.all_core_target_names) - main_count:
                # 同档先腾出满级槽，再扶持无定向特饮的援护。保留 +2 与心标的优先级。
                def finish_key(p):
                    tn = p.trekker.name
                    secondary = st.has_lv6_tier_split and not any(
                        self._match_potential_name(p.name, name) for name in st.t0_core_targets.get(tn, [])
                    )
                    return (
                        -p.level_span, secondary, p.new_level != 6,
                        self._enhance_friendly_tier(p) if has_plus2 else 1,
                        tn == st.main_trekker, -p.old_level, p.rank, p.sub_rank,
                    )
                return min(valid, key=finish_key)
            return min(
                valid,
                key=lambda p: (
                    0 if p.level_span >= 2 else 1,
                    p.rank,
                    self._enhance_friendly_tier(p) if has_plus2 else (0 if (p.level_span == 1 and p.old_level == 5) else 1),
                    p.sub_rank,
                ),
            )

        # 完整偏主控模式普通/特饮/事件选牌增强（粉卡走原流程）
        hc_hp = _hypercarry_progress() if (st.hypercarry_full_mode and not self.data.core_potential) else None
        hc_active = bool(hc_hp is not None and hc_hp.reliable and bool(hc_hp.missing_names))

        # 3.1.1 先接住补位缺失的主控 Lv.6 目标（regular >= 6，含 padding == 0，优先于旧卡升级、冲顶刷新与替补）
        if hc_active and st.hc_enable_lock_7th and hc_hp.regular >= 6:
            missing_main_hits = [
                p for p in valid
                if p.trekker.name == st.main_trekker
                and p.old_level == 0
                and any(self._match_potential_name(p.name, m) for m in hc_hp.missing_names)
            ]
            if missing_main_hits:
                chosen = min(
                    missing_main_hits,
                    key=lambda p: (_heart_tier(p), -p.level_span, p.rank, p.sub_rank),
                )
                logger.info(
                    f"[通用650] 偏主控优先接住主控缺核「{chosen.name}」({chosen.old_level}->{chosen.new_level}, "
                    f"regular={hc_hp.regular}, upgradable={hc_hp.upgradable}, padding={hc_hp.padding})"
                )
                return chosen

        # 3.1.2 5 层前尽量缩小强化池：shop_visits == 0 且本屏仅剩援护或替补时，最多换角色刷一次
        if hc_active and st.hc_enable_assist_yield and st.shop_visits == 0:
            has_main_or_must1 = any(_is_main_lv6_target(p) or _is_any_lv1_must(p) for p in valid)
            if not has_main_or_must1 and self._can_hypercarry_hunt_refresh():
                logger.info(
                    f"[通用650] 偏主控5层前找主控：本屏仅含援护/替补({[p.name for p in valid]})，"
                    f"金币={self.data.current_coin}, 刷新费={self.data.refresh_cost}，执行单次换角色刷新"
                )
                return None

        # 3.1.3 19 层前主控未开齐：若仅剩援护 0->3，能换角色且尚未刷新时最多让一次（与 3.1.2 共用 1 次上限）
        hc_yield_pre19 = hc_active and st.hc_enable_assist_yield and st.shop_visits < 3
        if hc_yield_pre19:
            def _is_assist_plus3(p) -> bool:
                return p.trekker.name != st.main_trekker and p.old_level == 0 and p.level_span >= 3

            if all(_is_assist_plus3(p) for p in valid):
                if self._can_hypercarry_hunt_refresh():
                    logger.info(
                        f"[通用650] 偏主控+3保护让牌：主控未开齐且仅剩援护0->3({[p.name for p in valid]})，单次刷新换角色"
                    )
                    return None
                logger.info(
                    f"[通用650] 偏主控+3保底接牌：仅剩援护0->3且无法换角色/刷新额度已用，接有效目标「{valid[0].name}」"
                )

        def _sort_key(p):
            # 替补卡优先升级已拥有的同一张（凑单卡 Lv.6 抽满 5 点改档），主力核心保持开新优先
            is_opt = self._is_optional_potential(p.name)
            owned_pref = (0 if p.old_level >= 1 else 1) if is_opt else p.in_owned
            if hc_yield_pre19:
                is_assist_p3 = (p.trekker.name != st.main_trekker and p.old_level == 0 and p.level_span >= 3)
                # 3.1.3 援护 0->1/2、合规旧目标升级优先于援护 0->3（替补仍排在核心之后）
                bucket = 2 if is_opt else (1 if is_assist_p3 else 0)
                # 3.1.4 援护缓满：同档推迟援护 4->6 / 5->6
                assist_max_pen = 1 if (p.trekker.name != st.main_trekker and p.old_level >= 1 and p.new_level >= 6) else 0
                # 3.2 普通主控升级同档同跨度优先完成 3->2 腾位
                main_slot_pref = (
                    0 if (
                        hc_hp.regular >= 6
                        and hc_hp.upgradable == 3
                        and _is_main_lv6_target(p)
                        and p.old_level >= 1
                        and p.new_level >= 6
                    ) else 1
                )
                return (
                    bucket,
                    assist_max_pen,
                    p.rank,
                    owned_pref,
                    -p.level_span,
                    main_slot_pref,
                    self._enhance_friendly_tier(p) if has_plus2 else 1,
                    p.sub_rank,
                )
            return (
                p.rank,
                owned_pref,
                -p.level_span,
                self._enhance_friendly_tier(p) if has_plus2 else 1,
                p.sub_rank,
            )

        best = min(valid, key=_sort_key)
        # 冲大毕业模式：12层前高富局(>=1500币)且 Lv.6 核心尚未集齐时，若场上最优仅为低优+1(如无♥尾核rank=8或替补+1)，主动刷新搏大核
        if (
            Universal650State.god_roll_mode
            and not self.data.core_potential
            and Universal650State.shop_visits <= 1
            and self.data.refreshable
            and int(self.data.current_coin) >= 1500
            and best.old_level >= 1
            and best.level_span == 1
            and best.rank >= 8
            and self._count_missing_lv6_cores() > 1
        ):
            logger.info(
                f"[通用650] 冲顶模式前期高富局(金币{self.data.current_coin})：场上最优仅为低优+1「{best.name}」(rank={best.rank})，触发刷新搏大核"
            )
            return None
        return best

    def choose_fallback_potential(self):
        # 1) 放宽跨度与刷新限制，优先在册 Lv.6 核心 -> 其次 Lv.1~5 备选(按 5>4>3>2>1)
        for relax_cond in (False, True):
            best_p = None
            best_key = None
            entries = self.data.parsed_priority_list if not relax_cond else (self.data.params.priority_list or [])
            for p in self.data.potentials:
                if any(bad in (p.name or "") for bad in Universal650State.forbidden_names):
                    continue
                for idx, entry in enumerate(entries):
                    if relax_cond:
                        pot_f = entry.get("potential")
                        names = pot_f if isinstance(pot_f, list) else ([pot_f] if pot_f else [])
                        no_enh = bool(entry.get("no_enhance", False))
                        max_lv = int(entry.get("max_level", 6))
                        base_p = entry.get("priority") if entry.get("priority") is not None else (idx + 1)
                        no_upg = bool(entry.get("no_upgrade", False))
                        tk_name = entry.get("trekker") or ""
                    else:
                        names = entry["names"]
                        no_enh = entry["no_enhance"]
                        max_lv = entry["max_level"]
                        base_p = entry["priority"] if entry["priority"] is not None else entry["line_rank"]
                        no_upg = entry["no_upgrade"]
                        tk_name = entry["trekker"] or ""
                    sub_rank = self._find_sub_rank(p.name, names)
                    if sub_rank == -1:
                        continue
                    if self.data.params.potential_source == "enhance" and no_enh:
                        continue
                    if p.old_level >= max_lv:
                        continue
                    actual_p = base_p if no_upg else base_p - (max(0, p.level_span) - 1)
                    cap_pen = 1 if self._exceeds_optional_level_cap(p) else 0
                    plus3_pen = 1 if self._should_protect_plus3_quota(p.name, p) else 0
                    opt_split_pen = (0 if p.old_level >= 1 else 1) if self._is_optional_potential(p.name) else 0
                    key = (cap_pen, plus3_pen, actual_p, opt_split_pen, -max(0, p.level_span), sub_rank)
                    if best_key is None or key < best_key:
                        best_key = key
                        best_p = p
                        if tk_name:
                            p.trekker.name = tk_name
                        p.in_preset = True
            if best_p is not None:
                self._used_fallback = True
                logger.info(f"[通用650] 刷新耗尽兜底选中: {best_p.name} ({best_p.old_level}->{best_p.new_level})")
                return best_p

        # 2) 三张都不在预设里：避开禁抓卡，优先已有卡或跨度大者
        self._used_fallback = True
        safe = [p for p in self.data.potentials if not any(bad in (p.name or "") for bad in Universal650State.forbidden_names)]
        if safe:
            owned_safe = [p for p in safe if p.old_level > 0]
            return max(owned_safe or safe, key=lambda p: (p.level_span, p.old_level))
        if Universal650State.hypercarry_full_mode:
            logger.error(
                f"[通用650] 完整偏主控兜底失败：全部候选均命中禁抓名单({[p.name for p in self.data.potentials]})，"
                f"拒绝复活禁抓卡并转入既有异常处理（不自动分解）"
            )
            return None
        return super().choose_fallback_potential()

    def cache_potential_data(self, potential):
        super().cache_potential_data(potential)
        pot_src = getattr(self.data.params, "potential_source", "")
        if pot_src and pot_src not in SHOP_POTENTIAL_SOURCES:
            # 非商店来源的正常选潜能意味着已离开上一间商店进入后续楼层
            Universal650State.confirm_shop_exited()
        if pot_src == "enhance":
            if any(p.level_span >= 2 for p in self.data.potentials):
                Universal650State.enhance_plus2_count += 1
        elif (
            not self.data.core_potential
            and potential is not None
            and potential.old_level == 0
            and potential.level_span >= 3
        ):
            Universal650State.new_plus3_count += 1
        if potential is not None:
            Universal650State.trace_add(
                "pot_pick",
                {
                    "src": getattr(self.data.params, "potential_source", ""),
                    "core": bool(self.data.core_potential),
                    "refreshes": int(getattr(self.data, "refresh_count", 0)),
                    "fb": bool(getattr(self, "_used_fallback", False)),
                    "offers": [f"{p.name}:{p.old_level}->{p.new_level}" for p in self.data.potentials],
                    "pick": f"{potential.name}:{potential.old_level}->{potential.new_level}",
                },
            )
            self._used_fallback = False
        Universal650State.save_checkpoint()


@AgentServer.custom_recognition("u650_choose_potential")
class Universal650ChoosePotentialRecognition(ChoosePotentialRecognition):
    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> CustomRecognition.AnalyzeResult:
        if Universal650State.need_early_abort and not Universal650State.aborted_this_run:
            return CustomRecognition.AnalyzeResult(box=None, detail={})

        # 650 赌输时不会弹奖励提示窗，下一次选潜能就是最早结算节点：立刻读币判负并原地触发早退，绝不白刷或拿牌
        if Universal650State.gamble_650_triggered and not Universal650State.gamble_650_resolved:
            img = getattr(argv, "image", None)
            if img is None:
                img = getattr(context.tasker.controller, "cached_image", None)
            if img is None:
                img = _capture(context)
            coins_now = _read_wallet_coins(context, img) if img is not None else -1
            won, reason = _evaluate_650_from_coins_u650(coins_now, after_popup=True)
            if won is True:
                logger.info(f"[通用650] 选牌界面复核确认 {reason}，继续爬塔！")
            elif won is False:
                logger.info(f"[通用650] 选牌界面复核确认 {reason}，不拿卡直接退出分解")
                if Universal650State.enable_650_abort:
                    Universal650State.need_early_abort = True
                    Universal650State.abort_reason = reason
                    # 原地直接点左上角退出，把「放弃」确认框提前弹出来，省去回到主循环后再二次识别的 2~3 秒
                    try:
                        if hasattr(context.tasker.controller, "post_click"):
                            _click_box_center(context, [46, 20, 36, 36])
                    except Exception:
                        pass
                    return CustomRecognition.AnalyzeResult(box=None, detail={})

        return super().analyze(context, argv)

    @staticmethod
    def _get_params(context: Context, node_name: str):
        params = ChoosePotentialRecognition._get_params(context, node_name)
        if not params.priority_list and Universal650State.generated_priority_list:
            object.__setattr__(params, "priority_list", list(Universal650State.generated_priority_list))
        if params.potential_source == "specified_drink":
            # 定向特饮不可切角色，收尾期卡池极窄，保持 3 次刷新止损防烧穿 20 层经济
            cap = min(int(params.max_refresh_count), Universal650State.max_refresh_specified_drink)
            object.__setattr__(params, "max_refresh_count", cap)
        return params

    @staticmethod
    def _preload_data(interactor, data):
        if data.params.handler != "json":
            return ChoosePotentialRecognition._preload_data(interactor, data)
        data.core_potential = interactor.check_core_potential()
        can_refresh = not data.core_potential and data.params.potential_source != "enhance" and data.params.max_refresh_count > 0
        if can_refresh:
            data.initial_coin = interactor.get_current_coin()
            data.current_coin = data.initial_coin
            data.refresh_cost = interactor.get_refresh_cost()
        else:
            data.initial_coin = data.current_coin = data.refresh_cost = -1
        if data.core_potential:
            data.potential_rarities = ["core", "core", "core"]
            return
        boxes = interactor.get_select_button()
        interactor._u650_cached_select_boxes = boxes
        if boxes:
            bx = boxes[0][0]
            if abs(bx - 214) <= 35 or abs(bx - 902) <= 35:
                data.potential_rarities = ["common", "common", "common"]
                return
            if abs(bx - 386) <= 35 or abs(bx - 730) <= 35:
                data.potential_rarities = ["common", "common"]
                return
            if data.params.potential_source != "enhance":
                data.potential_rarities = ["common", "common", "common"]
                return
            if sum(1 for p in State.owned_potentials if not p.core and p.level < 6) >= 3:
                data.potential_rarities = ["common", "common", "common"]
                return
        data.potential_rarities = interactor.get_potentials_rarity(False)

    @staticmethod
    def _load_handler(interactor, data):
        if data.params.handler == "json":
            return Universal650PriorityHandler(interactor, data)
        return ChoosePotentialRecognition._load_handler(interactor, data)


@AgentServer.custom_recognition("u650_event_recognition")
class Universal650EventRecognition(EventRecognition):
    """通用 650 事件识别器（沿用原生规则匹配、动态自定义规则并记录轻量事件轨迹）."""

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg,
    ) -> CustomRecognition.AnalyzeResult:
        res = super().analyze(context, argv)
        if res and res.box is not None:
            Universal650State.confirm_shop_exited(save=True)
            try:
                attach = (context.get_node_data(argv.node_name) or {}).get("attach", {})
                Universal650State.trace_add(
                    "event",
                    {
                        "q": str(attach.get("last_question", ""))[:40],
                        "c": str(attach.get("last_choice", ""))[:40],
                        "eff": str(attach.get("last_consequence", ""))[:60],
                    },
                )
            except Exception:
                pass
        return res
