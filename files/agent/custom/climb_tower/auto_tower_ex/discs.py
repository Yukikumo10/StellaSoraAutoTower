"""主秘纹与 6 组协奏阈值解析（预设码直读 / 开打前零点击 / 背包兜底）。"""

from __future__ import annotations

import re
from collections.abc import Mapping
from difflib import SequenceMatcher
from types import MappingProxyType
from typing import Any

from maa.context import Context

from . import get_u650_logger
from .preset import MELODY_ID_TO_CN, _normalize_lang, load_trekker_catalog
from .screen import _ocr_region
from .state import SETUP_MAIN_DISC_ROIS, Universal650State

logger = get_u650_logger()

HARMONY_OVERRIDE_BOOST = "boost"
HARMONY_OVERRIDE_SUPPRESS = "suppress"
HARMONY_OVERRIDE_MODES: frozenset[str] = frozenset((
    HARMONY_OVERRIDE_BOOST,
    HARMONY_OVERRIDE_SUPPRESS,
))
HARMONY_WEIGHT_BOOST = 4
HARMONY_WEIGHT_SUPPRESS = -2

_HARMONY_NORM_RE = re.compile(r"[\s·•,，。!！?？：:（）()\-_~～「」『』'\"’【】\[\]★↓↑]")
_OVERRIDE_MODE_WORD_RE = r"(?:boost|up|high|\+1|4|提权|优先|suppress|lv1|low|down|-1|-2|只开1级|只开一级|压低)"
_OVERRIDE_SUFFIX_COMMA_RE = re.compile(
    rf"([:：]\s*{_OVERRIDE_MODE_WORD_RE})\s*[,，]+",
    re.IGNORECASE,
)
_OVERRIDE_PREFIX_COMMA_RE = re.compile(
    rf"[,，]+\s*(?=[+＋\-－★↓↑]|{_OVERRIDE_MODE_WORD_RE}\s*[:：])",
    re.IGNORECASE,
)
_KNOWN_OVERRIDE_NORM_KEYS_CACHE: frozenset[str] | None = None


def normalize_harmony_key(text: str) -> str:
    """归一化协奏名或主秘纹名，忽略空白与常见标点符号以便跨入口稳定匹配。"""
    return _HARMONY_NORM_RE.sub("", str(text or "")).lower()


def _known_override_norm_keys() -> frozenset[str]:
    """返回合并底表中所有五语主秘纹名与协奏名的归一化集合，用于区分名称内置逗号与分隔符逗号。"""
    global _KNOWN_OVERRIDE_NORM_KEYS_CACHE
    if _KNOWN_OVERRIDE_NORM_KEYS_CACHE is not None:
        return _KNOWN_OVERRIDE_NORM_KEYS_CACHE
    keys: set[str] = set()
    try:
        disc_by_id, _, cn_map = _load_merged_disc_rules()
        for obj in list(disc_by_id.values()) + list(cn_map.values()):
            if not isinstance(obj, dict):
                continue
            for fld in ("name_zh", "name_ja"):
                val = obj.get(fld)
                if val:
                    nk = normalize_harmony_key(str(val))
                    if nk:
                        keys.add(nk)
            names = obj.get("names")
            if isinstance(names, dict):
                for val in names.values():
                    if val:
                        nk = normalize_harmony_key(str(val))
                        if nk:
                            keys.add(nk)
    except Exception:
        pass
    _KNOWN_OVERRIDE_NORM_KEYS_CACHE = frozenset(keys)
    return _KNOWN_OVERRIDE_NORM_KEYS_CACHE


def _normalize_override_mode(raw_mode: Any) -> str | None:
    mode = str(raw_mode or "").strip().lower()
    if mode in ("boost", "up", "high", "+1", "4", "提权", "优先"):
        return HARMONY_OVERRIDE_BOOST
    if mode in ("suppress", "lv1", "low", "down", "-1", "-2", "只开1级", "只开一级", "压低"):
        return HARMONY_OVERRIDE_SUPPRESS
    return None


