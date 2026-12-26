"""Team & preset loader, StarTowerBuildRank scoring, and benchmark preset catalog.

Directly invokes production ``auto_tower_ex.preset.decode_share_code``,
``build_priority_list_from_decoded``, and ``auto_tower_ex.discs`` so team roles,
T0/T1 heart-mark splits, Lv.1+♥ mandatory unlocks, substitutes, and 6-concerto
thresholds match live AutoTowerEX runs with zero drift.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .adapter import bootstrap_auto_tower_ex

# Official CN StarTowerBuildRank.json: (rank_level, min_build_score, atk_bonus)
BUILD_RANK_TABLE: tuple[tuple[int, int, int], ...] = (
    (1, 0, 50),
    (2, 200, 65),
    (3, 500, 80),
    (4, 1000, 95),
    (5, 1500, 110),
    (6, 2300, 125),
    (7, 2640, 140),
    (8, 2980, 155),
    (9, 3320, 170),
    (10, 3660, 185),
    (11, 4000, 237),
    (12, 4180, 297),
    (13, 4360, 357),
    (14, 4540, 462),
    (15, 4720, 731),
    (16, 4900, 791),
    (17, 5080, 836),
    (18, 5260, 851),
    (19, 5440, 866),
    (20, 5620, 1054),
    (21, 5800, 1457),   # Auto-lock threshold
    (22, 6120, 1472),
    (23, 6440, 1487),
    (24, 6760, 1502),
    (25, 7080, 2466),   # +964 ATK cliff
    (26, 7400, 2481),
    (27, 7720, 2496),
    (28, 8040, 2511),
    (29, 8360, 2526),
    (30, 8680, 2541),
    (31, 9000, 3136),   # Rainbow +595 ATK cliff
    (32, 9330, 3151),
    (33, 9660, 3166),
    (34, 9990, 3181),
    (35, 10320, 3196),
    (36, 10650, 3211),
    (37, 10980, 3226),
    (38, 11310, 3241),
    (39, 11640, 3256),
    (40, 12000, 3275),
)

AUTO_LOCK_SCORE = 5800
LV25_CLIFF_SCORE = 7080
RAINBOW_CLIFF_SCORE = 9000

NON_ELEMENT_MELODIES: tuple[str, ...] = (
    "melody_of_pummel",
    "melody_of_luck",
    "melody_of_ultimate",
    "melody_of_skill",
    "melody_of_burst",
    "melody_of_focus",
    "melody_of_stamina",
)

ELEMENT_MELODIES: tuple[str, ...] = (
    "melody_of_aqua",
    "melody_of_ignis",
    "melody_of_terra",
    "melody_of_ventus",
    "melody_of_lux",
    "melody_of_umbra",
)

# Element-matched 5-star Main Disc trios (6 concertos) used for 27B codes without disc IDs
DEFAULT_ELEMENT_DISCS: dict[str, tuple[int, int, int]] = {
    "光": (214066, 214038, 214051),  # 指引前路的启明星 / 波光漫游 / 星之所向 (4 core notes)
    "水": (214008, 214061, 214055),  # 飞越青空 / 睡前童话 / 浮光掠影 (4 core notes)
    "暗": (214004, 214006, 214012),  # 仙踪良梦 / 魔女的秋千 / 狼贪虎视 (5 core notes)
    "火": (214070, 214029, 214053),  # 乐在其中 / 猫之珍藏 / 欢聚时刻 (5 core notes)
    "风": (214072, 214073, 214063),  # 掌间星芒 / 谢幕时刻 / 回到夏日的出口 (6 core notes)
    "地": (214037, 214054, 214036),  # 抓住传说 / 微小的乐园 / 迷途的朝圣者 (5 core notes)
}


def encode_share_code(
    cids: list[int] | tuple[int, int, int],
    blocks: list[tuple[list[int] | tuple[int, ...], list[int] | tuple[int, ...]]],
    *,
    main_disc_ids: list[int] | tuple[int, ...] | None = None,
    assist_disc_ids: list[int] | tuple[int, ...] | None = None,
    note_targets: list[tuple[int, int]] | tuple[tuple[int, int], ...] | None = None,
    heart_marks: list[list[int] | tuple[int, ...]] | None = None,
) -> str:
    """Encode a valid 27B (v1) or 59B+ (v2 with discs, optional note targets & heart-marks) ShareCode."""
    if len(cids) != 3 or len(blocks) != 3:
        raise ValueError("ShareCode requires exactly 3 trekker IDs and 3 potential blocks")
    header = b"".join(int(cid).to_bytes(4, "big") for cid in cids)
    total_bits = 0
    for pinks, norm_lvs in blocks:
        if len(norm_lvs) != 12:
            raise ValueError(f"Expected 12 regular potential target levels, got {len(norm_lvs)}")
        blk = 0
        for pi in pinks:
            if 0 <= int(pi) < 4:
                blk |= 1 << (39 - int(pi))
        for j, lv in enumerate(norm_lvs):
            blk |= (int(lv) & 0x7) << (36 - (j + 1) * 3)
        total_bits = (total_bits << 40) | blk
    payload = header + total_bits.to_bytes(15, "big")

    if (
        main_disc_ids is not None
        or assist_disc_ids is not None
        or note_targets is not None
        or heart_marks is not None
    ):
        m_ids = list(main_disc_ids or [])[:3]
        while len(m_ids) < 3:
            m_ids.append(0)
        a_ids = list(assist_disc_ids or [])[:3]
        while len(a_ids) < 3:
            a_ids.append(0)
        nt_rows = [(int(nid), max(0, min(255, int(cnt)))) for nid, cnt in (note_targets or ())]
        nt_bytes = bytes([len(nt_rows)]) + b"".join(
            nid.to_bytes(4, "big") + bytes([cnt]) for nid, cnt in nt_rows
        )
        mark_val = 0
        if heart_marks is not None:
            for t_idx in range(min(3, len(heart_marks))):
                for j in heart_marks[t_idx]:
                    if 0 <= int(j) < 12:
                        bit_pos = 4 + (2 - t_idx) * 12 + (11 - int(j))
                        mark_val |= 1 << bit_pos
        ext = (
            bytes([0xB7])
            + b"".join(int(d).to_bytes(4, "big") for d in m_ids)
            + b"".join(int(d).to_bytes(4, "big") for d in a_ids)
            + nt_bytes
            + bytes([0xC5])
            + mark_val.to_bytes(5, "big")
        )
        payload += ext

    return base64.b64encode(payload).decode("ascii")


# 4 Built-in benchmark presets spanning hypercarry, water 5/5/3, dark 5-note, and balanced 4/4/4
_DARK_5NOTE_CODE = encode_share_code(
    [110, 142, 135],  # 翡冷翠 (Main), 珂赛特 (Assist1), 雾语 (Assist2)
    [
        ([0, 1], [6, 6, 6, 6, 6, 2, 0, 0, 0, 0, 0, 0]),  # Main: 5 Lv.6 + 1 sub
        ([0, 1], [6, 6, 6, 6, 3, 0, 0, 0, 0, 0, 0, 0]),  # Assist1: 4 Lv.6 + 1 sub
        ([0, 1], [6, 6, 6, 6, 1, 0, 0, 0, 0, 0, 0, 0]),  # Assist2: 4 Lv.6 + 1 sub
    ],
    main_disc_ids=[214004, 214006, 214012],  # 仙踪良梦 / 魔女的秋千 / 狼贪虎视 -> 5 core notes
    heart_marks=[[0, 1, 2], [0, 1], [0, 1]],
)

BENCHMARK_PRESETS: dict[str, dict[str, Any]] = {
    "light_721": {
        "name": "Light 7/2/1 Hypercarry (尘沙源初/火垂/缇莉娅)",
        "code": "AAAAogAAAHMAAABrzbADZYbJgAAMAGwIABAA",
        "description": "27B Light hypercarry (7/2/1 cores) testing 8/7/7 padding and hypercarry logic.",
        "forbidden": (),
    },
    "water_553": {
        "name": "Water 5/5/3 Standard (艾蕾/薇洛盛夏/多娜)",
        "code": "AAAAiwAAAKAAAACCzbADAAYwBsBsBs2ABIwA",
        "description": "27B 13-core Water meta build (5/5/3) with 4 core notes and 2 assist substitutes.",
        "forbidden": ("拼刃横扫",),
    },
    "dark_5note": {
        "name": "Dark 5-Note High-Concerto (翡冷翠/珂赛特/雾语)",
        "code": _DARK_5NOTE_CODE,
        "description": "59B 13-core Dark build (5/4/4) with 3 Dark discs requiring 5 core notes + ♥ T0/T1 split.",
        "forbidden": (),
    },
    "balanced_444": {
        "name": "Balanced 4/4/4 Fire 59B (猫眼/枫/紫槿)",
        "code": "AAAAcgAAAHkAAAB+MAbB7ADNsAMAAMwGGAGBtwADRDYAA0QNAANEJQAAAAAAAAAAAAAAAADFAQAAAAA=",
        "description": "59B 12-core Fire balanced build (4/4/4) with 3 Fire discs and ♥ T0 core priority.",
        "forbidden": (),
    },
}


@dataclass(frozen=True)
class SimTrekkerSpec:
    slot: int
    role: str
    id: int
    name: str
    element: str
    element_melody: str
    pink_cores: tuple[str, ...]
    all_pink_cores: tuple[str, ...]
    all_normals: tuple[str, ...]
    lv6_cores: tuple[str, ...]
    lv6_t0: tuple[str, ...]
    lv6_t1: tuple[str, ...]
    lv1_must_have: tuple[str, ...]
    optionals: tuple[tuple[str, int], ...]
    heart_marked: tuple[str, ...]
    kind_cap: int
    rare_normals: frozenset[str] = field(default_factory=frozenset)
    dps_weights: dict[str, float] = field(default_factory=dict)
    opt_weights: dict[str, float] = field(default_factory=dict)


@dataclass
class SimTeamSpec:
    code: str
    lang: str
    name: str
    element: str
    master_melody: str
    main_trekker: str
    trekkers: tuple[SimTrekkerSpec, SimTrekkerSpec, SimTrekkerSpec]
    decoded_preset: dict[str, Any]
    priority_list: list[dict[str, Any]]
    forbidden: frozenset[str]
    main_disc_ids: tuple[int, ...]
    main_disc_names: tuple[str, ...]
    harmonies_spec: list[tuple[str, list[tuple[int, dict[str, int]]]]]
    core_note_ids: tuple[str, ...]
    core_note_freq: dict[str, int]
    starting_notes: dict[str, int]
    has_lv6_tier_split: bool
    shape: tuple[int, int, int]
    is_hypercarry_full: bool
    is_hypercarry_light: bool
    total_lv6_targets: int
    total_lv1_must_targets: int
    explicit_disc_ids: tuple[int, ...] = ()
    has_explicit_discs: bool = True
    assist_disc_ids: tuple[int, ...] = ()
    has_explicit_assist_discs: bool = False
    disc_lv90_atks: tuple[int, ...] = ()
    harmony_weights: tuple[int, ...] = ()
    concerto_disc_indices: tuple[int, ...] = ()
    concerto_alias_keys: tuple[frozenset[str], ...] = ()
    concerto_disc_alias_keys: tuple[frozenset[str], ...] = ()

    @property
    def active_melody_pool(self) -> tuple[str, ...]:
        """40101 圣洁的共鸣: matching elemental melody + 7 non-elemental melodies (8 total)."""
        return (self.master_melody, *NON_ELEMENT_MELODIES)


def compute_build_score(
    note_counts: dict[str, int],
    harmony_lv_sum: int,
    regular_pot_lvs: int,
    core_count: int,
) -> int:
    """Exact StarTowerBuildRank score formula from official CN tables.

    ``score = sum(min(99, n)) * 15 + harmony_lv_sum * 120 + regular_pot_lvs * 60 + core_count * 180``
    """
    notes_pts = sum(min(99, max(0, int(v))) for v in note_counts.values()) * 15
    return notes_pts + int(harmony_lv_sum) * 120 + int(regular_pot_lvs) * 60 + int(core_count) * 180


def lookup_build_rank(score: int) -> tuple[int, int]:
    """Map BuildScore to ``(rank_level, atk_bonus)`` via official ``StarTowerBuildRank``."""
    rank_lv, atk_bonus = BUILD_RANK_TABLE[0][0], BUILD_RANK_TABLE[0][2]
    for lv, min_grade, atk in BUILD_RANK_TABLE:
        if score >= min_grade:
            rank_lv, atk_bonus = lv, atk
        else:
            break
    return rank_lv, atk_bonus


def compute_dps_proxy(
    team: SimTeamSpec,
    owned_levels: dict[tuple[str, str], int],
    pink_core_count: int,
    note_counts: dict[str, int],
    harmony_lv_sum: int,
    build_score: int,
) -> float:
    """Physically-grounded Tower 8 DPS index (normalized ~100 at maxed cores + Lv.31).

    Combines:
    - Exact ``StarTowerBuildRank`` ATK cliff factor (Lv.25 +964 ATK, Lv.31 +595 ATK ~+4.5% DPS)
    - Multiplicative core potential completion & T0/Main weighting (including Lv.1+♥ unlocks)
    - Harmony skill levels (~+2.1% marginal value per concerto level) & active note scaling
    """
    _, rank_atk = lookup_build_rank(build_score)
    # Realistic Lv.90 team effective base ATK (~10500) so Lv.31 (+3136) vs Lv.30 (+2541) is ~+4.56%
    base_atk = 10500.0
    atk_mult = (base_atk + float(rank_atk)) / (base_atk + 3136.0)

    # Core potential completion weighted value
    max_weight_sum = 0.0
    cur_weight_sum = 0.0
    bonus_sub_val = 0.0
    forbidden_penalty = 1.0

    for tk in team.trekkers:
        lv6_set = set(tk.lv6_cores)
        must1_set = set(tk.lv1_must_have)
        opt_map = dict(tk.optionals)
        for nm in tk.lv6_cores:
            w = tk.dps_weights.get(nm, 1.0)
            max_weight_sum += w
            lv = min(6, max(0, int(owned_levels.get((tk.name, nm), 0))))
            if lv > 0:
                # Opening Lv.1 delivers 30% unlock value + linear 70% across Lv.1..6
                cur_weight_sum += w * (0.30 + 0.70 * (lv / 6.0))
        for nm in tk.lv1_must_have:
            w = tk.dps_weights.get(nm, 0.85)
            max_weight_sum += w
            if owned_levels.get((tk.name, nm), 0) >= 1:
                cur_weight_sum += w
        for (owner, nm), lv in owned_levels.items():
            if owner != tk.name or lv <= 0:
                continue
            if any(bad in nm for bad in team.forbidden):
                forbidden_penalty *= 0.88
            elif nm not in lv6_set and nm not in must1_set:
                if nm in opt_map:
                    bonus_sub_val += 0.008 * min(6, lv) * (0.6 + 0.1 * opt_map[nm])
                else:
                    bonus_sub_val += 0.002 * min(6, lv)

    core_ratio = (cur_weight_sum / max_weight_sum) if max_weight_sum > 0 else 1.0
    # Missing core levels reduce DPS steeply (0.35 base floor -> 1.00 full core build)
    pot_mult = (0.35 + 0.65 * core_ratio) * (1.0 + min(0.08, bonus_sub_val))

    # Pink cores multiplier (6 pink cores = 1.00)
    pink_mult = 0.82 + 0.03 * min(6, max(0, pink_core_count))

    # Harmonies + Notes multiplier (benchmark reference: ~18 harmony levels + ~220 notes)
    harmony_mult = (1.0 + 0.022 * max(0, harmony_lv_sum)) / (1.0 + 0.022 * 18.0)
    core_note_sum = sum(min(99, max(0, note_counts.get(m, 0))) for m in team.core_note_ids)
    note_mult = (1.0 + 0.0012 * core_note_sum) / (1.0 + 0.0012 * 180.0)

    return round(100.0 * atk_mult * pot_mult * pink_mult * harmony_mult * note_mult * forbidden_penalty, 3)


def compute_harmony_levels(
    team: SimTeamSpec,
    note_counts: dict[str, int],
) -> tuple[int, ...]:
    """Evaluate exact reached level (0..5) for each harmony in ``team.harmonies_spec``."""
    out: list[int] = []
    for _, lv_rows in team.harmonies_spec:
        reached = 0
        for lv, need in lv_rows:
            if all(int(note_counts.get(m, 0)) >= int(req) for m, req in need.items()):
                if int(lv) > reached:
                    reached = int(lv)
        out.append(reached)
    return tuple(out)


def compute_ceiling_dps_index(
    team: SimTeamSpec,
    owned_levels: dict[tuple[str, str], int],
    pink_core_count: int,
    note_counts: dict[str, int],
    build_score: int,
) -> float:
    """Full-white-stat continuous ceiling DPS index (no 0.08 optional cap, tiered harmonies).

    - Uses realistic full account white ATK (~16,500: char + 3 main + 3 assist discs + affinity + emblem)
      so Lv.30->31 (+595 ATK) equals its true ~+3.1% diluted gain and Lv.32+ continues scaling.
    - Scales harmonies by ``lv90_atk`` tier (981 limited >> 932 standard > 883 free > 654 4-star).
    - Rewards retained optional potential levels continuously (no artificial 8% ceiling cap).
    """
    _, rank_atk = lookup_build_rank(build_score)
    full_white_atk = 16500.0
    atk_mult = (full_white_atk + float(rank_atk)) / (full_white_atk + 3136.0)

    max_weight_sum = 0.0
    cur_weight_sum = 0.0
    opt_bonus_val = 0.0
    forbidden_penalty = 1.0

    for tk in team.trekkers:
        lv6_set = set(tk.lv6_cores)
        must1_set = set(tk.lv1_must_have)
        for nm in tk.lv6_cores:
            w = tk.dps_weights.get(nm, 1.0)
            max_weight_sum += w
            lv = min(6, max(0, int(owned_levels.get((tk.name, nm), 0))))
            if lv > 0:
                cur_weight_sum += w * (0.30 + 0.70 * (lv / 6.0))
        for nm in tk.lv1_must_have:
            w = tk.dps_weights.get(nm, 0.85)
            max_weight_sum += w
            if owned_levels.get((tk.name, nm), 0) >= 1:
                cur_weight_sum += w
        for (owner, nm), lv in owned_levels.items():
            if owner != tk.name or lv <= 0:
                continue
            if any(bad in nm for bad in team.forbidden):
                forbidden_penalty *= 0.88
            elif nm not in lv6_set and nm not in must1_set:
                ow = tk.opt_weights.get(nm, 0.0)
                if ow > 0.0:
                    lv_clamped = min(6, lv)
                    # Unlock gives immediate jump + continuous scaling to Lv.6 (uncapped)
                    opt_bonus_val += ow * (0.010 + 0.0085 * lv_clamped)
                else:
                    opt_bonus_val += 0.0012 * min(6, lv)

    core_ratio = (cur_weight_sum / max_weight_sum) if max_weight_sum > 0 else 1.0
    pot_mult = (0.35 + 0.65 * core_ratio) * (1.0 + opt_bonus_val)
    pink_mult = 0.82 + 0.03 * min(6, max(0, pink_core_count))

    # Tiered harmony value: 981(3)->0.028/lv, 932(2)->0.017/lv, 883(1)->0.0075/lv, 654(0)->0.003/lv
    tier_gain_map = {3: 0.028, 2: 0.017, 1: 0.0075, 0: 0.003}
    h_levels = compute_harmony_levels(team, note_counts)
    h_weights = team.harmony_weights if len(team.harmony_weights) == len(h_levels) else (1,) * len(h_levels)
    h_gain = 0.0
    for lv, hw in zip(h_levels, h_weights):
        if lv > 0:
            per_lv = tier_gain_map.get(int(hw), 0.0075)
            # 0->1 unlock carries ~1.25x step; Lv.2..5 each carry 1.0x per_lv
            h_gain += per_lv * (1.25 + max(0, lv - 1))
    harmony_mult = (1.0 + h_gain) / (1.0 + 6.0 * 0.028 * 3.25)

    core_note_sum = sum(min(99, max(0, note_counts.get(m, 0))) for m in team.core_note_ids)
    note_mult = (1.0 + 0.0008 * core_note_sum) / (1.0 + 0.0008 * 180.0)

    return round(100.0 * atk_mult * pot_mult * pink_mult * harmony_mult * note_mult * forbidden_penalty, 3)


def _optional_cn_potential_rarity_map(cn_archive_path: Path | None) -> dict[str, int]:
    """Optionally load CN Item.json rarity (1=rare, 2=common) by potential name if archive exists."""
    if cn_archive_path is None:
        return {}
    root = Path(cn_archive_path)
    item_bin = root / "bin" / "Item.json"
    item_lang = root / "language" / "zh_CN" / "Item.json"
    if not (item_bin.exists() and item_lang.exists()):
        return {}
    try:
        raw_bin = json.loads(item_bin.read_text(encoding="utf-8"))
        raw_lang = json.loads(item_lang.read_text(encoding="utf-8"))
        out: dict[str, int] = {}
        for item_id, row in raw_bin.items():
            rarity = row.get("Rarity")
            if rarity not in (1, 2):
                continue
            nm = raw_lang.get(f"Item.{item_id}.1")
            if nm:
                out[str(nm)] = int(rarity)
        return out
    except Exception:
        return {}


def _build_default_starting_notes(
    master_melody: str,
    core_note_ids: tuple[str, ...],
    core_note_freq: dict[str, int],
) -> dict[str, int]:
    """Build realistic Phase-8 support disc starting notes (~42 total: ~80% core, ~20% non-core)."""
    notes: dict[str, int] = {}
    if not core_note_ids:
        if master_melody:
            notes[master_melody] = 28
        return notes
    # ~34 notes across core notes (master element gets largest share) + ~8 across non-core notes
    others = [m for m in core_note_ids if m != master_melody]
    notes[master_melody] = 16 if len(core_note_ids) <= 4 else 12
    remaining_core = 34 - notes[master_melody]
    if others:
        total_w = sum(max(1, core_note_freq.get(m, 1)) for m in others)
        for m in others:
            w = max(1, core_note_freq.get(m, 1))
            notes[m] = max(2, int(round(remaining_core * (w / total_w))))
    non_core_pool = [m for m in NON_ELEMENT_MELODIES if m not in core_note_ids]
    if non_core_pool:
        per_junk = max(1, 8 // min(4, len(non_core_pool)))
        for m in non_core_pool[: min(4, len(non_core_pool))]:
            notes[m] = per_junk
    return notes


def resolve_preset_code(code_or_key: str) -> tuple[str, str, tuple[str, ...]]:
    """Resolve either a built-in preset key (e.g. ``light_721``) or a raw ShareCode."""
    cleaned = str(code_or_key or "").strip()
    if cleaned in BENCHMARK_PRESETS:
        entry = BENCHMARK_PRESETS[cleaned]
        return entry["code"], entry["name"], tuple(entry.get("forbidden") or ())
    return cleaned, "", ()


def load_team_from_share_code(
    code: str,
    catalog_path: str | Path | None = None,
    cn_archive_path: str | Path | None = None,
    *,
    forbidden: set[str] | tuple[str, ...] | list[str] | None = None,
    lang: str = "cn",
    name: str = "",
) -> SimTeamSpec:
    """Decode any 27B/59B ShareCode (or preset key) via REAL ``auto_tower_ex.preset``.

    Returns a complete :class:`SimTeamSpec` with 3 trekkers, priority list,
    3 Main Discs + 6 Harmony specs, core note frequencies, and DPS weights.
    """
    bootstrap_auto_tower_ex()
    from custom.climb_tower.auto_tower_ex.discs import (
        _build_harmonies_spec_from_disc_ids,
        _infer_harmony_weights,
        _load_merged_disc_rules,
        resolve_concerto_slot_metadata,
    )
    from custom.climb_tower.auto_tower_ex.preset import (
        build_priority_list_from_decoded,
        decode_share_code,
        load_trekker_catalog,
    )

    resolved_code, preset_label, preset_forb = resolve_preset_code(code)
    if forbidden is None:
        forb_set = set(preset_forb)
    else:
        forb_set = {str(x).strip() for x in forbidden if str(x).strip()}

    cat = load_trekker_catalog(Path(catalog_path)) if catalog_path is not None else load_trekker_catalog()
    decoded = decode_share_code(resolved_code, catalog=cat, lang=lang)
    priority_list = build_priority_list_from_decoded(decoded, forbidden=forb_set)

    # Resolve 3 Main Discs & 6 Harmony specs (59B disc IDs or element-matched defaults)
    raw_disc_ids = tuple(int(d) for d in (decoded.get("main_disc_ids") or []) if int(d) > 0)
    raw_assist_ids = tuple(int(d) for d in (decoded.get("assist_disc_ids") or []) if int(d) > 0)
    disc_ids = list(raw_disc_ids)
    if len(disc_ids) < 3:
        defaults = DEFAULT_ELEMENT_DISCS.get(decoded["element"], DEFAULT_ELEMENT_DISCS["水"])
        for d in defaults:
            if d not in disc_ids:
                disc_ids.append(d)
            if len(disc_ids) == 3:
                break
    disc_names, harmonies_spec = _build_harmonies_spec_from_disc_ids(disc_ids, lang=lang)
    disc_by_id, _, _ = _load_merged_disc_rules()
    disc_lv90_atks = tuple(int((disc_by_id.get(int(did)) or {}).get("lv90_atk", 0) or 0) for did in disc_ids)
    harmony_weights = tuple(_infer_harmony_weights(disc_names, harmonies_spec, disc_ids=disc_ids))
    c_disc_indices, c_alias_keys, c_disc_alias_keys = resolve_concerto_slot_metadata(
        harmonies_spec,
        disc_names=disc_names,
        disc_ids=disc_ids,
    )

    # Compute core_note_ids & core_note_freq identically to Universal650State.set_discovered_concertos
    freq: dict[str, int] = {}
    for _, lv_rows in harmonies_spec:
        seen_in_h: set[str] = set()
        for _, need in lv_rows:
            for mid in need.keys():
                seen_in_h.add(mid)
        for mid in seen_in_h:
            freq[mid] = freq.get(mid, 0) + 1
    master_note = str(decoded.get("master_melody") or "")
    if master_note and master_note not in freq and freq:
        master_note = max(freq.items(), key=lambda kv: kv[1])[0]
    ordered_notes = sorted(freq.keys(), key=lambda m: (0 if m == master_note else 1, -freq[m], m))
    if not ordered_notes and master_note:
        ordered_notes = [master_note]
        freq = {master_note: 6}

    rarity_map = _optional_cn_potential_rarity_map(Path(cn_archive_path) if cn_archive_path else None)
    trekkers_map = cat.get("trekkers") or {}

    sim_trekkers: list[SimTrekkerSpec] = []
    for t in decoded["trekkers"]:
        is_main = t["slot"] == 0
        raw_cat = trekkers_map.get(str(t["id"])) or {}
        all_pinks = tuple(raw_cat.get("master_cores" if is_main else "assist_cores") or t["pink_cores"])
        sel_pinks = tuple(p for p in t["pink_cores"] if p not in forb_set)
        if not sel_pinks and all_pinks:
            sel_pinks = tuple(all_pinks[:2])
        lv6 = tuple(c for c in t["lv6_cores"] if c not in forb_set)
        t0 = tuple(c for c in t.get("lv6_t0", []) if c not in forb_set)
        t1 = tuple(c for c in t.get("lv6_t1", []) if c not in forb_set)
        must1 = tuple(c for c in t.get("lv1_must_have", []) if c not in forb_set)
        opts = tuple((nm, int(lv)) for nm, lv in t["optionals"] if nm not in forb_set)
        t0_set = set(t0)

        # Official CN CharPotential invariant: 3 Rare (Rarity=1 in indices 0..8) + 9 Normal (6 role + 3 common 9..11)
        all_norms = tuple(t["all_normals"])
        cat_rares = [nm for nm in (t.get("rare_normals") or ()) if nm in all_norms[:9]]
        if len(cat_rares) == 3:
            rare_set = frozenset(cat_rares)
        elif rarity_map:
            rare_set = frozenset(nm for nm in all_norms[:9] if rarity_map.get(nm) == 1)
            if not rare_set and len(all_norms) >= 7:
                rare_set = frozenset((all_norms[0], all_norms[3], all_norms[6]))
        elif len(all_norms) >= 7:
            rare_set = frozenset((all_norms[0], all_norms[3], all_norms[6]))
        else:
            rare_set = frozenset(all_norms[:3])

        # Build per-potential DPS weights (Main > Assist, T0 > T1, CN Rare > Common)
        weights: dict[str, float] = {}
        opt_weights: dict[str, float] = {}
        heart_set = set(t.get("heart_marked") or ())
        role_factor = 1.45 if is_main else 1.00
        for nm in lv6:
            tier_factor = 1.25 if (decoded.get("has_lv6_tier_split") and nm in t0_set) else 1.00
            rarity_factor = 1.15 if (nm in rare_set or rarity_map.get(nm) == 1) else 1.00
            weights[nm] = round(role_factor * tier_factor * rarity_factor, 4)
        for nm in must1:
            weights[nm] = round(role_factor * 0.90, 4)
        for nm, mark_lv in opts:
            # Smooth monotonic optional value over user mark 1..5 (no hard 4~5 step)
            mark_factor = 0.22 + 0.08 * max(1, min(5, int(mark_lv)))
            heart_bonus = 1.08 if nm in heart_set else 1.00
            rar_bonus = 1.06 if (nm in rare_set or rarity_map.get(nm) == 1) else 1.00
            opt_weights[nm] = round(role_factor * mark_factor * heart_bonus * rar_bonus, 4)

        sim_trekkers.append(
            SimTrekkerSpec(
                slot=int(t["slot"]),
                role=str(t["role"]),
                id=int(t["id"]),
                name=str(t["name"]),
                element=str(t["element"]),
                element_melody=str(t["element_melody"]),
                pink_cores=sel_pinks,
                all_pink_cores=all_pinks,
                all_normals=all_norms,
                lv6_cores=lv6,
                lv6_t0=t0,
                lv6_t1=t1,
                lv1_must_have=must1,
                optionals=opts,
                heart_marked=tuple(t.get("heart_marked") or ()),
                kind_cap=6 if is_main else 5,
                rare_normals=rare_set,
                dps_weights=weights,
                opt_weights=opt_weights,
            )
        )

    m, a, b = len(sim_trekkers[0].lv6_cores), len(sim_trekkers[1].lv6_cores), len(sim_trekkers[2].lv6_cores)
    shape = (m, a, b)
    is_hc_full = m >= 7
    is_hc_light = (m == 6) and (m >= 2 * (a + b))
    default_starting_notes = _build_default_starting_notes(master_note, tuple(ordered_notes), freq)
    matched_assist_notes: list[dict[str, int]] = []
    for adid in raw_assist_ids[:3]:
        ad = disc_by_id.get(int(adid)) or {}
        an = ad.get("assist_notes")
        if isinstance(an, dict) and an:
            matched_assist_notes.append({str(mk): int(mv) for mk, mv in an.items() if int(mv) > 0})
    if matched_assist_notes:
        starting_notes: dict[str, int] = {}
        for an in matched_assist_notes:
            for mk, mv in an.items():
                starting_notes[mk] = starting_notes.get(mk, 0) + int(mv)
        if len(matched_assist_notes) < 3:
            fill_ratio = (3 - len(matched_assist_notes)) / 3.0
            for mk, mv in default_starting_notes.items():
                add_v = int(round(mv * fill_ratio))
                if add_v > 0:
                    starting_notes[mk] = starting_notes.get(mk, 0) + add_v
    else:
        starting_notes = default_starting_notes
    display_name = name or preset_label or f"{decoded['element']}队 ({'/'.join(t.name for t in sim_trekkers)} {m}/{a}/{b})"

    return SimTeamSpec(
        code=resolved_code,
        lang=str(decoded["lang"]),
        name=display_name,
        element=str(decoded["element"]),
        master_melody=master_note,
        main_trekker=str(decoded["main_trekker"]),
        trekkers=(sim_trekkers[0], sim_trekkers[1], sim_trekkers[2]),
        decoded_preset=decoded,
        priority_list=priority_list,
        forbidden=frozenset(forb_set),
        main_disc_ids=tuple(disc_ids),
        main_disc_names=tuple(disc_names),
        harmonies_spec=harmonies_spec,
        core_note_ids=tuple(ordered_notes),
        core_note_freq=freq,
        starting_notes=starting_notes,
        has_lv6_tier_split=bool(decoded.get("has_lv6_tier_split", False)),
        shape=shape,
        is_hypercarry_full=is_hc_full,
        is_hypercarry_light=is_hc_light,
        total_lv6_targets=m + a + b,
        total_lv1_must_targets=sum(len(t.lv1_must_have) for t in sim_trekkers),
        explicit_disc_ids=raw_disc_ids,
        has_explicit_discs=(len(raw_disc_ids) >= 3),
        assist_disc_ids=raw_assist_ids,
        has_explicit_assist_discs=(len(matched_assist_notes) >= 3),
        disc_lv90_atks=disc_lv90_atks,
        harmony_weights=harmony_weights,
        concerto_disc_indices=tuple(c_disc_indices),
        concerto_alias_keys=tuple(c_alias_keys),
        concerto_disc_alias_keys=tuple(c_disc_alias_keys),
    )
