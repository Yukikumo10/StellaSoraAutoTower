"""通用预设解码、潜能优先表与区服字典。"""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any


CATALOG_PATH = Path(__file__).resolve().parents[3] / "agent_config" / "tower8_trekker_catalog.json"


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


def lang_ocr(key: str, lang: str | None = None) -> list[str]:
    lg = _normalize_lang(lang)
    table = LANG_OCR.get(lg) or LANG_OCR["cn"]
    return list(table.get(key) or LANG_OCR["cn"].get(key) or [])


def match_melody_in_text(text: str, lang: str | None = None) -> str | None:
    """在事件后果文本中识别音符 ID（先查当前区服，再兜底全 5 区服官方音符名）."""
    if not text:
        return None
    lg = _normalize_lang(lang)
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


def load_trekker_catalog(path: Path | None = None) -> dict[str, Any]:
    global _CATALOG_CACHE
    target = CATALOG_PATH if path is None else path
    if _CATALOG_CACHE is None or target != CATALOG_PATH:
        data = json.loads(target.read_text(encoding="utf-8"))
        if target == CATALOG_PATH:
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