def _parse_single_override_token(tok: str) -> tuple[str, str, bool]:
    """解析单个调权片段，返回 ``(mode, name_part, has_explicit_mode)``。"""
    s = tok.strip()
    if ":" in s or "：" in s:
        for sep in (":", "："):
            if sep not in s:
                continue
            left, right = [p.strip() for p in s.split(sep, 1)]
            left_mode = _normalize_override_mode(left)
            if left_mode is not None and right:
                return left_mode, right, True
            r_left, r_right = [p.strip() for p in s.rsplit(sep, 1)]
            right_mode = _normalize_override_mode(r_right)
            if right_mode is not None and r_left:
                return right_mode, r_left, True

    if s[0] in "+＋↑":
        return HARMONY_OVERRIDE_BOOST, s[1:].strip(), True
    if s[0] in "-－↓":
        return HARMONY_OVERRIDE_SUPPRESS, s[1:].strip(), True
    if s[0] == "★":
        # 真实秘纹名（如「★~嘭嘭少女~★」「★Bam Bam Girl★」）首尾皆带 ★，保留原名；
        # 仅首字符带 ★ 的简写（如「★红枫漫舞」）按提权前缀剥离。
        if s.endswith("★") and len(s) >= 2:
            return HARMONY_OVERRIDE_BOOST, s, False
        return HARMONY_OVERRIDE_BOOST, s[1:].strip(), True
    return HARMONY_OVERRIDE_BOOST, s, False


def _partition_known_comma_tokens(tok: str, known_keys: frozenset[str]) -> list[str] | None:
    """将含逗号的片段按原分隔符切分为若干已知秘纹/协奏词条；全部可命中底表时返回切片列表，否则返回 None。"""
    parts = re.split(r"([,，]+)", tok)
    n_atoms = (len(parts) + 1) // 2
    if n_atoms <= 1 or n_atoms > 32:
        return None
    memo: dict[int, list[str] | None] = {}

    def _solve(start: int) -> list[str] | None:
        if start == n_atoms:
            return []
        if start in memo:
            return memo[start]
        for end in range(n_atoms, start, -1):
            seg = "".join(parts[start * 2 : end * 2 - 1]).strip()
            if not seg:
                continue
            _m, cand_name, _exp = _parse_single_override_token(seg)
            if normalize_harmony_key(cand_name) in known_keys:
                rest = _solve(end)
                if rest is not None:
                    res = [seg, *rest]
                    memo[start] = res
                    return res
        memo[start] = None
        return None

    return _solve(0)


