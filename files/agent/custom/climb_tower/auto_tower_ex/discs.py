"""主秘纹与 6 组协奏阈值解析（预设码直读 / 开打前零点击 / 背包兜底）。"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

from maa.context import Context

from . import get_u650_logger
from .preset import MELODY_ID_TO_CN, _normalize_lang, load_trekker_catalog
from .screen import _ocr_region
from .state import SETUP_MAIN_DISC_ROIS, Universal650State

logger = get_u650_logger()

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

    matched_discs: list[dict[str, Any] | None] = []
    if disc_ids:
        seen: set[int] = set()
        for did in disc_ids:
            id_int = int(did)
            if id_int in seen or id_int not in disc_by_id:
                continue
            seen.add(id_int)
            matched_discs.append(disc_by_id[id_int])
    if not matched_discs and disc_names:
        for nm in disc_names:
            matched_discs.append(_resolve_disc_from_overlay(nm, disc_by_id))

    weights: list[int] = []
    for d in matched_discs:
        if d is None:
            weights.extend([1, 1])
            continue
        w = _disc_atk_to_harmony_weight(d.get("lv90_atk"))
        gids = d.get("secondary_group_ids") or []
        cnt = len(gids) if gids else (1 if 0 < int(d.get("lv90_atk") or 0) <= 654 else 2)
        weights.extend([w] * cnt)

    if len(weights) == n_h:
        return weights
    if len(weights) > n_h:
        return weights[:n_h]
    return weights + [1] * (n_h - len(weights))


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
            did = d.get("id")
            if did is not None and int(did) in disc_by_id:
                disc_ids.append(int(did))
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
