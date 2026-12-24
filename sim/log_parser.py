"""Reusable, privacy-safe multi-source Tower 8 run log parser.

Supports streaming and structured ingestion across:
1. Python agent logs (`debug/agent/YYYY-MM-DD.log`) with strict unit-test filtering
2. Structured debug trace JSONL (`*_全程调试记录.jsonl` / telemetry JSONL)
3. Settlement record summary logs (`*纪录日志.txt`, Water650 & Universal650 formats)
4. MFAAvalonia UI monitor logs (`logs/log-YYYYMMDD.log`)
5. MaaFramework rotated debug logs (`debug/maafw*.log` and `.log.gz`, line-streaming)
6. Community log directories (`StellaSoraAutoTower-Logs` `.md`/`.txt`/`.json`/`.jsonl`)

All local paths are passed via function arguments or CLI flags (zero hardcoded personal
paths or usernames). Emitted structures are strictly anonymized run metrics.
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Iterator

# ---------------------------------------------------------------------------
# Constants & Regexes
# ---------------------------------------------------------------------------

TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
TS_BRACKET_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:\.\d+)?\]")

COIN_OCR_RE = re.compile(r"OCR节点'星塔_通用_识别当前金币_agent'结果：\[\('([\d,]+)'")
REFRESH_COST_OCR_RE = re.compile(r"OCR节点'星塔_通用_识别刷新花费_agent'结果：(.*)")
ENH_COST_OCR_RE = re.compile(r"OCR节点'星塔_节点_商店_识别强化所需金币_agent'结果：(.*)")
SHOP_TYPE_RE = re.compile(r"商店类型:\s*(\w+)")
SHOP_ITEM_RE = re.compile(
    r"Item\(grid_num=(\d+),\s*internal_name='([^']*)',\s*quantity=(\d+),\s*price=(\d+),"
    r"\s*display_name='([^']*)',\s*bought=(True|False),\s*trekker_specified=(True|False)"
)
BUY_ITEM_RE = re.compile(r"购买(?:协奏音符)?\s+([^\s*]+)\s*\*\s*(\d+)\s*\((\d+)\)")
MELODY_SCAN_RE = re.compile(r"读取到音符数量：(\{[^}]+\})")
JUNK_NOTES_RE = re.compile(r"背包实测杂音符总数:\s*(\d+)")
F12_PASS_RE = re.compile(
    r"12层商店体检通过\s*\|\s*金币=(\d+)\s*\|\s*(?:有效核心|Lv\.6核心)=(\d+)抓\s*\|\s*废卡=(\d+)张\s*\|\s*核心音符=(\d+)枚"
)
POT_RECO_RE = re.compile(r"\[潜能识别\]\s*([^\s|]+)\s*\|\s*(核心潜能|等级\s*(\d+)[→\->]+(\d+))")
POT_PICK_RE = re.compile(r"\[潜能选择\]\s*([^\s|]+)")
EVENT_Q_RE = re.compile(r"\[对话选择\]\s*问题：(.*)")
EVENT_C_RE = re.compile(r"\[对话选择\]\s*后果:\s*(.*)")
GAMBLE_650_ADV_RE = re.compile(r"(\d+)\s*%概率获得\s*650")

# Known synthetic unit-test signatures that must never pollute real-run stats
SYNTHETIC_TEST_MARKERS = (
    "猫眼(Lv6核4",
    "某个禁抓卡",
    "2446币>=1800",
    "断点快照中 event_note_tier=",
    "冷启动续行常规商店阶段校准 -> 第 2 次进店 (金币=2200",
    "19层商店富余刷新(1/1)：金币 2200 - 强化预留 360",
    "19层商店富余刷新(1/1)：金币 2300 - 强化预留 0",
    "12层商店天谴熔断(有效核心进度过低(12<20抓)；金币过少(1250<1600))",
    "12层商店天谴熔断(有效核心进度过低(14<20抓)；金币过少(1250<1600))",
)

# Canonical note name -> internal melody ID mapping (CN/EN/TW/JP/KR common forms)
NOTE_NAME_TO_ID: dict[str, str] = {
    "强攻之音": "melody_of_pummel",
    "強攻之音": "melody_of_pummel",
    "melody_of_pummel": "melody_of_pummel",
    "幸运之音": "melody_of_luck",
    "幸運之音": "melody_of_luck",
    "melody_of_luck": "melody_of_luck",
    "暴发之音": "melody_of_burst",
    "爆發之音": "melody_of_burst",
    "melody_of_burst": "melody_of_burst",
    "体力之音": "melody_of_stamina",
    "體力之音": "melody_of_stamina",
    "melody_of_stamina": "melody_of_stamina",
    "专注之音": "melody_of_focus",
    "專注之音": "melody_of_focus",
    "melody_of_focus": "melody_of_focus",
    "技巧之音": "melody_of_skill",
    "melody_of_skill": "melody_of_skill",
    "绝招之音": "melody_of_ultimate",
    "絕招之音": "melody_of_ultimate",
    "melody_of_ultimate": "melody_of_ultimate",
    "水之音": "melody_of_aqua",
    "melody_of_aqua": "melody_of_aqua",
    "火之音": "melody_of_ignis",
    "melody_of_ignis": "melody_of_ignis",
    "地之音": "melody_of_terra",
    "melody_of_terra": "melody_of_terra",
    "风之音": "melody_of_ventus",
    "風之音": "melody_of_ventus",
    "melody_of_ventus": "melody_of_ventus",
    "光之音": "melody_of_lux",
    "melody_of_lux": "melody_of_lux",
    "暗之音": "melody_of_umbra",
    "melody_of_umbra": "melody_of_umbra",
}

# Built-in canonical question fragments -> Event IDs (derived from CN StarTowerEventAction)
EVENT_QUESTION_MAP: dict[str, tuple[int, ...]] = {
    "想用你的运气获得些好处吗": (101,),
    "想要变强吗": (101,),
    "想要验证一下你的运气吗": (101,),
    "我身上还带着些东西你要吗": (101, 102),
    "你的理性会在此刻做出何种抉择呢": (102,),
    "你还可以变得更强大": (102,),
    "来吧用你的幸运下注吧": (102,),
    "你真正喜欢的声音不是这个吧": (103,),
    "你讨厌这音符吗交给我处理吧": (103,),
    "我在收集音符它也可以用于治疗": (103,),
    "我迷路了得循着声音才知道怎么走": (103,),
    "你愿意付出多少来获得命运的馈赠": (104,),
    "命运已准备好眷顾你你打算如何感谢": (104,),
    "我可以帮你但你得付出一些": (104,),
    "这可是限定商品不过价格嘛": (104,),
    "什么想和我赌一下运气": (105, 106),
    "是时候献上你的财富了": (105,),
    "这就是命运的赌局": (105, 106),
    "这是你理性的决断": (105, 106),
    "是时候献上你的生命了": (106,),
    "你会如何倾听命运的旋律": (107, 108),
    "旋律如何影响着你的命运": (107, 108),
    "要听歌吗来一起听吧": (107, 108),
    "音乐也是治疗的方法": (107, 108),
    "你只是主动迈出了这步而已": (109, 110),
    "只是一个小小的赌局而已": (109, 110),
    "这个盲盒你要买吗": (109, 110),
    "这只是礼尚往来罢了": (109, 110),
    "你好像很饿还是说": (111, 112, 113),
    "所以你想用生命力交换些什么吗": (111,),
    "你想用生命力交换些什么吗": (112, 113),
    "生命力也可以成为筹码哦": (111, 112, 113),
    "需要额外的治疗吗还是说": (111, 112, 113),
    "你觉得熬到几点算熬夜": (114,),
    "你觉得如何才算是志存高远": (114,),
    "做以下哪件事有利于身体健康": (114,),
    "所谓的忠于欲望啊你认为是": (114,),
    "吃哪种食物更有利于身体健康": (115,),
    "猜猜看我更喜欢和哪种旅人搭话": (115,),
    "猜猜看星塔最喜欢哪个数字": (115,),
    "猜猜看我更欣赏哪种旅人": (115,),
    "以下哪件事要少做才有利于身体健康": (116,),
    "考考你一个八度里共有几个音": (116,),
    "考考你一个立方体有几个面": (116,),
    "考考你二的十次方是多少": (116,),
    "你也想踏入命运的镜中是吗": (117, 118, 119, 124, 125),
    "命运的赌局为你而点灯了": (117, 118, 119, 124, 125),
    "想玩玩看吗这个神奇的游戏机": (117, 118, 119, 124, 125),
    "这是不知道会发生什么的药剂想试试吗": (117, 118, 119, 124, 125),
    "听完这段音乐你可能会有意外的收获": (120,),
    "这是我带出来的商品你要买一些吗": (120,),
    "想与命运做个交易还是接受我的施舍": (120, 121, 122),
    "想和命运来场谈判还是主动寻求我的好意": (120, 121, 122),
    "服下这个药剂你会有一些惊喜的": (121,),
    "这些都是我带的好东西你要买一些吗": (121,),
    "我好不容易带出来的高档货要买一些吗": (122,),
    "贴上这个膏药你会大有不同": (122,),
    "你想要疗伤还是交易": (123,),
    "你的生命也可以作为筹码": (123,),
    "其实你也可以被当做商品出售哦": (123,),
    "献上一点恰到好处的生命的话你就可以": (123,),
    "你们追寻着同样的命运": (126, 127, 128),
    "命运将你们联系在一起": (126, 127, 128),
    "攀登星塔的路上别忘了相互扶持的同伴": (126, 127, 128),
    "有朋友真好": (126, 127, 128),
}


# ---------------------------------------------------------------------------
# Data Structures (Strictly Anonymized)
# ---------------------------------------------------------------------------

@dataclass
class ShopItemRecord:
    grid_num: int
    internal_name: str
    quantity: int
    price: int
    base_price: int
    discount_pct: int  # 100, 80, or 50
    slot_type: str  # drink_general | drink_main_spec | note_pack_5 | note_pack_15
    trekker_specified: bool = False


@dataclass
class ShopVisitRecord:
    visit: int  # 1=F5, 2=F12, 3=F19, 4=F20
    shop_type: str  # regular | final
    enter_ts: str = ""
    exit_ts: str = ""
    duration_sec: float | None = None
    skipped_for_abort: bool = False
    enter_coin: int | None = None
    exit_coin: int | None = None
    notes_map: dict[str, int] = field(default_factory=dict)
    junk_notes: int | None = None
    drinks_bought: int = 0
    notes_bought: int = 0
    spend_coins: int = 0
    refreshes: int = 0
    refresh_costs: list[int] = field(default_factory=list)
    enhances: int = 0
    enhance_costs: list[int] = field(default_factory=list)
    pages: list[list[ShopItemRecord]] = field(default_factory=list)


@dataclass
class EventRecord:
    event_id: int | None
    stage_index: int  # 0=Stage1 (pre-F5), 1=Stage2 (F5-F12), 2=Stage3 (F12-F19), 3=Stage4 (post-F19)
    is_first_event: bool = False
    ts: str = ""
    advertised_650_pct: int | None = None
    coin_delta_est: int = 0
    note_delta_est: int = 0
    has_random_coin_outcome: bool = False


@dataclass
class PotentialMetrics:
    total_picks: int = 0
    total_refreshes: int = 0
    refresh_switches: int = 0
    refresh_switch_trials: int = 0
    spec_drink_refresh_switches: int = 0
    spec_drink_refresh_trials: int = 0
    # Card-level new spans
    new_spans_before_cap: dict[int, int] = field(default_factory=lambda: {1: 0, 2: 0, 3: 0})
    new_spans_after_cap: dict[int, int] = field(default_factory=lambda: {1: 0, 2: 0, 3: 0})
    # Screen-level max new span
    screen_max_before_cap: dict[int, int] = field(default_factory=lambda: {1: 0, 2: 0, 3: 0})
    screen_max_after_cap: dict[int, int] = field(default_factory=lambda: {1: 0, 2: 0, 3: 0})
    upgrade_spans: dict[int, int] = field(default_factory=lambda: {1: 0, 2: 0})
    enhance_total: int = 0
    enhance_plus2_count: int = 0
    # Per-enhance-index (1-based) hazard outcomes while plus2 < 5 & any candidate old <= 4: list of (idx, is_plus2)
    enhance_hazard_trials: list[list[int]] = field(default_factory=list)
    # Optional Rare (1) vs Normal (2) unowned offer counts (when rarity map provided)
    unowned_rare_offers: int = 0
    unowned_normal_offers: int = 0
    early_unowned_rare_offers: int = 0
    early_unowned_normal_offers: int = 0
    picked_new_plus3: int = 0


@dataclass
class ParsedRun:
    run_id: str
    sources: list[str] = field(default_factory=list)
    script_type: str = "unknown"  # water650 | universal650 | community | unknown
    start_ts: str = ""
    end_ts: str = ""
    duration_sec: float | None = None
    outcome: str = "unknown"  # completed | abort_650 | abort_f5_no650 | abort_12f | abort_19f | abort_other | unknown
    gamble_650_triggered: bool = False
    gamble_650_won: bool | None = None
    gamble_650_adv_pct: int | None = None
    gamble_650_coins_before: int | None = None
    gamble_650_coins_after: int | None = None
    f12_status: str | None = None  # passed | aborted | None
    f12_coins: int | None = None
    f12_core_notes: int | None = None
    f12_core_grabs: int | None = None
    f12_junk_cards: int | None = None
    shop_visits: list[ShopVisitRecord] = field(default_factory=list)
    events: list[EventRecord] = field(default_factory=list)
    potential_metrics: PotentialMetrics = field(default_factory=PotentialMetrics)
    # Settlement metrics (for completed runs)
    record_level: int | None = None
    panel_score_raw: int | None = None
    score_reconciled: int | None = None
    total_grabs: int | None = None
    total_notes: int | None = None
    harmony_level_sum: int | None = None
    notes_by_id: dict[str, int] = field(default_factory=dict)
    # Stage-1 first combat coin (for direct scratch card check)
    f1_coin_observed: int | None = None
    inter_shop_pot_refreshes: dict[int, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _parse_ts(ts: str) -> datetime | None:
    if not ts:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(ts[:19], fmt)
        except ValueError:
            continue
    return None


def _seconds_between(ts_start: str, ts_end: str) -> float | None:
    t0 = _parse_ts(ts_start)
    t1 = _parse_ts(ts_end)
    if t0 is None or t1 is None:
        return None
    delta = (t1 - t0).total_seconds()
    if delta < 0 and delta > -86400:
        delta += 86400
    return delta if delta >= 0 else None


def _is_synthetic_line(line: str) -> bool:
    return any(marker in line for marker in SYNTHETIC_TEST_MARKERS)


def normalize_shop_price(internal_name: str, quantity: int, raw_price: int) -> tuple[int, int, int]:
    """Repair OCR-glued strikethrough prices (e.g. 9072->72, 200160->160, 400320->320).

    Returns (repaired_price, base_price, discount_pct).
    """
    if internal_name == "potential_drink":
        base = 200
        valid = {100: 50, 160: 80, 200: 100}
        glued = {200100: 100, 200160: 160, 20160: 160, 20100: 100}
    elif quantity >= 15:
        base = 400
        valid = {200: 50, 320: 80, 400: 100}
        glued = {400200: 200, 400320: 320, 40320: 320, 40200: 200}
    else:
        base = 90
        valid = {45: 50, 72: 80, 90: 100}
        glued = {9045: 45, 9072: 72, 972: 72, 945: 45}

    price = glued.get(raw_price, raw_price)
    if price in valid:
        return price, base, valid[price]
    # Closest valid price fallback if OCR dropped a digit
    best = min(valid.keys(), key=lambda p: abs(p - price))
    return price, base, valid[best]


def load_potential_to_trekker_map(catalog_path: Path | None = None) -> dict[str, str]:
    """Load potential-name -> trekker-name lookup from repo `tower8_trekker_catalog.json`."""
    candidates: list[Path] = []
    if catalog_path is not None:
        candidates.append(Path(catalog_path))
    repo_default = Path(__file__).resolve().parents[1] / "files" / "agent" / "agent_config" / "tower8_trekker_catalog.json"
    candidates.append(repo_default)

    pot_to_tk: dict[str, str] = {}
    for path in candidates:
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        for tid, tk in (data.get("trekkers") or {}).items():
            tk_name = str(tk.get("name") or tid)
            for field_name in ("master_cores", "assist_cores", "master_normals", "assist_normals"):
                for item in tk.get(field_name) or []:
                    if isinstance(item, str) and item:
                        pot_to_tk[item] = tk_name
                    elif isinstance(item, dict):
                        nm = item.get("name") or item.get("cn")
                        if nm:
                            pot_to_tk[str(nm)] = tk_name
            for lang_data in (tk.get("i18n") or {}).values():
                if isinstance(lang_data, dict):
                    for field_name in ("master_cores", "assist_cores", "master_normals", "assist_normals"):
                        for nm in lang_data.get(field_name) or []:
                            if isinstance(nm, str) and nm:
                                pot_to_tk[nm] = tk_name
        if pot_to_tk:
            break
    return pot_to_tk


def load_potential_rarity_map(
    cn_archive_path: Path | None = None,
    catalog_path: Path | None = None,
) -> dict[str, int]:
    """Optionally load CN regular-potential rarity (1=Rare, 2=Normal) from unpacked archive.

    Returns `{}` if `cn_archive_path` is omitted or missing. When `bin/CharPotential.json`
    is present, restricts to regular potential pools (`MasterNormalPotentialIds`,
    `AssistNormalPotentialIds`, `CommonPotentialIds`) so Pink Cores never pollute the map.
    Stores both `"{trekker}::{potential}"` (disambiguating shared names) and unambiguous
    flat `"{potential}"` keys.
    """
    if cn_archive_path is None:
        return {}
    root = Path(cn_archive_path)
    item_bin = root / "bin" / "Item.json"
    item_lang = root / "language" / "zh_CN" / "Item.json"
    if not (item_bin.exists() and item_lang.exists()):
        return {}
    try:
        items = json.loads(item_bin.read_text(encoding="utf-8"))
        lang = json.loads(item_lang.read_text(encoding="utf-8"))
    except Exception:
        return {}

    # Optional cid -> trekker_name lookup for composite keys
    cid_to_tk: dict[str, str] = {}
    cat_candidates: list[Path] = []
    if catalog_path is not None:
        cat_candidates.append(Path(catalog_path))
    cat_candidates.append(
        Path(__file__).resolve().parents[1] / "files" / "agent" / "agent_config" / "tower8_trekker_catalog.json"
    )
    for cpath in cat_candidates:
        if not cpath.exists():
            continue
        try:
            cat_data = json.loads(cpath.read_text(encoding="utf-8"))
            for tid, tk in (cat_data.get("trekkers") or {}).items():
                nm = str(tk.get("name") or "")
                if nm:
                    cid_to_tk[str(tid)] = nm
            if cid_to_tk:
                break
        except Exception:
            continue

    out: dict[str, int] = {}
    flat_seen: dict[str, int] = {}
    ambiguous: set[str] = set()

    cp_path = root / "bin" / "CharPotential.json"
    if cp_path.exists():
        try:
            cp = json.loads(cp_path.read_text(encoding="utf-8"))
        except Exception:
            cp = None
        if isinstance(cp, dict):
            for cid, row in cp.items():
                if not isinstance(row, dict):
                    continue
                tk_name = cid_to_tk.get(str(cid), "")
                for field_name in (
                    "MasterNormalPotentialIds",
                    "AssistNormalPotentialIds",
                    "CommonPotentialIds",
                ):
                    for pid in row.get(field_name) or []:
                        it = items.get(str(pid))
                        nm = lang.get(f"Item.{pid}.1")
                        if not isinstance(it, dict) or not nm:
                            continue
                        r = it.get("Rarity")
                        if r not in (1, 2):
                            continue
                        r_int = int(r)
                        nm_s = str(nm)
                        if tk_name:
                            out[f"{tk_name}::{nm_s}"] = r_int
                        if nm_s in flat_seen and flat_seen[nm_s] != r_int:
                            ambiguous.add(nm_s)
                        else:
                            flat_seen[nm_s] = r_int
            for nm_s, r_int in flat_seen.items():
                if nm_s not in ambiguous:
                    out[nm_s] = r_int
            return out

    # Fallback when only Item.json + zh_CN/Item.json exist
    for iid, row in items.items():
        if not isinstance(row, dict):
            continue
        r = row.get("Rarity")
        if r not in (1, 2):
            continue
        nm = lang.get(f"Item.{iid}.1")
        if nm:
            nm_s = str(nm)
            r_int = int(r)
            if nm_s in flat_seen and flat_seen[nm_s] != r_int:
                ambiguous.add(nm_s)
            else:
                flat_seen[nm_s] = r_int
    for nm_s, r_int in flat_seen.items():
        if nm_s not in ambiguous:
            out[nm_s] = r_int
    return out


def _lookup_potential_rarity(
    pot_to_rarity: dict[str, int],
    pot_name: str,
    trekker_name: str = "",
) -> int | None:
    if not pot_to_rarity or not pot_name:
        return None
    if trekker_name:
        r = pot_to_rarity.get(f"{trekker_name}::{pot_name}")
        if r in (1, 2):
            return r
    r = pot_to_rarity.get(pot_name)
    return r if r in (1, 2) else None


def classify_event_id(question: str, consequence: str) -> int | None:
    """Classify a Tower 8 event encounter into official CN EventId (101..128)."""
    q = re.sub(r"[\s…\.。！!？?，,、：:]+", "", question or "")
    c = (consequence or "").strip()

    # Unmistakable consequence signatures first
    if "650" in c or ("200" in c and "失去100" in c):
        return 105
    if "消耗5个随机音符" in c or ("获得150" in c and "音符" in c):
        return 103
    if "消耗10个随机音符" in c:
        return 104
    if "消耗200" in c and "稀有潜能" in c:
        if any(k in q for k in ("感谢", "付出", "限定商品", "我可以帮你")):
            return 104
        if any(k in q for k in ("理性", "更强大", "下注", "还带着些东西")):
            return 102
        return 104
    if "消耗140" in c or "消耗90" in c:
        return 108
    if ("消耗50" in c or "50%概率恢复30%生命" in c) and "5个随机音符" in c:
        return 120
    if ("50%概率恢复30%生命" in c or "消耗180" in c) and "1个随机稀有潜能" in c:
        return 122
    if "50%概率恢复30%生命" in c and "1个随机潜能" in c:
        return 121
    if "消耗100" in c and "1个随机潜能" in c and "普通" not in c:
        return 121
    if "消耗100" in c and "普通潜能" in c:
        return 101
    if "消耗120" in c and "援护潜能" in c:
        return 102
    if "消耗160" in c and "主控潜能" in c:
        return 102
    if "50%获得100" in c or ("消耗120" in c and "随机潜能" in c and any(k in q for k in ("盲盒", "赌局", "礼尚往来", "迈出"))):
        return 109
    if "50%获得120" in c or ("消耗160" in c and "稀有潜能" in c):
        return 110
    if "消耗20%最大生命" in c or "消耗40%最大生命" in c:
        return 106
    if "消耗30%最大生命" in c or ("消耗50" in c and "恢复20%生命" in c):
        return 123
    if "消耗50%生命" in c and "稀有潜能" in c:
        return 113
    if "消耗20%生命" in c and "普通潜能" in c:
        return 111
    if "消耗30%生命" in c and "随机潜能" in c:
        return 112
    if "10个随机音符" in c and "正确回答" in c:
        return 114
    if "1个随机潜能" in c and "正确回答" in c:
        return 115
    if "1个随机稀有潜能" in c and "正确回答" in c:
        return 116
    if "生命值或潜能发生随机变化" in c:
        return 118
    if "或潜能发生随机变化" in c:
        return 119
    if "或生命值发生随机变化" in c:
        return 117
    if "33%获得1个潜能" in c:
        return 124
    if "33%获得1个普通潜能" in c or "33%获得1个稀有潜能" in c:
        return 125
    if "随机援护角色的普通潜能" in c:
        return 126
    if "随机援护角色潜能" in c:
        return 127
    if "随机援护角色的稀有潜能" in c:
        return 128
    if re.search(r"获得5个.*(之音|随机音符)", c):
        if any(k in q for k in ("追寻", "联系在一起", "扶持", "有朋友")):
            return 127
        return 107

    # Fallback to canonical question lookup
    if q in EVENT_QUESTION_MAP:
        eids = EVENT_QUESTION_MAP[q]
        if len(eids) == 1:
            return eids[0]
        if "获得30" in c:
            for cand in (103, 108, 105, 101, 102, 104, 106, 117, 118, 119, 124, 125, 128):
                if cand in eids:
                    return cand
        return eids[0]
    for k, eids in EVENT_QUESTION_MAP.items():
        if len(q) >= 5 and (q in k or k in q):
            return eids[0]
    return None


def _estimate_event_deltas(consequence: str) -> tuple[int, int, bool]:
    """Return (deterministic_coin_delta, expected_note_delta, has_random_coin_outcome)."""
    c = consequence or ""
    if "650" in c:
        return 0, 0, False  # Tracked explicitly via gamble_650
    if "消耗5个随机音符" in c and "150" in c:
        return 150, -5, False
    if "消耗10个随机音符" in c:
        return 0, -10, False
    if "发生随机变化" in c or "50%获得100" in c or "50%获得120" in c:
        return 0, 0, True
    if "50%概率恢复30%生命" in c and "5个随机音符" in c:
        return 0, 2, False  # EV = 2.5
    if "正确回答" in c and "10个随机音符" in c:
        return 0, 10, False
    coin_d = 0
    note_d = 0
    m_spend = re.search(r"消耗(\d+)[^%个枚]*[，,]获得", c)
    if m_spend:
        coin_d -= int(m_spend.group(1))
    elif re.search(r"^获得30(?!\d)", c):
        coin_d += 30
    m_note_add = re.search(r"获得(\d+)个(?:随机音符|[^\s，,]*之音)", c)
    if m_note_add:
        note_d += int(m_note_add.group(1))
    return coin_d, note_d, False


def compute_reconciled_score(
    raw_score: int | None,
    record_level: int | None,
    notes_by_id: dict[str, int],
    total_notes: int | None,
    harmony_level_sum: int | None,
    regular_pot_levels: int | None,
    core_count: int | None,
) -> int | None:
    """Reconcile OCR settlement score against exact StarTowerBuildRank formula.

    Formula: sum(min(99, n)) * 15 + harmony_lv_sum * 120 + regular_pot_lvs * 60 + cores * 180.
    Fixes common OCR leading-digit drops (e.g. 10050 -> 50, 8895 -> 3895).
    """
    calc: int | None = None
    if harmony_level_sum is not None and regular_pot_levels is not None and core_count is not None:
        if notes_by_id:
            n_capped = sum(min(99, int(v)) for v in notes_by_id.values())
        elif total_notes is not None:
            n_capped = int(total_notes)
        else:
            n_capped = None
        if n_capped is not None:
            calc = n_capped * 15 + int(harmony_level_sum) * 120 + int(regular_pot_levels) * 60 + int(core_count) * 180

    if raw_score is None:
        return calc
    if calc is None:
        return raw_score
    # If OCR dropped leading digits (e.g. <5000 when calc >= 7500) or differs from exact formula
    # while record_level agrees with calc (Lv.31 >= 9000, Lv.30 in [8680, 9000), Lv.34 >= 9990):
    if raw_score < 5000 and calc >= 6500:
        return calc
    if abs(raw_score - calc) > 120:
        # Check whether raw_score is off by a digit-substitution like 8->3 (-5000) or 10050->50
        if (calc - raw_score) in (5000, 10000) or raw_score < 5800 <= calc:
            return calc
        # If raw_score is plausible (>=7000) and close to record_level expectation, keep raw_score
        # unless record_level contradicts raw_score and supports calc
        if record_level is not None:
            expected_min = 9000 if record_level >= 31 else (7080 if record_level >= 25 else 5000)
            if raw_score < expected_min <= calc:
                return calc
    return raw_score


# ---------------------------------------------------------------------------
# 1. Agent Log Parser (`debug/agent/YYYY-MM-DD.log`)
# ---------------------------------------------------------------------------

def _iter_real_agent_clusters(lines: list[str]) -> Iterator[tuple[int, int]]:
    """Yield (start_idx, end_idx) spans containing real in-game I/O recognition activity."""
    real_io_idx = [
        i
        for i, ln in enumerate(lines)
        if not _is_synthetic_line(ln)
        and (
            "custom.interactor_template" in ln
            or "climb_tower_shop.interactor" in ln
            or "climb_tower_melody_scan" in ln
            or "climb_tower_potential.interactor" in ln
        )
    ]
    if not real_io_idx:
        return
    start = real_io_idx[0]
    prev = real_io_idx[0]
    for idx in real_io_idx[1:]:
        if idx - prev > 120:
            yield max(0, start - 25), min(len(lines) - 1, prev + 35)
            start = idx
        prev = idx
    yield max(0, start - 25), min(len(lines) - 1, prev + 35)


def parse_agent_logs(
    paths: Iterable[Path],
    pot_to_trekker: dict[str, str] | None = None,
    pot_to_rarity: dict[str, int] | None = None,
) -> list[ParsedRun]:
    """Parse real Tower 8 runs from Python agent log files (`debug/agent/*.log`)."""
    pot_to_tk = pot_to_trekker or {}
    pot_to_rar = pot_to_rarity or {}
    runs: list[ParsedRun] = []
    run_counter = 0

    for fp in sorted(Path(p) for p in paths):
        if not fp.exists():
            continue
        lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
        clusters = list(_iter_real_agent_clusters(lines))
        if not clusters:
            continue

        cur: ParsedRun | None = None
        io_count = 0
        in_shop = False
        cur_shop: ShopVisitRecord | None = None
        last_coin: int | None = None
        last_event_q: str | None = None
        last_shop_enter_coin_locked = False
        pending_shop_refresh_coin: int | None = None
        pending_initial_enh_cost: int | None = None
        # Potential tracking per draw
        cur_screen_cards: list[tuple[str, int, int, bool]] = []
        prev_roll_tk: str | None = None
        refresh_pending = False
        cur_draw_is_spec_drink = False
        cur_draw_is_enhance = False
        last_buy_was_spec_drink = False
        last_grid_spec_map: dict[int, bool] = {}
        owned_regular_names: set[str] = set()
        pending_event_pool_filter: str | None = None

        def _close_shop(exit_ts: str | None = None) -> None:
            nonlocal in_shop, cur_shop
            if cur_shop is not None:
                if exit_ts:
                    cur_shop.exit_ts = exit_ts
                if not cur_shop.skipped_for_abort and cur_shop.enter_ts and cur_shop.exit_ts:
                    d = _seconds_between(cur_shop.enter_ts, cur_shop.exit_ts)
                    if d is not None and 2.0 <= d <= 300.0:
                        cur_shop.duration_sec = round(d, 2)
            in_shop = False
            cur_shop = None

        def _flush_run() -> None:
            nonlocal cur, io_count
            if cur is not None:
                _close_shop()
                if io_count >= 2:
                    dur = _seconds_between(cur.start_ts, cur.end_ts)
                    if dur is not None and 5.0 <= dur <= 1800.0:
                        cur.duration_sec = round(dur, 2)
                    runs.append(cur)
            cur = None
            io_count = 0

        def _start_run(ts: str, script: str) -> None:
            nonlocal cur, io_count, run_counter, last_coin, last_event_q, cur_screen_cards, prev_roll_tk
            nonlocal refresh_pending, cur_draw_is_spec_drink, cur_draw_is_enhance, last_grid_spec_map
            nonlocal pending_shop_refresh_coin, pending_initial_enh_cost
            nonlocal owned_regular_names, pending_event_pool_filter
            _flush_run()
            run_counter += 1
            cur = ParsedRun(
                run_id=f"agent_{run_counter:04d}",
                sources=["agent_log"],
                script_type=script,
                start_ts=ts,
                end_ts=ts,
            )
            io_count = 0
            last_coin = None
            last_event_q = None
            cur_screen_cards = []
            prev_roll_tk = None
            refresh_pending = False
            cur_draw_is_spec_drink = False
            cur_draw_is_enhance = False
            last_grid_spec_map = {}
            pending_shop_refresh_coin = None
            pending_initial_enh_cost = None
            owned_regular_names = set()
            pending_event_pool_filter = None

        def _commit_screen_stats(picked_name: str | None) -> None:
            nonlocal cur_screen_cards, prev_roll_tk
            if cur is None or not cur_screen_cards:
                cur_screen_cards = []
                return
            pm = cur.potential_metrics
            is_core = any(ic for _, _, _, ic in cur_screen_cards)
            non_core_cards = [(nm, ol, nl) for nm, ol, nl, ic in cur_screen_cards if not ic]
            # Enhance machine ONLY offers already-owned upgrades (ol >= 1) while inside a shop
            if cur_draw_is_enhance and in_shop and non_core_cards and all(ol >= 1 for _, ol, _ in non_core_cards):
                pm.enhance_total += 1
                has_room = any(ol <= 4 for _, ol, _ in non_core_cards)
                is_p2 = any((nl - ol) >= 2 for _, ol, nl in non_core_cards)
                if pm.enhance_plus2_count < 5 and has_room:
                    pm.enhance_hazard_trials.append([pm.enhance_total, 1 if is_p2 else 0])
                if is_p2:
                    pm.enhance_plus2_count += 1
                cur_screen_cards = []
                prev_roll_tk = None
                return
            if is_core:
                cur_screen_cards = []
                prev_roll_tk = None
                return

            tks = [pot_to_tk.get(nm, "") for nm, _, _, _ in cur_screen_cards if pot_to_tk.get(nm, "")]
            cur_tk = Counter(tks).most_common(1)[0][0] if tks else ""
            if refresh_pending and prev_roll_tk and cur_tk:
                if cur_draw_is_spec_drink:
                    pm.spec_drink_refresh_trials += 1
                    if cur_tk != prev_roll_tk:
                        pm.spec_drink_refresh_switches += 1
                else:
                    pm.refresh_switch_trials += 1
                    if cur_tk != prev_roll_tk:
                        pm.refresh_switches += 1
            if cur_tk:
                prev_roll_tk = cur_tk

            new_spans: list[int] = []
            for nm, ol, _nl, ic in cur_screen_cards:
                if not ic and ol > 0:
                    owned_regular_names.add(nm)
            is_early_unowned = len(owned_regular_names) <= 2
            tally_rarity = bool(pot_to_rar) and (in_shop or pending_event_pool_filter is None)
            for nm, ol, nl, ic in cur_screen_cards:
                if ic:
                    continue
                span = nl - ol
                if ol == 0 and span in (1, 2, 3):
                    new_spans.append(span)
                    bucket = pm.new_spans_before_cap if pm.picked_new_plus3 < 10 else pm.new_spans_after_cap
                    bucket[span] = bucket.get(span, 0) + 1
                    if tally_rarity:
                        rar = _lookup_potential_rarity(pot_to_rar, nm, cur_tk)
                        if rar == 1:
                            pm.unowned_rare_offers += 1
                            if is_early_unowned:
                                pm.early_unowned_rare_offers += 1
                        elif rar == 2:
                            pm.unowned_normal_offers += 1
                            if is_early_unowned:
                                pm.early_unowned_normal_offers += 1
                elif ol > 0 and span in (1, 2):
                    pm.upgrade_spans[span] = pm.upgrade_spans.get(span, 0) + 1

            if new_spans:
                mx = max(new_spans)
                sbucket = pm.screen_max_before_cap if pm.picked_new_plus3 < 10 else pm.screen_max_after_cap
                sbucket[mx] = sbucket.get(mx, 0) + 1

            if picked_name is not None:
                pm.total_picks += 1
                owned_regular_names.add(picked_name)
                for nm, ol, nl, ic in cur_screen_cards:
                    if not ic and nm == picked_name and ol == 0 and (nl - ol) == 3:
                        pm.picked_new_plus3 += 1
                        break
            cur_screen_cards = []

        prev_dt: datetime | None = None
        for a, b in clusters:
            for idx in range(a, b + 1):
                ln = lines[idx]
                if _is_synthetic_line(ln):
                    continue
                m_ts = TS_RE.match(ln)
                if not m_ts:
                    continue
                ts = m_ts.group(1)
                dt = _parse_ts(ts)
                if dt is None:
                    continue

                if prev_dt is not None and (dt - prev_dt).total_seconds() > 240:
                    _flush_run()
                prev_dt = dt

                script_tag = (
                    "universal650"
                    if ("universal_650_script" in ln or "[通用650]" in ln or "[自动毕业爬塔]" in ln)
                    else ("water650" if ("water_650_script" in ln or "[水队650]" in ln) else "")
                )

                if cur is None:
                    if any(k in ln for k in ("初始化完成", "已确认位于目标队伍", "OCR节点", "[对话选择]")):
                        _start_run(ts, script_tag or "unknown")
                    else:
                        continue
                else:
                    if script_tag and cur.script_type == "unknown":
                        cur.script_type = script_tag
                    if ("已确认位于目标队伍" in ln or "初始化完成" in ln) and io_count >= 3:
                        _start_run(ts, script_tag or cur.script_type)

                cur.end_ts = ts
                if (
                    "custom.interactor_template" in ln
                    or "climb_tower_shop.interactor" in ln
                    or "climb_tower_melody_scan" in ln
                ):
                    io_count += 1

                # Detect shop exit when non-shop combat/event starts
                if in_shop and any(
                    k in ln
                    for k in ("队伍等级提升至", "[对话选择] 问题：", "开始执行早退分解流程")
                ):
                    _close_shop()
                    cur_draw_is_enhance = False
                    cur_draw_is_spec_drink = False

                # Track coin OCR
                m_coin = COIN_OCR_RE.search(ln)
                if m_coin:
                    coin_val = int(m_coin.group(1).replace(",", ""))
                    last_coin = coin_val
                    if cur.f1_coin_observed is None and not cur.gamble_650_triggered and not cur.shop_visits and 400 <= coin_val <= 600:
                        cur.f1_coin_observed = coin_val
                    if pending_shop_refresh_coin is not None:
                        delta = pending_shop_refresh_coin - coin_val
                        if 20 <= delta <= 200 and cur_shop is not None:
                            cur_shop.refresh_costs.append(delta)
                        pending_shop_refresh_coin = None
                    if in_shop and cur_shop is not None:
                        cur_shop.exit_coin = coin_val
                        cur_shop.exit_ts = ts
                        if not last_shop_enter_coin_locked:
                            cur_shop.enter_coin = coin_val

                # Track shop activity timestamp
                if in_shop and cur_shop is not None:
                    if any(
                        k in ln
                        for k in ("climb_tower_shop", "强化成功", "购买", "道具列表:", "识别强化所需金币", "返回商店层")
                    ):
                        cur_shop.exit_ts = ts

                # Gamble 650 detection & resolution
                if "检测到 650 赌局事件" in ln:
                    cur.gamble_650_triggered = True
                    m_cb = re.search(r"赌前金币=(-?\d+)", ln)
                    if m_cb:
                        cb = int(m_cb.group(1))
                        if cb >= 0:
                            cur.gamble_650_coins_before = cb
                if ("赌中 650" in ln or "650赌局命中" in ln or "判定命中650" in ln) and "原因:" not in ln:
                    cur.gamble_650_triggered = True
                    cur.gamble_650_won = True
                    m_ca = re.search(r"(\d+)\s*->\s*(\d+)", ln)
                    if m_ca:
                        cur.gamble_650_coins_before = int(m_ca.group(1))
                        cur.gamble_650_coins_after = int(m_ca.group(2))
                elif (
                    ("650赌局未中" in ln or "未中 650" in ln)
                    and "开始执行早退" not in ln
                    and "本局为早退重开" not in ln
                    and "原因:" not in ln
                ):
                    cur.gamble_650_triggered = True
                    cur.gamble_650_won = False
                    m_ca = re.search(r"(\d+)\s*->\s*(\d+)", ln)
                    if m_ca:
                        cur.gamble_650_coins_before = int(m_ca.group(1))
                        cur.gamble_650_coins_after = int(m_ca.group(2))

                # Event dialogue
                m_eq = EVENT_Q_RE.search(ln)
                if m_eq:
                    last_event_q = m_eq.group(1).strip()
                    continue
                m_ec = EVENT_C_RE.search(ln)
                if m_ec:
                    cons = m_ec.group(1).strip()
                    eid = classify_event_id(last_event_q or "", cons)
                    adv_pct: int | None = None
                    m_adv = GAMBLE_650_ADV_RE.search(cons)
                    if m_adv:
                        adv_pct = int(m_adv.group(1))
                        cur.gamble_650_adv_pct = adv_pct
                        cur.gamble_650_triggered = True
                    cd, nd, has_rand = _estimate_event_deltas(cons)
                    if "稀有潜能" in cons:
                        pending_event_pool_filter = "rare"
                    elif "普通潜能" in cons:
                        pending_event_pool_filter = "normal"
                    else:
                        pending_event_pool_filter = None
                    stage_idx = len(cur.shop_visits)
                    cur.events.append(
                        EventRecord(
                            event_id=eid,
                            stage_index=stage_idx,
                            is_first_event=(len(cur.events) == 0),
                            ts=ts,
                            advertised_650_pct=adv_pct,
                            coin_delta_est=cd,
                            note_delta_est=nd,
                            has_random_coin_outcome=has_rand,
                        )
                    )
                    last_event_q = None
                    continue

                # Shop enter
                m_st = SHOP_TYPE_RE.search(ln)
                if m_st:
                    _close_shop()
                    stype = m_st.group(1)
                    visit_no = 4 if stype == "final" else len(cur.shop_visits) + 1
                    init_enh_list = [pending_initial_enh_cost] if pending_initial_enh_cost is not None else []
                    pending_initial_enh_cost = None
                    cur_shop = ShopVisitRecord(
                        visit=visit_no,
                        shop_type=stype,
                        enter_ts=ts,
                        exit_ts=ts,
                        enter_coin=last_coin,
                        exit_coin=last_coin,
                        enhance_costs=init_enh_list,
                    )
                    cur.shop_visits.append(cur_shop)
                    in_shop = True
                    cur_draw_is_enhance = False
                    cur_draw_is_spec_drink = False
                    pending_event_pool_filter = None
                    last_shop_enter_coin_locked = False
                    last_grid_spec_map = {}
                    continue

                # Enhance cost OCR (occurs immediately BEFORE `商店类型:` on shop entry, and after each enhance)
                m_enhc = ENH_COST_OCR_RE.search(ln)
                if m_enhc:
                    txt = m_enhc.group(1)
                    if "免费" in txt:
                        ec = 0
                    else:
                        m_num = re.search(r"(\d{2,4})", txt)
                        ec = int(m_num.group(1)) if m_num else -1
                    if ec >= 0:
                        if in_shop and cur_shop is not None:
                            if not cur_shop.enhance_costs or cur_shop.enhance_costs[-1] != ec:
                                cur_shop.enhance_costs.append(ec)
                        else:
                            pending_initial_enh_cost = ec

                # Melody scan in shop
                m_ms = MELODY_SCAN_RE.search(ln)
                if m_ms and cur_shop is not None:
                    try:
                        # Safe JSON-like single-quote dict parsing
                        raw_d = m_ms.group(1).replace("'", '"')
                        nd = json.loads(raw_d)
                        cur_shop.notes_map = {str(k): int(v) for k, v in nd.items()}
                    except Exception:
                        pass
                m_jk = JUNK_NOTES_RE.search(ln)
                if m_jk and cur_shop is not None:
                    cur_shop.junk_notes = int(m_jk.group(1))

                # Shop shelf items (8 slots)
                if "进入购物界面成功" in ln and in_shop:
                    cur_draw_is_enhance = False
                if "道具列表: [" in ln and cur_shop is not None:
                    cur_draw_is_enhance = False
                    raw_items = SHOP_ITEM_RE.findall(ln)
                    if raw_items:
                        page_items: list[ShopItemRecord] = []
                        last_grid_spec_map = {}
                        for g_s, iname, qty_s, price_s, _dname, _bought, spec_s in raw_items:
                            g = int(g_s)
                            qty = int(qty_s)
                            spec = spec_s == "True"
                            pr, base_pr, disc = normalize_shop_price(iname, qty, int(price_s))
                            if iname == "potential_drink":
                                stype_slot = "drink_main_spec" if spec else "drink_general"
                            else:
                                stype_slot = "note_pack_15" if qty >= 15 else "note_pack_5"
                            last_grid_spec_map[g] = spec
                            page_items.append(
                                ShopItemRecord(
                                    grid_num=g,
                                    internal_name=iname,
                                    quantity=qty,
                                    price=pr,
                                    base_price=base_pr,
                                    discount_pct=disc,
                                    slot_type=stype_slot,
                                    trekker_specified=spec,
                                )
                            )
                        cur_shop.pages.append(page_items)
                        last_shop_enter_coin_locked = True

                # Track which grid was selected by strategy so we know if bought drink is spec!
                m_sel_grid = re.search(r"选中目标:\s*potential_drink\s*\(格子\s*(\d+)\)", ln)
                if m_sel_grid:
                    g_sel = int(m_sel_grid.group(1))
                    last_buy_was_spec_drink = bool(last_grid_spec_map.get(g_sel, False))

                # Shop purchases
                m_buy = BUY_ITEM_RE.search(ln)
                if m_buy and cur_shop is not None:
                    last_shop_enter_coin_locked = True
                    nm, qty, pr = m_buy.group(1), int(m_buy.group(2)), int(m_buy.group(3))
                    cur_shop.spend_coins += pr
                    if "特饮" in nm:
                        cur_shop.drinks_bought += 1
                        cur_draw_is_spec_drink = last_buy_was_spec_drink
                        cur_draw_is_enhance = False
                    else:
                        cur_shop.notes_bought += qty

                # Shop refresh
                if "climb_tower_shop.handler|-|刷新成功" in ln and cur_shop is not None:
                    cur_shop.refreshes += 1
                    pending_shop_refresh_coin = last_coin

                # Enhance success
                if "强化成功" in ln and cur_shop is not None:
                    cur_shop.enhances += 1
                    last_shop_enter_coin_locked = True

                # Enhance draw marker (refresh cost -1 inside shop after returning to shop main)
                if "返回商店层主界面成功" in ln and in_shop:
                    cur_draw_is_enhance = True
                    cur_draw_is_spec_drink = False

                # Potential recognition & selection
                m_pr = POT_RECO_RE.search(ln)
                if m_pr:
                    p_name = m_pr.group(1)
                    if m_pr.group(2) == "核心潜能":
                        cur_screen_cards.append((p_name, 0, 1, True))
                    else:
                        cur_screen_cards.append((p_name, int(m_pr.group(3)), int(m_pr.group(4)), False))
                    continue

                if "没有找到符合条件的潜能，尝试刷新" in ln or "触发刷新搏大核" in ln or "潜能刷新成功:" in ln:
                    if "没有找到符合条件的潜能，尝试刷新" in ln or "触发刷新搏大核" in ln:
                        _commit_screen_stats(picked_name=None)
                        cur.potential_metrics.total_refreshes += 1
                        if not in_shop:
                            seg = len(cur.shop_visits) + 1
                            cur.inter_shop_pot_refreshes[seg] = cur.inter_shop_pot_refreshes.get(seg, 0) + 1
                        refresh_pending = True
                    continue

                m_pp = POT_PICK_RE.search(ln)
                if m_pp:
                    _commit_screen_stats(picked_name=m_pp.group(1))
                    refresh_pending = False
                    prev_roll_tk = None
                    pending_event_pool_filter = None
                    if not in_shop:
                        cur_draw_is_spec_drink = False
                        cur_draw_is_enhance = False
                    continue

                # 12F checkpoint
                m_f12p = F12_PASS_RE.search(ln)
                if m_f12p:
                    cur.f12_status = "passed"
                    cur.f12_coins = int(m_f12p.group(1))
                    cur.f12_core_grabs = int(m_f12p.group(2))
                    cur.f12_junk_cards = int(m_f12p.group(3))
                    cur.f12_core_notes = int(m_f12p.group(4))
                    if cur_shop is not None and cur_shop.visit == 2:
                        cur_shop.enter_coin = cur.f12_coins

                if (
                    "12层商店天谴熔断" in ln
                    and "开始执行早退" not in ln
                    and "本局为早退重开" not in ln
                ):
                    cur.f12_status = "aborted"
                    if cur_shop is not None and cur_shop.visit == 2:
                        cur_shop.skipped_for_abort = True
                    m_fc = re.search(r"金币(\d+)<", ln)
                    if m_fc:
                        cur.f12_coins = int(m_fc.group(1))
                        if cur_shop is not None and cur_shop.visit == 2:
                            cur_shop.enter_coin = cur.f12_coins
                    elif cur_shop is not None and cur_shop.enter_coin is not None:
                        cur.f12_coins = cur_shop.enter_coin
                    m_fn = re.search(r"(?:核心音符崩盘|核心音符不足|总计)\(?(\d+)<\d+枚", ln)
                    if m_fn:
                        cur.f12_core_notes = int(m_fn.group(1))
                    m_fg = re.search(r"(?:进度过低|进度严重落后)\((\d+)<\d+抓", ln)
                    if m_fg:
                        cur.f12_core_grabs = int(m_fg.group(1))

                if "到达5层商店仍未遇到/未命中650赌局" in ln and cur_shop is not None:
                    cur_shop.skipped_for_abort = True

                # Inline Water650 settlement summary header
                m_wsum = re.search(
                    r"第\s*\d+\s*条完整纪录.*?评级\s*Lv\.(\d+)\s*\((\d+)分\)\s*\|\s*潜能总抓\s*(\d+)",
                    ln,
                )
                if m_wsum:
                    cur.record_level = int(m_wsum.group(1))
                    cur.panel_score_raw = int(m_wsum.group(2))
                    cur.total_grabs = int(m_wsum.group(3))

                # Run end markers
                if "已保存第" in ln and "完整" in ln:
                    cur.outcome = "completed"
                    _close_shop()
                    _flush_run()
                    continue

                if "本局为早退重开" in ln:
                    m_r = re.search(r"本局为早退重开\s*\((.+)\)，不消耗", ln)
                    reason = m_r.group(1) if m_r else ln
                    cur.outcome = _classify_abort_outcome(reason)
                    if cur.outcome == "abort_12f":
                        cur.f12_status = "aborted"
                    _close_shop()
                    _flush_run()
                    continue

                if "开始执行早退分解流程" in ln:
                    m_r = re.search(r"原因:\s*(.+)", ln)
                    reason = m_r.group(1) if m_r else ln
                    cur.outcome = _classify_abort_outcome(reason)
                    if cur.outcome == "abort_12f":
                        cur.f12_status = "aborted"
                    _close_shop()
            _flush_run()

    return runs


def _classify_abort_outcome(reason: str) -> str:
    if "650赌局未中" in reason or "未中 650" in reason or "未中650" in reason:
        return "abort_650"
    if "到达5层商店" in reason or "未遇到/未命中650" in reason:
        return "abort_f5_no650"
    if "12层商店" in reason or "12F" in reason:
        return "abort_12f"
    if "19层" in reason or "19F" in reason:
        return "abort_19f"
    return "abort_other"


# ---------------------------------------------------------------------------
# 2. Structured JSONL Trace Parser (`*_全程调试记录.jsonl` & Telemetry JSONL)
# ---------------------------------------------------------------------------

def parse_jsonl_traces(
    paths: Iterable[Path],
    pot_to_trekker: dict[str, str] | None = None,
    pot_to_rarity: dict[str, int] | None = None,
) -> list[ParsedRun]:
    """Parse structured per-run JSONL debug traces or telemetry exports."""
    pot_to_tk = pot_to_trekker or {}
    pot_to_rar = pot_to_rarity or {}
    runs: list[ParsedRun] = []
    idx_seq = 0

    for fp in sorted(Path(p) for p in paths):
        if not fp.exists():
            continue
        with open(fp, "r", encoding="utf-8", errors="replace") as fh:
            for raw_line in fh:
                raw_line = raw_line.strip()
                if not raw_line or not raw_line.startswith("{"):
                    continue
                try:
                    obj = json.loads(raw_line)
                except json.JSONDecodeError:
                    continue
                parsed = _parse_trace_dict(
                    obj,
                    pot_to_tk,
                    pot_to_rar=pot_to_rar,
                    seq=idx_seq,
                    source_label="jsonl_trace",
                )
                if parsed is not None:
                    idx_seq += 1
                    runs.append(parsed)
    return runs


def _parse_trace_dict(
    obj: dict[str, Any],
    pot_to_tk: dict[str, str],
    *,
    pot_to_rar: dict[str, int] | None = None,
    seq: int,
    source_label: str,
) -> ParsedRun | None:
    if not isinstance(obj, dict):
        return None
    start_ts = str(obj.get("start_time") or obj.get("started_at") or "")
    end_ts = str(obj.get("end_time") or obj.get("ended_at") or obj.get("timestamp") or start_ts)
    outcome_raw = str(obj.get("outcome") or "unknown")
    abort_reason = str(obj.get("abort_reason") or "")

    if outcome_raw == "completed":
        outcome = "completed"
    elif outcome_raw == "aborted":
        outcome = _classify_abort_outcome(abort_reason)
    else:
        outcome = outcome_raw

    run = ParsedRun(
        run_id=f"{source_label}_{seq:04d}",
        sources=[source_label],
        script_type=str(obj.get("script_type") or ("water650" if "steps" in obj else "community")),
        start_ts=start_ts,
        end_ts=end_ts,
        duration_sec=_seconds_between(start_ts, end_ts),
        outcome=outcome,
    )

    g650 = obj.get("gamble_650") or {}
    if isinstance(g650, dict):
        run.gamble_650_triggered = bool(g650.get("triggered"))
        if g650.get("won") is True:
            run.gamble_650_won = True
        elif g650.get("lost") is True:
            run.gamble_650_won = False
        cb = g650.get("coins_before")
        ca = g650.get("coins_after")
        if isinstance(cb, int) and cb >= 0:
            run.gamble_650_coins_before = cb
        if isinstance(ca, int) and ca >= 0:
            run.gamble_650_coins_after = ca

    # Parse steps if present (Water650 full debug JSONL format)
    steps = obj.get("steps") or []
    pm = run.potential_metrics
    pot_to_rar_map = pot_to_rar or {}
    owned_regular_names: set[str] = set()
    pending_event_pool_filter: str | None = None
    shop_by_visit: dict[int, ShopVisitRecord] = {}
    cur_visit_open: int | None = None
    completed_visits = 0
    date_prefix = start_ts[:10] if len(start_ts) >= 10 else ""

    def _full_ts(hhmmss: str) -> str:
        if not hhmmss:
            return ""
        if len(hhmmss) >= 19:
            return hhmmss[:19]
        if date_prefix and len(hhmmss) == 8:
            full = f"{date_prefix} {hhmmss}"
            t_start = _parse_ts(start_ts)
            t_cur = _parse_ts(full)
            if t_start and t_cur and (t_cur - t_start).total_seconds() < -43200:
                full = (t_cur + timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
            return full
        return hhmmss

    for st in steps:
        if not isinstance(st, dict):
            continue
        tp = st.get("type")
        t_full = _full_ts(str(st.get("t") or ""))

        if tp == "shop_enter":
            v = int(st.get("visit", completed_visits + 1))
            cur_visit_open = v
            pending_event_pool_filter = None
            cb = st.get("coins_before")
            sh = ShopVisitRecord(
                visit=v,
                shop_type=str(st.get("shop_type") or ("final" if v == 4 else "regular")),
                enter_ts=t_full,
                exit_ts=t_full,
                enter_coin=int(cb) if isinstance(cb, int) and cb > 0 else None,
                exit_coin=int(cb) if isinstance(cb, int) and cb > 0 else None,
            )
            shop_by_visit[v] = sh
            run.shop_visits.append(sh)

        elif tp == "shop":
            v = int(st.get("visit", completed_visits + 1))
            skipped = bool(st.get("skipped_for_abort"))
            sh = shop_by_visit.get(v)
            if sh is None:
                cb = st.get("coins_before")
                sh = ShopVisitRecord(
                    visit=v,
                    shop_type=str(st.get("shop_type") or ("final" if v == 4 else "regular")),
                    enter_ts=t_full,
                    exit_ts=t_full,
                    skipped_for_abort=skipped,
                    enter_coin=int(cb) if isinstance(cb, int) and cb > 0 else None,
                )
                shop_by_visit[v] = sh
                run.shop_visits.append(sh)
            else:
                sh.exit_ts = t_full
                sh.skipped_for_abort = skipped
                if not skipped:
                    d = _seconds_between(sh.enter_ts, sh.exit_ts)
                    if d is not None and 2.0 <= d <= 300.0:
                        sh.duration_sec = round(d, 2)
            if not skipped:
                completed_visits = max(completed_visits, v)
            cur_visit_open = None

        elif tp == "f12_checkpoint":
            passed = st.get("passed")
            if passed is True:
                run.f12_status = "passed"
            elif passed is False:
                run.f12_status = "aborted"
            if isinstance(st.get("coins"), int):
                run.f12_coins = int(st["coins"])
            if isinstance(st.get("core_notes"), int):
                run.f12_core_notes = int(st["core_notes"])
            if isinstance(st.get("core_grabs"), int):
                run.f12_core_grabs = int(st["core_grabs"])
            if isinstance(st.get("junk_cards"), int):
                run.f12_junk_cards = int(st["junk_cards"])

        elif tp == "event":
            q = str(st.get("question") or "")
            cons = str((st.get("chosen") or {}).get("consequence") or "")
            eid = classify_event_id(q, cons)
            adv_pct = None
            m_adv = GAMBLE_650_ADV_RE.search(cons)
            if m_adv:
                adv_pct = int(m_adv.group(1))
                run.gamble_650_adv_pct = adv_pct
                run.gamble_650_triggered = True
            cd, nd, has_rand = _estimate_event_deltas(cons)
            if "稀有潜能" in cons:
                pending_event_pool_filter = "rare"
            elif "普通潜能" in cons:
                pending_event_pool_filter = "normal"
            else:
                pending_event_pool_filter = None
            run.events.append(
                EventRecord(
                    event_id=eid,
                    stage_index=completed_visits,
                    is_first_event=(len(run.events) == 0),
                    ts=t_full,
                    advertised_650_pct=adv_pct,
                    coin_delta_est=cd,
                    note_delta_est=nd,
                    has_random_coin_outcome=has_rand,
                )
            )

        elif tp == "gamble_650_result":
            run.gamble_650_triggered = True
            run.gamble_650_won = bool(st.get("won"))
            if isinstance(st.get("coins_before"), int) and st["coins_before"] >= 0:
                run.gamble_650_coins_before = int(st["coins_before"])
            if isinstance(st.get("coins_after"), int) and st["coins_after"] >= 0:
                run.gamble_650_coins_after = int(st["coins_after"])

        elif tp == "potential":
            src = str(st.get("source") or "default")
            is_core = bool(st.get("is_core"))
            rolls = st.get("rolls") or []
            init_c = st.get("initial_coin")
            if run.f1_coin_observed is None and is_core and isinstance(init_c, int) and 400 <= init_c <= 600:
                run.f1_coin_observed = init_c

            if cur_visit_open is not None and cur_visit_open in shop_by_visit and rolls:
                last_c = rolls[-1].get("coin")
                if isinstance(last_c, int) and last_c > 0:
                    shop_by_visit[cur_visit_open].exit_coin = last_c
                if src == "enhance":
                    shop_by_visit[cur_visit_open].enhances += 1
                elif src in ("drink", "specified_drink"):
                    shop_by_visit[cur_visit_open].drinks_bought += 1

            if is_core:
                continue

            if src == "enhance":
                pm.enhance_total += 1
                if rolls:
                    cands = rolls[0].get("candidates") or []
                    has_room = any(int(c.get("old") or 0) <= 4 for c in cands)
                    is_p2 = any(int(c.get("span") or 0) >= 2 for c in cands)
                    if pm.enhance_plus2_count < 5 and has_room:
                        pm.enhance_hazard_trials.append([pm.enhance_total, 1 if is_p2 else 0])
                    if is_p2:
                        pm.enhance_plus2_count += 1
                continue

            pm.total_picks += 1
            if len(rolls) > 1:
                pm.total_refreshes += len(rolls) - 1
                if cur_visit_open is None:
                    seg = completed_visits + 1
                    run.inter_shop_pot_refreshes[seg] = run.inter_shop_pot_refreshes.get(seg, 0) + (len(rolls) - 1)

            tally_rarity = bool(pot_to_rar_map) and (
                src in ("drink", "specified_drink") or pending_event_pool_filter is None
            )
            prev_tk: str | None = None
            for r_idx, rl in enumerate(rolls):
                cands = rl.get("candidates") or []
                tks = [
                    pot_to_tk.get(str(c.get("name") or ""), "") or str(c.get("trekker") or "")
                    for c in cands
                ]
                tks = [t for t in tks if t]
                cur_tk = Counter(tks).most_common(1)[0][0] if tks else ""
                if r_idx > 0 and prev_tk and cur_tk:
                    if src == "specified_drink":
                        pm.spec_drink_refresh_trials += 1
                        if cur_tk != prev_tk:
                            pm.spec_drink_refresh_switches += 1
                    else:
                        pm.refresh_switch_trials += 1
                        if cur_tk != prev_tk:
                            pm.refresh_switches += 1
                if cur_tk:
                    prev_tk = cur_tk

                for c in cands:
                    if int(c.get("old") or 0) > 0:
                        nm_o = str(c.get("name") or "")
                        if nm_o:
                            owned_regular_names.add(nm_o)
                is_early_unowned = len(owned_regular_names) <= 2

                new_spans: list[int] = []
                for c in cands:
                    ol = int(c.get("old") or 0)
                    span = int(c.get("span") or 0)
                    nm_c = str(c.get("name") or "")
                    if ol == 0 and span in (1, 2, 3):
                        new_spans.append(span)
                        bucket = pm.new_spans_before_cap if pm.picked_new_plus3 < 10 else pm.new_spans_after_cap
                        bucket[span] = bucket.get(span, 0) + 1
                        if tally_rarity and nm_c:
                            c_tk = str(c.get("trekker") or "") or cur_tk
                            rar = _lookup_potential_rarity(pot_to_rar_map, nm_c, c_tk)
                            if rar == 1:
                                pm.unowned_rare_offers += 1
                                if is_early_unowned:
                                    pm.early_unowned_rare_offers += 1
                            elif rar == 2:
                                pm.unowned_normal_offers += 1
                                if is_early_unowned:
                                    pm.early_unowned_normal_offers += 1
                    elif ol > 0 and span in (1, 2):
                        pm.upgrade_spans[span] = pm.upgrade_spans.get(span, 0) + 1
                if new_spans:
                    mx = max(new_spans)
                    sbucket = pm.screen_max_before_cap if pm.picked_new_plus3 < 10 else pm.screen_max_after_cap
                    sbucket[mx] = sbucket.get(mx, 0) + 1

                if rl.get("action") == "pick" and isinstance(rl.get("picked"), dict):
                    pk = rl["picked"]
                    pk_name = str(pk.get("name") or "")
                    if pk_name:
                        owned_regular_names.add(pk_name)
                    if int(pk.get("old") or 0) == 0 and int(pk.get("span") or 0) == 3:
                        pm.picked_new_plus3 += 1
            pending_event_pool_filter = None

    # Settlement (Water650 JSONL `settlement` or telemetry `summary`)
    settle = obj.get("settlement") or obj.get("summary") or {}
    if isinstance(settle, dict) and (outcome == "completed" or settle.get("panel_score") is not None):
        if settle.get("record_level") is not None:
            run.record_level = int(settle["record_level"])
        if settle.get("panel_score") is not None:
            run.panel_score_raw = int(settle["panel_score"])
        if settle.get("total_pot_count") is not None:
            run.total_grabs = int(settle["total_pot_count"])
        elif settle.get("total_grabs") is not None:
            run.total_grabs = int(settle["total_grabs"])

        raw_notes = settle.get("notes") or {}
        if isinstance(raw_notes, dict) and raw_notes:
            run.notes_by_id = {NOTE_NAME_TO_ID.get(str(k), str(k)): int(v) for k, v in raw_notes.items() if v is not None}
            run.total_notes = sum(run.notes_by_id.values())

        conc = settle.get("concertos_calc") or settle.get("concertos_ocr")
        if isinstance(conc, list) and conc:
            run.harmony_level_sum = sum(int(x.get("level") or 0) for x in conc if isinstance(x, dict))
        elif isinstance(conc, dict) and conc:
            run.harmony_level_sum = sum(int(v or 0) for v in conc.values())

        pots = settle.get("potentials")
        reg_lvs: int | None = None
        core_cnt: int | None = None
        if isinstance(pots, list) and pots:
            reg_lvs = sum(int(p.get("level") or 0) for p in pots if isinstance(p, dict) and not p.get("core"))
            core_cnt = sum(1 for p in pots if isinstance(p, dict) and p.get("core"))
        elif isinstance(pots, dict) and pots:
            # Telemetry format: {trekker: {pot_name: lv}}
            total_sum = sum(int(lv) for tk_d in pots.values() if isinstance(tk_d, dict) for lv in tk_d.values())
            if run.total_grabs is None and total_sum > 0:
                run.total_grabs = total_sum

        run.score_reconciled = compute_reconciled_score(
            raw_score=run.panel_score_raw,
            record_level=run.record_level,
            notes_by_id=run.notes_by_id,
            total_notes=run.total_notes,
            harmony_level_sum=run.harmony_level_sum,
            regular_pot_levels=reg_lvs,
            core_count=core_cnt,
        )
    return run


# ---------------------------------------------------------------------------
# 3. Record Summary Text Log Parser (`*纪录日志.txt`)
# ---------------------------------------------------------------------------

def parse_record_summary_logs(paths: Iterable[Path]) -> list[ParsedRun]:
    """Parse Water650 and Universal650 block summary text logs (`========` delimited)."""
    runs: list[ParsedRun] = []
    idx_seq = 0
    for fp in sorted(Path(p) for p in paths):
        if not fp.exists():
            continue
        text = fp.read_text(encoding="utf-8", errors="replace")
        parsed_here = _parse_record_blocks(text, source_label="record_summary", start_seq=idx_seq)
        idx_seq += len(parsed_here)
        runs.extend(parsed_here)
    return runs


def _parse_record_blocks(text: str, *, source_label: str, start_seq: int = 0) -> list[ParsedRun]:
    runs: list[ParsedRun] = []
    blocks = [b.strip() for b in re.split(r"={40,}", text) if b.strip()]
    seq = start_seq
    for blk in blocks:
        m_ts = re.search(r"\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]", blk)
        if not m_ts:
            continue
        ts = m_ts.group(1)
        script_type = "universal650" if ("【主秘纹】" in blk or "队伍:" in blk) else "water650"
        m_lv = re.search(r"Lv\.(\d+)", blk.splitlines()[0])
        m_sc = re.search(r"(\d+)分", blk.splitlines()[0])
        m_gr = re.search(r"(?:潜能总抓|总抓)\s*(\d+)", blk.splitlines()[0])
        m_nt = re.search(r"【音符】\(共\s*(\d+)\s*枚\)", blk)
        m_cc = re.search(r"(?:底表核对|音符核对)\((\d+)级\)", blk)
        if not m_cc:
            m_cc = re.search(r"实测\((\d+)级\)", blk)

        # Parse potentials section for exact formula score verification
        pot_sec = ""
        if "【潜能】" in blk:
            pot_sec = blk.split("【潜能】", 1)[1].split("【音符】", 1)[0]
        reg_lv_sum = sum(int(x) for x in re.findall(r"Lv\.(\d+)", pot_sec)) if pot_sec else None
        core_cnt = 0
        if pot_sec:
            for cm in re.findall(r"核心\(([^)]+)\)", pot_sec):
                if cm.strip() != "无":
                    core_cnt += len([x for x in cm.split(",") if x.strip()])
        else:
            core_cnt = None  # type: ignore[assignment]

        # Parse notes section
        notes_by_id: dict[str, int] = {}
        if "【音符】" in blk:
            note_sec = blk.split("【音符】", 1)[1].split("【协奏】", 1)[0]
            for nm, cnt_s in re.findall(r"([^\s|:|：]+之音)\s*[:：]\s*(\d+)", note_sec):
                mid = NOTE_NAME_TO_ID.get(nm.strip(), nm.strip())
                notes_by_id[mid] = int(cnt_s)
        total_notes = int(m_nt.group(1)) if m_nt else (sum(notes_by_id.values()) if notes_by_id else None)
        harmony_sum = int(m_cc.group(1)) if m_cc else None
        raw_score = int(m_sc.group(1)) if m_sc else None
        rec_lv = int(m_lv.group(1)) if m_lv else None

        reconciled = compute_reconciled_score(
            raw_score=raw_score,
            record_level=rec_lv,
            notes_by_id=notes_by_id,
            total_notes=total_notes,
            harmony_level_sum=harmony_sum,
            regular_pot_levels=reg_lv_sum,
            core_count=core_cnt if pot_sec else None,
        )

        # Check explicit 650 gamble mention
        g_won = True if ("650赌局: 命中" in blk or "650赌局：命中" in blk) else None

        runs.append(
            ParsedRun(
                run_id=f"{source_label}_{seq:04d}",
                sources=[source_label],
                script_type=script_type,
                start_ts=ts,
                end_ts=ts,
                outcome="completed",
                gamble_650_triggered=bool(g_won),
                gamble_650_won=g_won,
                record_level=rec_lv,
                panel_score_raw=raw_score,
                score_reconciled=reconciled,
                total_grabs=int(m_gr.group(1)) if m_gr else None,
                total_notes=total_notes,
                harmony_level_sum=harmony_sum,
                notes_by_id=notes_by_id,
            )
        )
        seq += 1
    return runs


# ---------------------------------------------------------------------------
# 4. Streaming MaaFw Log Parser (`debug/maafw*.log` and `.log.gz`)
# ---------------------------------------------------------------------------

def parse_maafw_logs(paths: Iterable[Path]) -> dict[str, Any]:
    """Stream MaaFw rotated logs line-by-line (never loads whole files into RAM).

    Extracts aggregate wall-clock timing validation (task starts, shop node spans,
    settlement saves, abort flows) without retaining raw paths or PII.
    """
    summary: dict[str, Any] = {
        "files_scanned": 0,
        "lines_scanned": 0,
        "tower_task_starts": 0,
        "shop_node_entries": 0,
        "record_log_saves": 0,
        "abort_flows": 0,
        "observed_shop_spans_sec": [],
        "observed_run_spans_sec": [],
    }
    open_run_ts: str | None = None
    open_shop_ts: str | None = None

    for fp in sorted(Path(p) for p in paths):
        if not fp.exists():
            continue
        summary["files_scanned"] += 1
        opener = gzip.open if fp.suffix == ".gz" else open
        try:
            with opener(fp, "rt", encoding="utf-8", errors="replace") as fh:
                for ln in fh:
                    summary["lines_scanned"] += 1
                    # Fast substring pre-filter before any regex
                    if "星塔_" not in ln and "u650_" not in ln and "water650_" not in ln:
                        continue
                    m_ts = TS_BRACKET_RE.match(ln)
                    if not m_ts:
                        continue
                    ts = m_ts.group(1)
                    if "task start:" in ln and "星塔_入口" in ln:
                        summary["tower_task_starts"] += 1
                        open_run_ts = ts
                        open_shop_ts = None
                    elif "Node.Action.Starting" in ln and "星塔_节点_商店_商店主流程_agent" in ln:
                        summary["shop_node_entries"] += 1
                        open_shop_ts = ts
                    elif "Node.Action.Succeeded" in ln and "星塔_节点_商店_商店主流程_agent" in ln:
                        if open_shop_ts is not None:
                            d = _seconds_between(open_shop_ts, ts)
                            if d is not None and 5.0 <= d <= 240.0:
                                summary["observed_shop_spans_sec"].append(round(d, 2))
                            open_shop_ts = None
                    elif "Node.Action.Succeeded" in ln and ("u650_record_log" in ln or "星塔_保存记录" in ln):
                        summary["record_log_saves"] += 1
                        if open_run_ts is not None:
                            d = _seconds_between(open_run_ts, ts)
                            if d is not None and 180.0 <= d <= 1200.0:
                                summary["observed_run_spans_sec"].append(round(d, 2))
                            open_run_ts = None
                    elif "Node.Action.Starting" in ln and ("u650_abort_and_decompose" in ln or "water650_abort_and_decompose" in ln):
                        summary["abort_flows"] += 1
                        open_shop_ts = None
        except OSError:
            continue
    return summary


# ---------------------------------------------------------------------------
# 5. UI Monitor Log Parser (`logs/log-*.log`)
# ---------------------------------------------------------------------------

def parse_ui_logs(paths: Iterable[Path]) -> list[ParsedRun]:
    """Parse Tower 8 monitor records from MFAAvalonia UI logs (`logs/log-*.log`)."""
    runs: list[ParsedRun] = []
    seq = 0
    for fp in sorted(Path(p) for p in paths):
        if not fp.exists():
            continue
        cur: ParsedRun | None = None
        with open(fp, "r", encoding="utf-8", errors="replace") as fh:
            for ln in fh:
                if "[Record]" not in ln:
                    continue
                if not any(k in ln for k in ("[通用650]", "[水队650]", "[自动毕业爬塔]")):
                    continue
                m_ts = TS_BRACKET_RE.match(ln)
                if not m_ts:
                    continue
                ts = m_ts.group(1)
                script = "universal650" if ("[通用650]" in ln or "[自动毕业爬塔]" in ln) else "water650"
                if cur is None or "初始化完成" in ln or "已确认位于目标队伍" in ln:
                    if cur is not None and (cur.gamble_650_triggered or cur.outcome != "unknown"):
                        cur.duration_sec = _seconds_between(cur.start_ts, cur.end_ts)
                        runs.append(cur)
                    seq += 1
                    cur = ParsedRun(
                        run_id=f"ui_{seq:04d}",
                        sources=["ui_log"],
                        script_type=script,
                        start_ts=ts,
                        end_ts=ts,
                    )
                cur.end_ts = ts
                if "检测到 650 赌局事件" in ln:
                    cur.gamble_650_triggered = True
                if ("赌中 650" in ln or "650赌局命中" in ln) and "原因" not in ln:
                    cur.gamble_650_triggered = True
                    cur.gamble_650_won = True
                elif ("650赌局未中" in ln or "未中 650" in ln) and "早退" not in ln and "原因" not in ln:
                    cur.gamble_650_triggered = True
                    cur.gamble_650_won = False
                m_f12 = F12_PASS_RE.search(ln)
                if m_f12:
                    cur.f12_status = "passed"
                    cur.f12_coins = int(m_f12.group(1))
                    cur.f12_core_grabs = int(m_f12.group(2))
                    cur.f12_junk_cards = int(m_f12.group(3))
                    cur.f12_core_notes = int(m_f12.group(4))
                if "12层商店天谴熔断" in ln and "开始执行早退" not in ln and "本局为早退重开" not in ln:
                    cur.f12_status = "aborted"
                    m_fc = re.search(r"金币(\d+)<", ln)
                    if m_fc:
                        cur.f12_coins = int(m_fc.group(1))
                    m_fn = re.search(r"(?:核心音符崩盘|总计)\(?(\d+)<\d+枚", ln)
                    if m_fn:
                        cur.f12_core_notes = int(m_fn.group(1))
                if "已保存第" in ln and "完整" in ln:
                    cur.outcome = "completed"
                    cur.duration_sec = _seconds_between(cur.start_ts, cur.end_ts)
                    runs.append(cur)
                    cur = None
                elif "本局为早退重开" in ln:
                    cur.outcome = _classify_abort_outcome(ln)
                    cur.duration_sec = _seconds_between(cur.start_ts, cur.end_ts)
                    runs.append(cur)
                    cur = None
        if cur is not None and cur.outcome != "unknown":
            cur.duration_sec = _seconds_between(cur.start_ts, cur.end_ts)
            runs.append(cur)
    return runs


# ---------------------------------------------------------------------------
# 6. Community Logs Directory Importer (`StellaSoraAutoTower-Logs` format)
# ---------------------------------------------------------------------------

def parse_community_logs(
    directory: Path,
    pot_to_trekker: dict[str, str] | None = None,
    pot_to_rarity: dict[str, int] | None = None,
) -> list[ParsedRun]:
    """Import future community-contributed Tower 8 logs from a directory.

    Recursively supports:
    - `.jsonl`: line-delimited trace/telemetry JSON objects
    - `.json`: single run dict, list of run dicts, or `{"runs": [...]}` payload
    - `.txt` / `.md`: AutoTowerEX record blocks (`========`), or Markdown summary
      tables / bullet reports (`StellaSoraAutoTower-Logs` style)
    """
    root = Path(directory)
    if not root.exists():
        return []
    pot_to_tk = pot_to_trekker or {}
    pot_to_rar = pot_to_rarity or {}
    runs: list[ParsedRun] = []
    seq = 0

    for fp in sorted(root.rglob("*")):
        if not fp.is_file():
            continue
        suf = fp.suffix.lower()
        if suf == ".jsonl":
            parsed = parse_jsonl_traces([fp], pot_to_trekker=pot_to_tk, pot_to_rarity=pot_to_rar)
            for r in parsed:
                r.sources = ["community_log"]
                r.run_id = f"community_{seq:04d}"
                seq += 1
                runs.append(r)
        elif suf == ".json":
            try:
                payload = json.loads(fp.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                continue
            items = (
                payload
                if isinstance(payload, list)
                else (payload.get("runs", [payload]) if isinstance(payload, dict) else [])
            )
            for item in items:
                if isinstance(item, dict):
                    r = _parse_trace_dict(
                        item,
                        pot_to_tk,
                        pot_to_rar=pot_to_rar,
                        seq=seq,
                        source_label="community_log",
                    )
                    if r is not None:
                        seq += 1
                        runs.append(r)
        elif suf in (".txt", ".md"):
            text = fp.read_text(encoding="utf-8", errors="replace")
            if re.search(r"={40,}", text) and ("【潜能】" in text or "【音符】" in text):
                parsed = _parse_record_blocks(text, source_label="community_log", start_seq=seq)
                seq += len(parsed)
                runs.extend(parsed)
            else:
                parsed = _parse_community_markdown(text, start_seq=seq)
                seq += len(parsed)
                runs.extend(parsed)
    return runs


def _parse_community_markdown(text: str, *, start_seq: int = 0) -> list[ParsedRun]:
    """Parse flexible community Markdown tables or key-value run reports."""
    runs: list[ParsedRun] = []
    seq = start_seq

    # Case A: Markdown table with header containing Score/评分 or Grabs/总抓 or Coins/金币
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        ln = lines[i].strip()
        if ln.startswith("|") and "|" in ln[1:] and i + 2 < len(lines) and re.match(r"^\|[\s:\-|]+\|$", lines[i + 1].strip()):
            headers = [h.strip().lower() for h in ln.strip("|").split("|")]
            if any(k in h for h in headers for k in ("score", "评分", "grabs", "总抓", "notes", "音符", "650", "f12")):
                i += 2
                while i < len(lines) and lines[i].strip().startswith("|"):
                    cols = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                    row = {headers[j]: cols[j] for j in range(min(len(headers), len(cols)))}
                    r = _community_row_to_run(row, seq=seq)
                    if r is not None:
                        seq += 1
                        runs.append(r)
                    i += 1
                continue
        i += 1

    if runs:
        return runs

    # Case B: Single or `---`-separated key-value Markdown sections
    sections = re.split(r"(?m)^-{3,}\s*$", text)
    for sec in sections:
        if not sec.strip():
            continue
        kv: dict[str, str] = {}
        for m in re.finditer(r"(?m)^\s*[-*]?\s*\*?\*?([^:*|\n]{1,30})\*?\*?\s*[:：]\s*(.+)$", sec):
            kv[m.group(1).strip().lower()] = m.group(2).strip()
        r = _community_row_to_run(kv, seq=seq)
        if r is not None:
            seq += 1
            runs.append(r)
    return runs


def _community_row_to_run(row: dict[str, str], *, seq: int) -> ParsedRun | None:
    def _find_int(*keys: str) -> int | None:
        for rk, rv in row.items():
            if any(k in rk for k in keys):
                m = re.search(r"(\d+)", rv.replace(",", ""))
                if m:
                    return int(m.group(1))
        return None

    def _find_str(*keys: str) -> str:
        for rk, rv in row.items():
            if any(k in rk for k in keys):
                return rv
        return ""

    score = _find_int("score", "评分", "分数")
    grabs = _find_int("grabs", "总抓", "潜能数")
    notes = _find_int("total_notes", "notes", "总音符", "音符总数")
    f12_coins = _find_int("f12_coins", "12层金币", "12f金币")
    f12_notes = _find_int("f12_notes", "12层音符", "12f音符")
    f5_coins = _find_int("f5_coins", "5层金币", "5f金币")
    f19_coins = _find_int("f19_coins", "19层金币", "19f金币")
    outcome_s = _find_str("outcome", "结果", "status", "状态").lower()
    g650_s = _find_str("650", "gamble").lower()
    ts = _find_str("time", "timestamp", "date", "时间")

    if all(v is None for v in (score, grabs, notes, f12_coins, f5_coins)) and not outcome_s and not g650_s:
        return None

    outcome = "completed" if (score is not None or any(k in outcome_s for k in ("complete", "clear", "通关", "完整"))) else "unknown"
    if any(k in outcome_s for k in ("abort", "早退", "熔断")):
        outcome = _classify_abort_outcome(outcome_s)

    g_trig = bool(g650_s)
    g_won: bool | None = None
    if any(k in g650_s for k in ("win", "won", "true", "命中", "中", "成功")):
        g_won = True
    elif any(k in g650_s for k in ("loss", "lost", "miss", "false", "未中", "失败")):
        g_won = False

    run = ParsedRun(
        run_id=f"community_{seq:04d}",
        sources=["community_log"],
        script_type="community",
        start_ts=ts[:19] if len(ts) >= 19 else "",
        end_ts=ts[:19] if len(ts) >= 19 else "",
        outcome=outcome,
        gamble_650_triggered=g_trig,
        gamble_650_won=g_won,
        f12_coins=f12_coins,
        f12_core_notes=f12_notes,
        panel_score_raw=score,
        score_reconciled=score,
        total_grabs=grabs,
        total_notes=notes,
    )
    for visit_no, c_val in ((1, f5_coins), (2, f12_coins), (3, f19_coins)):
        if c_val is not None:
            run.shop_visits.append(ShopVisitRecord(visit=visit_no, shop_type="regular", enter_coin=c_val))
    return run


# ---------------------------------------------------------------------------
# 7. Cross-Source Deduplication & Merging
# ---------------------------------------------------------------------------

def merge_and_deduplicate_runs(
    agent_runs: list[ParsedRun] | None = None,
    jsonl_runs: list[ParsedRun] | None = None,
    summary_runs: list[ParsedRun] | None = None,
    ui_runs: list[ParsedRun] | None = None,
    community_runs: list[ParsedRun] | None = None,
) -> list[ParsedRun]:
    """Merge runs across sources without double-counting overlapping timestamps.

    Precedence:
    - Start from `agent_runs` (richest shop shelf 8-slot + OCR coin/refresh/enhance data).
    - Merge `jsonl_runs` into matching `agent_runs` by timestamp overlap (enriching exact
      step-by-step potential spans, shop durations, settlement details, and 650 results),
      or append if no matching `agent_run` exists.
    - Merge `summary_runs` (`*纪录日志.txt`) into matching completed runs by `end_ts` (±60s),
      enriching reconciled `StarTowerBuildRank` scores, exact notes, harmony levels, grabs.
    - Only add `ui_runs` that do NOT overlap any existing run (±90s) as fallback coverage.
    - Always append `community_runs` (deduplicated against existing exact timestamp+score).
    """
    merged: list[ParsedRun] = list(agent_runs or [])

    def _find_match(cand: ParsedRun, *, end_only: bool = False, tol_sec: float = 75.0) -> ParsedRun | None:
        ct0 = _parse_ts(cand.start_ts)
        ct1 = _parse_ts(cand.end_ts)
        if ct1 is None and ct0 is None:
            return None
        best: tuple[float, ParsedRun] | None = None
        for existing in merged:
            et0 = _parse_ts(existing.start_ts)
            et1 = _parse_ts(existing.end_ts)
            if et0 is None and et1 is None:
                continue
            if end_only:
                if ct1 is not None and et1 is not None:
                    diff = abs((ct1 - et1).total_seconds())
                    if diff <= tol_sec and (best is None or diff < best[0]):
                        best = (diff, existing)
            else:
                # Overlap or close end_ts match
                if ct1 is not None and et1 is not None:
                    end_diff = abs((ct1 - et1).total_seconds())
                    if end_diff <= tol_sec:
                        if best is None or end_diff < best[0]:
                            best = (end_diff, existing)
                        continue
                if ct0 is not None and ct1 is not None and et0 is not None and et1 is not None:
                    overlap_start = max(ct0, et0)
                    overlap_end = min(ct1, et1)
                    if (overlap_end - overlap_start).total_seconds() >= 10.0:
                        mid_diff = abs(((ct0 + (ct1 - ct0) / 2) - (et0 + (et1 - et0) / 2)).total_seconds())
                        if best is None or mid_diff < best[0]:
                            best = (mid_diff, existing)
        return best[1] if best is not None else None

    # Merge JSONL traces into agent runs
    for jr in jsonl_runs or []:
        target = _find_match(jr, tol_sec=60.0)
        if target is None:
            merged.append(jr)
            continue
        if "jsonl_trace" not in target.sources:
            target.sources.append("jsonl_trace")
        # JSONL has authoritative start/end timestamps & step-level potential metrics & settlement
        if jr.start_ts and (not target.start_ts or jr.start_ts < target.start_ts):
            target.start_ts = jr.start_ts
        if jr.end_ts and (not target.end_ts or jr.end_ts > target.end_ts):
            target.end_ts = jr.end_ts
        if jr.duration_sec is not None:
            target.duration_sec = jr.duration_sec
        if jr.outcome != "unknown" and target.outcome == "unknown":
            target.outcome = jr.outcome
        if jr.gamble_650_triggered:
            target.gamble_650_triggered = True
        if jr.gamble_650_won is not None and target.gamble_650_won is None:
            target.gamble_650_won = jr.gamble_650_won
        if jr.gamble_650_adv_pct is not None and target.gamble_650_adv_pct is None:
            target.gamble_650_adv_pct = jr.gamble_650_adv_pct
        if jr.f12_status is not None:
            target.f12_status = jr.f12_status
        if jr.f12_coins is not None and target.f12_coins is None:
            target.f12_coins = jr.f12_coins
        if jr.f12_core_notes is not None and target.f12_core_notes is None:
            target.f12_core_notes = jr.f12_core_notes
        if jr.f12_core_grabs is not None and target.f12_core_grabs is None:
            target.f12_core_grabs = jr.f12_core_grabs
        if jr.f1_coin_observed is not None and target.f1_coin_observed is None:
            target.f1_coin_observed = jr.f1_coin_observed
        # Prefer JSONL potential metrics (exact per-roll structured candidates)
        if jr.potential_metrics.total_picks > 0:
            target.potential_metrics = jr.potential_metrics
        # Enrich shop durations & enter coins from JSONL while preserving agent 8-slot pages
        t_shops = {sh.visit: sh for sh in target.shop_visits}
        for jsh in jr.shop_visits:
            if jsh.visit in t_shops:
                tsh = t_shops[jsh.visit]
                if jsh.duration_sec is not None:
                    tsh.duration_sec = jsh.duration_sec
                if jsh.enter_coin is not None and tsh.enter_coin is None:
                    tsh.enter_coin = jsh.enter_coin
                if jsh.exit_coin is not None and tsh.exit_coin is None:
                    tsh.exit_coin = jsh.exit_coin
                if jsh.skipped_for_abort:
                    tsh.skipped_for_abort = True
            else:
                target.shop_visits.append(jsh)
        for seg, ref_c in jr.inter_shop_pot_refreshes.items():
            if seg not in target.inter_shop_pot_refreshes:
                target.inter_shop_pot_refreshes[seg] = ref_c
        # Prefer JSONL events if richer (includes stage ordering & choices)
        if len(jr.events) >= len(target.events):
            target.events = jr.events
        # Settlement enrichment
        if jr.score_reconciled is not None:
            target.score_reconciled = jr.score_reconciled
            target.panel_score_raw = jr.panel_score_raw
        if jr.record_level is not None:
            target.record_level = jr.record_level
        if jr.total_grabs is not None:
            target.total_grabs = jr.total_grabs
        if jr.total_notes is not None:
            target.total_notes = jr.total_notes
        if jr.harmony_level_sum is not None:
            target.harmony_level_sum = jr.harmony_level_sum
        if jr.notes_by_id:
            target.notes_by_id = jr.notes_by_id

    # Merge settlement record summary logs
    for sr in summary_runs or []:
        target = _find_match(sr, end_only=True, tol_sec=90.0)
        if target is None:
            merged.append(sr)
            continue
        if "record_summary" not in target.sources:
            target.sources.append("record_summary")
        target.outcome = "completed"
        if sr.record_level is not None:
            target.record_level = sr.record_level
        if sr.panel_score_raw is not None:
            target.panel_score_raw = sr.panel_score_raw
        if sr.score_reconciled is not None:
            target.score_reconciled = sr.score_reconciled
        if sr.total_grabs is not None:
            target.total_grabs = sr.total_grabs
        if sr.total_notes is not None:
            target.total_notes = sr.total_notes
        if sr.harmony_level_sum is not None:
            target.harmony_level_sum = sr.harmony_level_sum
        if sr.notes_by_id:
            target.notes_by_id = sr.notes_by_id
        if sr.gamble_650_won is True and target.gamble_650_won is None:
            target.gamble_650_triggered = True
            target.gamble_650_won = True

    # Add non-overlapping UI monitor runs (only if outside agent/jsonl coverage)
    for ur in ui_runs or []:
        if _find_match(ur, tol_sec=90.0) is None:
            merged.append(ur)

    # Add community runs (deduplicate only exact timestamp + score duplicates)
    existing_keys = {
        (r.end_ts, r.score_reconciled)
        for r in merged
        if r.end_ts and r.score_reconciled is not None
    }
    for cr in community_runs or []:
        key = (cr.end_ts, cr.score_reconciled)
        if cr.end_ts and cr.score_reconciled is not None and key in existing_keys:
            continue
        merged.append(cr)

    merged.sort(key=lambda r: (r.start_ts or r.end_ts or "", r.run_id))
    return merged


# ---------------------------------------------------------------------------
# High-Level Orchestrator & CLI
# ---------------------------------------------------------------------------

def collect_and_parse(
    *,
    agent_log_dir: Path | None = None,
    ui_log_dir: Path | None = None,
    maafw_log_dir: Path | None = None,
    jsonl_files: Iterable[Path] = (),
    summary_files: Iterable[Path] = (),
    community_dir: Path | None = None,
    catalog_path: Path | None = None,
    cn_archive_path: Path | None = None,
) -> dict[str, Any]:
    """Collect, parse, and deduplicate all supplied Tower 8 log sources."""
    pot_to_tk = load_potential_to_trekker_map(catalog_path)
    pot_to_rar = load_potential_rarity_map(cn_archive_path, catalog_path=catalog_path)

    agent_runs: list[ParsedRun] = []
    if agent_log_dir is not None and Path(agent_log_dir).exists():
        agent_files = sorted(Path(agent_log_dir).glob("*.log"))
        agent_runs = parse_agent_logs(agent_files, pot_to_trekker=pot_to_tk, pot_to_rarity=pot_to_rar)

    jsonl_runs = parse_jsonl_traces(jsonl_files, pot_to_trekker=pot_to_tk, pot_to_rarity=pot_to_rar)
    summary_runs = parse_record_summary_logs(summary_files)

    ui_runs: list[ParsedRun] = []
    if ui_log_dir is not None and Path(ui_log_dir).exists():
        ui_files = sorted(Path(ui_log_dir).glob("log-*.log"))
        ui_runs = parse_ui_logs(ui_files)

    community_runs: list[ParsedRun] = []
    if community_dir is not None and Path(community_dir).exists():
        community_runs = parse_community_logs(
            Path(community_dir),
            pot_to_trekker=pot_to_tk,
            pot_to_rarity=pot_to_rar,
        )

    maafw_stats: dict[str, Any] = {}
    if maafw_log_dir is not None and Path(maafw_log_dir).exists():
        mf_files = sorted(Path(maafw_log_dir).glob("maafw*.log*"))
        maafw_stats = parse_maafw_logs(mf_files)

    merged = merge_and_deduplicate_runs(
        agent_runs=agent_runs,
        jsonl_runs=jsonl_runs,
        summary_runs=summary_runs,
        ui_runs=ui_runs,
        community_runs=community_runs,
    )

    return {
        "runs": merged,
        "maafw_summary": maafw_stats,
        "raw_counts": {
            "agent_runs": len(agent_runs),
            "jsonl_runs": len(jsonl_runs),
            "summary_runs": len(summary_runs),
            "ui_runs": len(ui_runs),
            "community_runs": len(community_runs),
            "merged_dedup_runs": len(merged),
        },
    }


def _build_cli() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Parse and deduplicate Tower 8 run logs.")
    p.add_argument("--agent-dir", type=Path, default=None, help="Directory of Python agent logs (debug/agent/*.log)")
    p.add_argument("--ui-dir", type=Path, default=None, help="Directory of MFAAvalonia UI logs (logs/log-*.log)")
    p.add_argument("--maafw-dir", type=Path, default=None, help="Directory of MaaFw logs (debug/maafw*.log*)")
    p.add_argument("--jsonl", type=Path, action="append", default=[], help="Structured JSONL trace file(s)")
    p.add_argument("--summary", type=Path, action="append", default=[], help="Record summary text log file(s)")
    p.add_argument("--community-dir", type=Path, default=None, help="Community logs directory (StellaSoraAutoTower-Logs format)")
    p.add_argument("--catalog", type=Path, default=None, help="Optional tower8_trekker_catalog.json path")
    p.add_argument("--cn-dir", type=Path, default=None, help="Optional CN unpacked data dir (for potential rarity lookup)")
    p.add_argument("--out", type=Path, default=None, help="Optional output JSON path for parsed runs")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_cli().parse_args(argv)
    result = collect_and_parse(
        agent_log_dir=args.agent_dir,
        ui_log_dir=args.ui_dir,
        maafw_log_dir=args.maafw_dir,
        jsonl_files=args.jsonl,
        summary_files=args.summary,
        community_dir=args.community_dir,
        catalog_path=args.catalog,
        cn_archive_path=args.cn_dir,
    )
    runs: list[ParsedRun] = result["runs"]
    payload = {
        "raw_counts": result["raw_counts"],
        "maafw_summary": result["maafw_summary"],
        "runs": [r.to_dict() for r in runs],
    }
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["raw_counts"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