def parse_harmony_overrides(raw: Any) -> dict[str, str]:
    """解析协奏手动调权配置，统一返回 ``{名称: "boost" | "suppress"}``。

    支持：
    - ``dict[str, str]`` / ``Iterable[tuple[str, str]]``
    - 文本简写：``+红枫漫舞, -鬼魅香氛``（前缀 ``+``/``★``/``↑`` 或无前缀为提权，``-``/``↓`` 为只开 1 级；
      保留 ``飞吧，笼中鸟`` / ``★~嘭嘭少女~★`` / 韩服带逗号协奏名等真实名称中的内置标点）
    """
    if not raw:
        return {}

    out: dict[str, str] = {}
    norm_to_key: dict[str, str] = {}

    def _put(raw_key: Any, mode: str | None) -> None:
        if mode not in HARMONY_OVERRIDE_MODES:
            return
        # 仅剥离纯符号前缀（不剥离 ★，避免破坏「★~嘭嘭少女~★」等官方名称）
        clean_key = str(raw_key or "").strip().lstrip("+＋-－↓↑").strip()
        norm_k = normalize_harmony_key(clean_key)
        if not clean_key or not norm_k:
            return
        prev_key = norm_to_key.get(norm_k)
        if prev_key is not None and prev_key != clean_key:
            out.pop(prev_key, None)
        norm_to_key[norm_k] = clean_key
        out[clean_key] = mode

    if isinstance(raw, dict):
        for k, v in raw.items():
            _put(k, _normalize_override_mode(v))
        return out

    if isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                _put(item[0], _normalize_override_mode(item[1]))
            elif isinstance(item, str):
                for k, v in parse_harmony_overrides(item).items():
                    _put(k, v)
        return out

    if isinstance(raw, str):
        for hard_chunk in re.split(r"[;；\n|/]+", raw):
            hc = hard_chunk.strip()
            if not hc:
                continue
            marked = _OVERRIDE_SUFFIX_COMMA_RE.sub(lambda m: f"{m.group(1)}\x00", hc)
            marked = _OVERRIDE_PREFIX_COMMA_RE.sub("\x00", marked)
            for sub in marked.split("\x00"):
                tok = sub.strip(" ,，")
                if not tok:
                    continue
                if "," in tok or "，" in tok:
                    known_keys = _known_override_norm_keys()
                    partitioned = _partition_known_comma_tokens(tok, known_keys)
                    if partitioned:
                        for seg in partitioned:
                            s_mode, s_name, _s_exp = _parse_single_override_token(seg)
                            _put(s_name, s_mode)
                        continue
                    mode, name_part, has_explicit = _parse_single_override_token(tok)
                    if not has_explicit:
                        pieces = [p.strip() for p in re.split(r"[,，]+", tok) if p.strip()]
                        if len(pieces) > 1:
                            for piece in pieces:
                                p_mode, p_name, _p_exp = _parse_single_override_token(piece)
                                _put(p_name, p_mode)
                            continue
                    _put(name_part, mode)
                    continue
                mode, name_part, _has_explicit = _parse_single_override_token(tok)
                _put(name_part, mode)
        return out

    return {}


def format_harmony_overrides_text(overrides: Any) -> str:
    """将协奏调权字典格式化为紧凑文本（``+协奏名, -协奏名``）。"""
    parsed = parse_harmony_overrides(overrides)
    if not parsed:
        return ""
    parts: list[str] = []
    for name, mode in parsed.items():
        prefix = "+" if mode == HARMONY_OVERRIDE_BOOST else "-"
        parts.append(f"{prefix}{name}")
    return ", ".join(parts)

_MERGED_DISC_RULES_CACHE: (
    tuple[
        Any,
        Any,
        tuple[Mapping[int, dict[str, Any]], Mapping[str, Any], Mapping[str, Any]],
    ]
    | None
) = None


def _load_merged_disc_rules() -> tuple[Mapping[int, dict[str, Any]], Mapping[str, Any], Mapping[str, Any]]:
    """合并本体 note_catalog 与本插件自带 tower8_trekker_catalog.json 中的最新秘纹/协奏覆盖层，
    确保即使 MaaStellaSora 本体底表尚未更新新版本秘纹（如「掌间星芒」「谢幕时刻」），通用版也能开局零盲窗直认。"""
    global _MERGED_DISC_RULES_CACHE
    rules_obj: Any = None
    try:
        from custom.climb_tower_neural.note_catalog import load_rules

        rules_obj = load_rules()
    except Exception:
        rules_obj = None

    catalog_obj: Any = None
    try:
        catalog_obj = load_trekker_catalog()
    except Exception:
        catalog_obj = None

    cache_entry = _MERGED_DISC_RULES_CACHE
    if cache_entry is not None and cache_entry[0] is rules_obj and cache_entry[1] is catalog_obj:
        return cache_entry[2]

    disc_by_id: dict[int, dict[str, Any]] = {}
    cg_map: dict[str, Any] = {}
    cn_map: dict[str, Any] = {}

    try:
        rules = rules_obj or {}
        for d in rules.get("discs") or []:
            if d.get("id") is not None:
                disc_by_id[int(d["id"])] = d
        cg_map.update({str(k): v for k, v in (rules.get("concerto_groups") or {}).items()})
        cn_map.update({str(k): v for k, v in (rules.get("concerto_names") or {}).items()})
    except Exception:
        pass

    try:
        overlay = ((catalog_obj or {}).get("disc_catalog") or {})
        for d in overlay.get("discs") or []:
            if d.get("id") is not None:
                did = int(d["id"])
                if did not in disc_by_id:
                    disc_by_id[did] = dict(d)
                else:
                    merged_d = dict(disc_by_id[did])
                    if d.get("names"):
                        merged_d["names"] = dict(d["names"])
                    if d.get("lv90_atk") is not None:
                        merged_d["lv90_atk"] = int(d["lv90_atk"])
                    if d.get("eet") is not None:
                        merged_d["eet"] = int(d["eet"])
                    if d.get("assist_notes"):
                        merged_d["assist_notes"] = {
                            str(mk): int(mv) for mk, mv in d["assist_notes"].items()
                        }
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

    res = (
        MappingProxyType(disc_by_id),
        MappingProxyType(cg_map),
        MappingProxyType(cn_map),
    )
    _MERGED_DISC_RULES_CACHE = (rules_obj, catalog_obj, res)
    return res


def _pick_localized_name(obj: dict[str, Any], lang: str | None = None, fallback: str = "") -> str:
    lg = _normalize_lang(lang if lang is not None else Universal650State.lang)
    names = obj.get("names")
    if isinstance(names, dict) and names.get(lg):
        return str(names[lg]).strip()
    if lg == "jp" and obj.get("name_ja"):
        return str(obj["name_ja"]).strip()
    return str(obj.get("name_zh") or fallback).strip()


def _resolve_disc_from_overlay(text: str, disc_by_id: Mapping[int, dict[str, Any]]) -> dict[str, Any] | None:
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


def _disc_atk_to_harmony_weight(lv90_atk: int | None) -> int:
    """按官方 Lv.90 满级秘纹白值攻击划分通用档位：
    981 限定 5★ -> 3，932 常驻/纪行 5★ -> 2，883 免费/活动 5★ -> 1，654 四星 -> 0；未知回退 1。"""
    atk = int(lv90_atk or 0)
    if atk >= 981:
        return 3
    if atk >= 932:
        return 2
    if atk >= 883:
        return 1
    if atk > 0:
        return 0
    return 1


def _disc_concerto_count(disc: dict[str, Any] | None) -> int:
    if disc is None:
        return 2
    gids = disc.get("secondary_group_ids") or []
    return len(gids) if gids else (1 if 0 < int(disc.get("lv90_atk") or 0) <= 654 else 2)


def _match_discs_aligned(
    disc_names: list[str] | tuple[str, ...] | None,
    n_h: int,
    disc_by_id: Mapping[int, dict[str, Any]],
    disc_ids: list[int] | tuple[int, ...] | None = None,
) -> list[dict[str, Any] | None]:
    """按槽位严格对齐地匹配主秘纹，遇到未知 disc_id 时保留 None 占位避免后续秘纹整体左移。"""
    if not disc_by_id:
        return []
    names_seq = list(disc_names or ())
    matched: list[dict[str, Any] | None] = []
    if disc_ids:
        seen: set[int] = set()
        for slot_i, did in enumerate(disc_ids):
            id_int = int(did)
            if id_int in seen:
                continue
            seen.add(id_int)
            d_obj = disc_by_id.get(id_int)
            if d_obj is None and slot_i < len(names_seq) and names_seq[slot_i]:
                d_obj = _resolve_disc_from_overlay(names_seq[slot_i], disc_by_id)
            matched.append(d_obj)
        # 若调用方来自 _build_harmonies_spec_from_disc_ids（已剔除未知 ID），仅保留已知秘纹以对齐缩短后的 harmonies_spec
        if any(d is None for d in matched):
            known_cnt = sum(_disc_concerto_count(d) for d in matched if d is not None)
            if known_cnt == n_h:
                matched = [d for d in matched if d is not None]
    elif names_seq:
        for nm in names_seq:
            matched.append(_resolve_disc_from_overlay(nm, disc_by_id))
    return matched


def resolve_concerto_slot_metadata(
    harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]],
    *,
    disc_names: list[str] | tuple[str, ...] | None = None,
    disc_ids: list[int] | tuple[int, ...] | None = None,
) -> tuple[list[int], list[frozenset[str]], list[frozenset[str]]]:
    """为 ``harmonies_spec`` 中每条协奏解析真实所属主秘纹下标及五语别名集合。

    返回 ``(disc_indices, concerto_aliases_by_idx, disc_aliases_by_idx)``。
    """
    n_h = len(harmonies_spec)
    if n_h <= 0:
        return [], [], []
    disc_by_id, _, cn_map = _load_merged_disc_rules()
    matched_discs = _match_discs_aligned(disc_names, n_h, disc_by_id, disc_ids=disc_ids)
    names_seq = list(disc_names or ())

    disc_indices: list[int] = [-1] * n_h
    concerto_aliases_by_idx: list[set[str]] = [set() for _ in range(n_h)]
    disc_aliases_by_idx: list[set[str]] = [set() for _ in range(n_h)]

    for idx, (h_name, _rows) in enumerate(harmonies_spec):
        nk = normalize_harmony_key(h_name)
        if nk:
            concerto_aliases_by_idx[idx].add(nk)

    cursor = 0
    for slot_i, d in enumerate(matched_discs):
        raw_dname = names_seq[slot_i] if slot_i < len(names_seq) else ""
        d_keys: set[str] = set()
        if raw_dname:
            nk = normalize_harmony_key(raw_dname)
            if nk:
                d_keys.add(nk)
        if d is not None:
            for fld in ("name_zh", "name_ja"):
                if d.get(fld):
                    nk = normalize_harmony_key(str(d[fld]))
                    if nk:
                        d_keys.add(nk)
            if isinstance(d.get("names"), dict):
                for val in d["names"].values():
                    if val:
                        nk = normalize_harmony_key(str(val))
                        if nk:
                            d_keys.add(nk)
            gids = d.get("secondary_group_ids") or []
            cnt = _disc_concerto_count(d)
            for off in range(cnt):
                if cursor + off >= n_h:
                    break
                disc_indices[cursor + off] = slot_i
                disc_aliases_by_idx[cursor + off].update(d_keys)
                if off < len(gids):
                    nm_obj = cn_map.get(str(gids[off])) or {}
                    if isinstance(nm_obj, dict):
                        for fld in ("name_zh", "name_ja"):
                            if nm_obj.get(fld):
                                nk = normalize_harmony_key(str(nm_obj[fld]))
                                if nk:
                                    concerto_aliases_by_idx[cursor + off].add(nk)
                        if isinstance(nm_obj.get("names"), dict):
                            for val in nm_obj["names"].values():
                                if val:
                                    nk = normalize_harmony_key(str(val))
                                    if nk:
                                        concerto_aliases_by_idx[cursor + off].add(nk)
            cursor += cnt
        else:
            for off in range(2):
                if cursor + off < n_h:
                    disc_indices[cursor + off] = slot_i
                    disc_aliases_by_idx[cursor + off].update(d_keys)
            cursor += 2

    return (
        disc_indices,
        [frozenset(s) for s in concerto_aliases_by_idx],
        [frozenset(s) for s in disc_aliases_by_idx],
    )


def _infer_harmony_weights(
    disc_names: list[str],
    harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]],
    disc_ids: list[int] | tuple[int, ...] | None = None,
) -> list[int]:
    """根据已识别的主秘纹（优先 ID，其次五语名称）从合并底表推导每条协奏的通用档位权重."""
    n_h = len(harmonies_spec)
    if n_h <= 0:
        return []
    disc_by_id, _, _ = _load_merged_disc_rules()
    if not disc_by_id:
        return [1] * n_h

    matched_discs = _match_discs_aligned(disc_names, n_h, disc_by_id, disc_ids=disc_ids)
    weights: list[int] = []
    for d in matched_discs:
        if d is None:
            weights.extend([1, 1])
            continue
        w = _disc_atk_to_harmony_weight(d.get("lv90_atk"))
        weights.extend([w] * _disc_concerto_count(d))

    if len(weights) == n_h:
        return weights
    if len(weights) > n_h:
        return weights[:n_h]
    return weights + [1] * (n_h - len(weights))


def apply_harmony_overrides(
    harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]],
    base_weights: list[int] | tuple[int, ...],
    overrides: Any,
    *,
    disc_names: list[str] | tuple[str, ...] | None = None,
    disc_ids: list[int] | tuple[int, ...] | None = None,
) -> list[int]:
    """在自动白值档位基础上叠加用户手动三档协奏调权（提权=4 / 默认=原档位 / 只开1级=-2）。

    优先按协奏名称精确匹配；若旧版无秘纹预设码按主秘纹名填写，也可命中该秘纹名下的协奏。
    """
    n_h = len(harmonies_spec)
    if n_h <= 0:
        return []
    out = [int(base_weights[i]) if i < len(base_weights) else 1 for i in range(n_h)]
    parsed = parse_harmony_overrides(overrides)
    if not parsed:
        return out

    norm_overrides: dict[str, str] = {
        normalize_harmony_key(k): mode
        for k, mode in parsed.items()
        if normalize_harmony_key(k)
    }
    if not norm_overrides:
        return out

    _disc_indices, concerto_aliases_by_idx, disc_aliases_by_idx = resolve_concerto_slot_metadata(
        harmonies_spec,
        disc_names=disc_names,
        disc_ids=disc_ids,
    )

    for idx, (h_name, _rows) in enumerate(harmonies_spec):
        mode: str | None = None
        h_norm = normalize_harmony_key(h_name)
        if h_norm and h_norm in norm_overrides:
            mode = norm_overrides[h_norm]
        if mode is None:
            for alias in concerto_aliases_by_idx[idx]:
                if alias in norm_overrides:
                    mode = norm_overrides[alias]
                    break
        if mode is None:
            for d_alias in disc_aliases_by_idx[idx]:
                if d_alias in norm_overrides:
                    mode = norm_overrides[d_alias]
                    break
        if mode == HARMONY_OVERRIDE_BOOST:
            out[idx] = HARMONY_WEIGHT_BOOST
        elif mode == HARMONY_OVERRIDE_SUPPRESS:
            out[idx] = HARMONY_WEIGHT_SUPPRESS
    return out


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
        disc_ids: list[int] = []
        for d in (bag_info.get("main_discs") or []):
            raw_txt = str(d.get("text") or "").strip()
            did = d.get("id")
            if did is None and raw_txt:
                resolved = _resolve_disc_from_overlay(raw_txt, disc_by_id)
                if resolved and resolved.get("id") is not None:
                    did = int(resolved["id"])
            if did is not None and int(did) in disc_by_id:
                disc_ids.append(int(did))
                disc_names.append(_pick_localized_name(disc_by_id[int(did)], lg, fallback=str(d.get("name_zh") or raw_txt or "")))
            else:
                disc_names.append((d.get("name_zh") or raw_txt or f"秘纹#{d.get('slot', '?')}").strip())

        harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]] = []
        if len(disc_ids) == 3:
            matched_names, matched_harmonies = _build_harmonies_spec_from_disc_ids(disc_ids, lang=lg)
            if len(matched_names) == 3 and matched_harmonies:
                disc_names = matched_names
                harmonies_spec = matched_harmonies
        if not harmonies_spec:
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
            Universal650State.set_discovered_concertos(
                disc_names,
                harmonies_spec,
                disc_ids=disc_ids if len(disc_ids) == len(disc_names) else None,
            )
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
