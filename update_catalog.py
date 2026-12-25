"""Standalone, zero-privacy CN catalog updater for MaaStellaSora 650 Packs.

Fetches the latest 7 CN JSON tables from Hiro420/StellaSoraData (GitHub raw with
automatic jsDelivr CDN fallback and Windows system proxy support) and updates:
  1) <target>/agent/agent_config/tower8_trekker_catalog.json
     (all trekkers/potentials + embedded disc/concerto overlay for Universal 650)
  2) <target>/agent/custom/climb_tower_neural/data/note_rules.json (if present)
     (adds any newly released discs & concertos without altering existing entries)
"""
from __future__ import annotations

import argparse
import json
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_BASES: tuple[str, ...] = (
    "https://raw.githubusercontent.com/Hiro420/StellaSoraData/main/CN",
    "https://cdn.jsdelivr.net/gh/Hiro420/StellaSoraData@main/CN",
)

I18N_REGION_SUBPATHS: dict[str, str] = {
    "tw": "TW/language/zh_TW",
    "en": "EN/language/en_US",
    "jp": "JP/language/ja_JP",
    "kr": "KR/language/ko_KR",
}

I18N_FILES: tuple[str, ...] = (
    "Character.json",
    "Item.json",
    "SecondarySkill.json",
)

REQUIRED_REL_FILES: tuple[str, ...] = (
    "bin/Disc.json",
    "bin/Attribute.json",
    "bin/SecondarySkill.json",
    "bin/SubNoteSkillPromoteGroup.json",
    "bin/Character.json",
    "bin/CharPotential.json",
    "bin/Item.json",
    "language/zh_CN/Item.json",
    "language/zh_CN/Character.json",
    "language/zh_CN/SecondarySkill.json",
)

NOTE_ID_TO_MELODY: dict[int, str] = {
    90011: "melody_of_pummel",
    90012: "melody_of_luck",
    90013: "melody_of_burst",
    90014: "melody_of_stamina",
    90015: "melody_of_focus",
    90016: "melody_of_skill",
    90017: "melody_of_ultimate",
    90018: "melody_of_aqua",
    90019: "melody_of_ignis",
    90020: "melody_of_ventus",
    90021: "melody_of_terra",
    90022: "melody_of_lux",
    90023: "melody_of_umbra",
}

EET_MAP: dict[int, tuple[str, str]] = {
    1: ("水", "melody_of_aqua"),
    2: ("火", "melody_of_ignis"),
    3: ("地", "melody_of_terra"),
    4: ("风", "melody_of_ventus"),
    5: ("光", "melody_of_lux"),
    6: ("暗", "melody_of_umbra"),
}


def _fetch_json(rel_path: str, bases: list[str], timeout: int = 25) -> dict[str, Any]:
    last_err: Exception | None = None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler())
    for base in bases:
        url = f"{base.rstrip('/')}/{rel_path}"
        req = urllib.request.Request(url, headers={"User-Agent": "MaaStellaSora-CatalogUpdater/1.0"})
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
            return json.loads(raw)
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"下载 {rel_path} 失败（已尝试 {len(bases)} 个源）: {last_err}")


def _load_cn_tables(local_cn: Path | None, custom_base: str | None) -> dict[str, dict[str, Any]]:
    tables: dict[str, dict[str, Any]] = {}
    if local_cn is not None:
        print(f"[信息] 从本地目录读取国服底表: {local_cn}")
        for rel in REQUIRED_REL_FILES:
            p = local_cn / rel
            if not p.exists():
                raise SystemExit(f"[错误] 本地目录缺少文件: {p}")
            tables[rel] = json.loads(p.read_text(encoding="utf-8"))
        return tables

    bases = [custom_base] + list(DEFAULT_BASES) if custom_base else list(DEFAULT_BASES)
    print(f"[信息] 正在从上游 Hiro420/StellaSoraData 拉取最新国服底表（共 {len(REQUIRED_REL_FILES)} 个文件，约 1.5 MB）...")
    for idx, rel in enumerate(REQUIRED_REL_FILES, start=1):
        print(f"  ({idx}/{len(REQUIRED_REL_FILES)}) 下载 {rel} ...")
        tables[rel] = _fetch_json(rel, bases)
    return tables


def _load_i18n_tables(
    local_i18n: Path | None,
    custom_base: str | None,
    include_remote: bool = True,
) -> dict[str, dict[str, dict[str, Any]]]:
    """加载多区服 (tw/en/jp/kr) 旅人/潜能/秘纹/协奏官方名称表（单项失败静默降级回退 CN）."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    if local_i18n is not None and local_i18n.exists():
        for lang in I18N_REGION_SUBPATHS:
            ld = local_i18n / lang
            if not ld.exists():
                continue
            lang_data: dict[str, dict[str, Any]] = {}
            for fn in I18N_FILES:
                fp = ld / fn
                if fp.exists():
                    lang_data[fn] = json.loads(fp.read_text(encoding="utf-8"))
            if len(lang_data) == len(I18N_FILES):
                out[lang] = lang_data
        return out

    if not include_remote:
        return out

    root_bases: list[str] = []
    if custom_base:
        cb = custom_base.rstrip("/")
        root_bases.append(cb[:-3] if cb.endswith("/CN") else cb)
    root_bases.extend([
        "https://raw.githubusercontent.com/Hiro420/StellaSoraData/main",
        "https://cdn.jsdelivr.net/gh/Hiro420/StellaSoraData@main",
    ])
    for lang, sub in I18N_REGION_SUBPATHS.items():
        lang_data = {}
        ok = True
        for fn in I18N_FILES:
            try:
                lang_data[fn] = _fetch_json(f"{sub}/{fn}", root_bases, timeout=20)
            except Exception as exc:
                print(f"  [提示] 跳过 {lang}/{fn} 多语表拉取({exc})")
                ok = False
                break
        if ok:
            out[lang] = lang_data
    return out


def _build_disc_data(
    disc_bin: dict[str, Any],
    sec_bin: dict[str, Any],
    item_zh: dict[str, Any],
    sec_zh: dict[str, Any],
    attr_bin: dict[str, Any] | None = None,
    sp_bin: dict[str, Any] | None = None,
    i18n_tables: dict[str, dict[str, dict[str, Any]]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    sec_by_group: dict[int, list[dict[str, Any]]] = {}
    for s in sec_bin.values():
        gid = s.get("GroupId")
        if gid:
            sec_by_group.setdefault(int(gid), []).append(s)

    abg_lv90_atk: dict[int, int] = {}
    if attr_bin:
        for row in attr_bin.values():
            if row.get("lvl") == 90 and row.get("GroupId") is not None:
                abg_lv90_atk[int(row["GroupId"])] = int(row.get("Atk", 0) or 0)

    max_assist_notes: dict[int, tuple[int, dict[str, int]]] = {}
    if sp_bin:
        for row in sp_bin.values():
            gid = row.get("GroupId")
            if gid is None:
                continue
            gid_int = int(gid)
            ph = int(row.get("Phase", 0) or 0)
            prev = max_assist_notes.get(gid_int)
            if prev is None or ph > prev[0]:
                raw_notes = json.loads(row.get("SubNoteSkills") or "{}")
                parsed_notes = {
                    NOTE_ID_TO_MELODY[int(k)]: int(v)
                    for k, v in raw_notes.items()
                    if int(k) in NOTE_ID_TO_MELODY and int(v) > 0
                }
                max_assist_notes[gid_int] = (ph, parsed_notes)

    i18n_tables = i18n_tables or {}
    discs: list[dict[str, Any]] = []
    concerto_groups: dict[str, list[dict[str, Any]]] = {}
    concerto_names: dict[str, dict[str, Any]] = {}

    for did_str, d in sorted(disc_bin.items(), key=lambda kv: int(kv[0])):
        did = int(did_str)
        if not d.get("Visible", True):
            continue
        nm = str(item_zh.get(f"Item.{did}.1", "")).strip()
        if not nm:
            continue
        gids = [
            int(g)
            for g in (d.get("SecondarySkillGroupId1", 0), d.get("SecondarySkillGroupId2", 0))
            if g
        ]
        names_map: dict[str, str] = {"cn": nm}
        for lang, ldata in i18n_tables.items():
            lnm = str((ldata.get("Item.json") or {}).get(f"Item.{did}.1", "")).strip()
            if lnm:
                names_map[lang] = lnm
        disc_entry: dict[str, Any] = {"id": did, "name_zh": nm, "secondary_group_ids": gids}
        eet_val = int(d.get("EET", 0) or 0)
        if eet_val > 0:
            disc_entry["eet"] = eet_val
        lv90_atk = abg_lv90_atk.get(int(d.get("AttrBaseGroupId", 0) or 0), 0)
        if lv90_atk > 0:
            disc_entry["lv90_atk"] = lv90_atk
        sng_id = int(d.get("SubNoteSkillGroupId", 0) or 0)
        assist_notes = max_assist_notes.get(sng_id, (0, {}))[1]
        if assist_notes:
            disc_entry["assist_notes"] = assist_notes
        if len(names_map) > 1:
            disc_entry["names"] = names_map
        discs.append(disc_entry)
        for gid in gids:
            gid_s = str(gid)
            rows = sorted(sec_by_group.get(gid, []), key=lambda x: int(x.get("Level", 0)))
            if not rows:
                continue
            concerto_groups[gid_s] = [
                {
                    "level": int(r["Level"]),
                    "need": {
                        NOTE_ID_TO_MELODY[int(k)]: int(v)
                        for k, v in json.loads(r["NeedSubNoteSkills"]).items()
                        if int(k) in NOTE_ID_TO_MELODY
                    },
                    "score": int(r.get("Score", 120 * int(r["Level"]))),
                }
                for r in rows
            ]
            name_key = rows[0].get("Name", "")
            hname = str(sec_zh.get(name_key, f"协奏#{gid}")).strip()
            h_names_map: dict[str, str] = {"cn": hname}
            for lang, ldata in i18n_tables.items():
                lh = str((ldata.get("SecondarySkill.json") or {}).get(name_key, "")).strip()
                if lh:
                    h_names_map[lang] = lh
            cn_entry: dict[str, Any] = {"name_zh": hname}
            if len(h_names_map) > 1:
                cn_entry["names"] = h_names_map
            concerto_names[gid_s] = cn_entry

    return discs, concerto_groups, concerto_names


def _update_note_rules(
    nr_path: Path,
    all_discs: list[dict[str, Any]],
    concerto_groups: dict[str, list[dict[str, Any]]],
    concerto_names: dict[str, dict[str, str]],
) -> list[tuple[int, str, list[str]]]:
    nr = json.loads(nr_path.read_text(encoding="utf-8"))
    existing_ids = {int(d["id"]) for d in nr.get("discs") or [] if d.get("id") is not None}
    added: list[tuple[int, str, list[str]]] = []

    for d in all_discs:
        did = int(d["id"])
        if did in existing_ids:
            continue
        nm = d["name_zh"]
        gids = list(d["secondary_group_ids"])
        nr.setdefault("discs", []).append(
            {
                "id": did,
                "aliases": [],
                "secondary_group_ids": gids,
                "name_zh": nm,
                "name_ja": nm,
            }
        )
        h_names: list[str] = []
        for gid in gids:
            gid_s = str(gid)
            if gid_s in concerto_groups:
                nr.setdefault("concerto_groups", {})[gid_s] = concerto_groups[gid_s]
            if gid_s in concerto_names:
                h_zh = concerto_names[gid_s]["name_zh"]
                nr.setdefault("concerto_names", {})[gid_s] = {"name_ja": h_zh, "name_zh": h_zh}
                h_names.append(h_zh)
        added.append((did, nm, h_names))

    nr["discs"].sort(key=lambda x: int(x["id"]))
    nr_path.write_text(json.dumps(nr, ensure_ascii=False, indent=4) + "\n", encoding="utf-8")
    return added


def _update_trekker_catalog(
    tcat_path: Path,
    char_bin: dict[str, Any],
    char_zh: dict[str, Any],
    cp_bin: dict[str, Any],
    item_zh: dict[str, Any],
    all_discs: list[dict[str, Any]],
    concerto_groups: dict[str, list[dict[str, Any]]],
    concerto_names: dict[str, dict[str, Any]],
    item_bin: dict[str, Any] | None = None,
    i18n_tables: dict[str, dict[str, dict[str, Any]]] | None = None,
) -> tuple[list[tuple[int, str, str]], int, int]:
    if tcat_path.exists():
        tcat = json.loads(tcat_path.read_text(encoding="utf-8"))
    else:
        tcat = {"version": "cn", "trekkers": {}}

    i18n_tables = i18n_tables or {}
    prev_disc_cat = tcat.get("disc_catalog") or {}
    prev_disc_by_id = {
        int(d["id"]): d for d in (prev_disc_cat.get("discs") or []) if d.get("id") is not None
    }
    prev_cn_names = prev_disc_cat.get("concerto_names") or {}
    trekkers = tcat.setdefault("trekkers", {})
    added_chars: list[tuple[int, str, str]] = []

    for cid_str, c in sorted(char_bin.items(), key=lambda kv: int(kv[0])):
        cid = int(cid_str)
        if cid_str not in cp_bin or not c.get("Visible", False) or not c.get("Available", False):
            continue
        eet = int(c.get("EET", 0))
        if eet not in EET_MAP:
            continue
        cp = cp_bin[cid_str]
        elem, mel = EET_MAP[eet]
        char_name_key = c.get("Name", "")
        nm = str(char_zh.get(char_name_key, "")).strip()
        if not nm:
            continue
        m_core_ids = cp.get("MasterSpecificPotentialIds", [])
        a_core_ids = cp.get("AssistSpecificPotentialIds", [])
        common_ids = cp.get("CommonPotentialIds", [])
        m_norm_ids = list(cp.get("MasterNormalPotentialIds", [])) + list(common_ids)
        a_norm_ids = list(cp.get("AssistNormalPotentialIds", [])) + list(common_ids)
        all_pids = list(m_core_ids) + list(a_core_ids) + m_norm_ids + a_norm_ids
        if not all_pids or not all(f"Item.{p}.1" in item_zh for p in all_pids):
            continue
        m_cores = [str(item_zh[f"Item.{p}.1"]).strip() for p in m_core_ids]
        a_cores = [str(item_zh[f"Item.{p}.1"]).strip() for p in a_core_ids]
        m_norms = [str(item_zh[f"Item.{p}.1"]).strip() for p in m_norm_ids]
        a_norms = [str(item_zh[f"Item.{p}.1"]).strip() for p in a_norm_ids]

        i18n_block: dict[str, dict[str, Any]] = {}
        for lang, ldata in i18n_tables.items():
            l_char = ldata.get("Character.json") or {}
            l_item = ldata.get("Item.json") or {}
            lnm = str(l_char.get(char_name_key, "")).strip()
            if not lnm or not all(f"Item.{p}.1" in l_item for p in all_pids):
                continue
            i18n_block[lang] = {
                "name": lnm,
                "master_cores": [str(l_item[f"Item.{p}.1"]).strip() for p in m_core_ids],
                "assist_cores": [str(l_item[f"Item.{p}.1"]).strip() for p in a_core_ids],
                "master_normals": [str(l_item[f"Item.{p}.1"]).strip() for p in m_norm_ids],
                "assist_normals": [str(l_item[f"Item.{p}.1"]).strip() for p in a_norm_ids],
            }

        is_new = cid_str not in trekkers
        prev_t = (trekkers.get(cid_str) or {}) if not is_new else {}
        existing_i18n = prev_t.get("i18n") if not is_new else None
        if item_bin:
            m_rare_idx = [
                i for i, p in enumerate(m_norm_ids)
                if int((item_bin.get(str(p)) or {}).get("Rarity", 0) or 0) == 1
            ]
            a_rare_idx = [
                i for i, p in enumerate(a_norm_ids)
                if int((item_bin.get(str(p)) or {}).get("Rarity", 0) or 0) == 1
            ]
        else:
            m_rare_idx = list(prev_t.get("master_rare_idx") or [])
            a_rare_idx = list(prev_t.get("assist_rare_idx") or [])

        entry_t: dict[str, Any] = {
            "id": cid,
            "name": nm,
            "eet": eet,
            "element": elem,
            "element_melody": mel,
            "master_cores": m_cores,
            "assist_cores": a_cores,
            "master_normals": m_norms,
            "assist_normals": a_norms,
        }
        if m_rare_idx:
            entry_t["master_rare_idx"] = m_rare_idx
        if a_rare_idx:
            entry_t["assist_rare_idx"] = a_rare_idx
        if i18n_block:
            entry_t["i18n"] = i18n_block
        elif existing_i18n:
            entry_t["i18n"] = existing_i18n
        trekkers[cid_str] = entry_t
        if is_new:
            added_chars.append((cid, nm, elem))

    sec_discs: list[dict[str, Any]] = []
    for d in all_discs:
        if not d.get("secondary_group_ids"):
            continue
        d_out = dict(d)
        prev_d = prev_disc_by_id.get(int(d["id"])) or {}
        if "names" not in d_out and prev_d.get("names"):
            merged_names = dict(prev_d["names"])
            merged_names["cn"] = d_out["name_zh"]
            d_out["names"] = merged_names
        for opt_k in ("eet", "lv90_atk", "assist_notes"):
            if opt_k not in d_out and prev_d.get(opt_k) is not None:
                d_out[opt_k] = prev_d[opt_k]
        sec_discs.append(d_out)

    merged_cn_names: dict[str, dict[str, Any]] = {}
    for gid_s, c_obj in concerto_names.items():
        c_out = dict(c_obj)
        prev_c = prev_cn_names.get(gid_s) or {}
        if "names" not in c_out and isinstance(prev_c, dict) and prev_c.get("names"):
            m_cn = dict(prev_c["names"])
            m_cn["cn"] = c_out["name_zh"]
            c_out["names"] = m_cn
        merged_cn_names[gid_s] = c_out

    tcat["version"] = f"cn_sync_{datetime.now().strftime('%Y%m%d')}"
    tcat["disc_catalog"] = {
        "discs": sec_discs,
        "concerto_groups": concerto_groups,
        "concerto_names": merged_cn_names,
    }
    tcat_path.parent.mkdir(parents=True, exist_ok=True)
    tcat_path.write_text(json.dumps(tcat, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    return added_chars, len(trekkers), len(sec_discs)


def main() -> None:
    ap = argparse.ArgumentParser(description="从 Hiro420/StellaSoraData 在线更新 MaaStellaSora 角色与秘纹底表。")
    ap.add_argument("--target", required=True, help="MaaStellaSora 根目录路径（含 interface.json）")
    ap.add_argument("--local-cn", default=None, help="可选：本地已解包的 CN 目录路径（含 bin/ 与 language/zh_CN/）")
    ap.add_argument("--local-i18n", default=None, help="可选：本地多语目录路径（含 tw/en/jp/kr 子目录）")
    ap.add_argument("--base-url", default=None, help="可选：自定义上游镜像前缀（如 GitHub 代理地址）")
    ap.add_argument("--skip-i18n", action="store_true", help="仅更新国服简中底表，不拉取台/国际/日/韩多语表")
    ap.add_argument("--skip-note-rules", action="store_true", help="仅更新插件底表，不修改本体 note_rules.json")
    args = ap.parse_args()

    target = Path(args.target).resolve()
    standalone_tcat = target / "files" / "agent" / "agent_config" / "tower8_trekker_catalog.json"
    legacy_tcat = target / "agent" / "agent_config" / "tower8_trekker_catalog.json"
    if standalone_tcat.parent.exists():
        tcat_path = standalone_tcat
        nr_path = target / "vendor" / "maastellasora_ct" / "custom" / "climb_tower_neural" / "data" / "note_rules.json"
    elif (target / "interface.json").exists():
        tcat_path = legacy_tcat
        nr_path = target / "agent" / "custom" / "climb_tower_neural" / "data" / "note_rules.json"
    else:
        raise SystemExit(f"[错误] 目标目录下未找到 SuperVita files/agent 或 MaaStellaSora interface.json: {target}")

    local_cn = Path(args.local_cn).resolve() if args.local_cn else None
    local_i18n = Path(args.local_i18n).resolve() if args.local_i18n else None
    tables = _load_cn_tables(local_cn, args.base_url)
    i18n_tables = {} if args.skip_i18n else _load_i18n_tables(
        local_i18n, args.base_url, include_remote=(local_cn is None)
    )

    all_discs, concerto_groups, concerto_names = _build_disc_data(
        tables["bin/Disc.json"],
        tables["bin/SecondarySkill.json"],
        tables["language/zh_CN/Item.json"],
        tables["language/zh_CN/SecondarySkill.json"],
        attr_bin=tables.get("bin/Attribute.json"),
        sp_bin=tables.get("bin/SubNoteSkillPromoteGroup.json"),
        i18n_tables=i18n_tables,
    )

    added_chars, total_chars, total_sec_discs = _update_trekker_catalog(
        tcat_path,
        tables["bin/Character.json"],
        tables["language/zh_CN/Character.json"],
        tables["bin/CharPotential.json"],
        tables["language/zh_CN/Item.json"],
        all_discs,
        concerto_groups,
        concerto_names,
        item_bin=tables.get("bin/Item.json"),
        i18n_tables=i18n_tables,
    )
    i18n_str = "/".join(["cn"] + sorted(i18n_tables.keys()))
    print(f"[完成] 已更新插件底表 tower8_trekker_catalog.json：共 {total_chars} 位旅人、{total_sec_discs} 张带协奏秘纹（语言={i18n_str}）")
    if added_chars:
        print("  新增旅人：" + "、".join(f"{nm}({elem}, ID={cid})" for cid, nm, elem in added_chars))
    else:
        print("  旅人列表已是最新（无新增）。")

    if not args.skip_note_rules and nr_path.exists():
        added_discs = _update_note_rules(nr_path, all_discs, concerto_groups, concerto_names)
        if added_discs:
            print(f"[完成] 已同步本体 note_rules.json：新增 {len(added_discs)} 张秘纹")
            for did, nm, h_names in added_discs:
                h_str = " / ".join(h_names) if h_names else "无协奏"
                print(f"  + {did} {nm} ({h_str})")
        else:
            print("[完成] 本体 note_rules.json 秘纹列表已是最新（无新增）。")
    elif not args.skip_note_rules:
        print("[提示] 未找到本体 note_rules.json，已跳过本体表同步（不影响通用650内置秘纹覆盖层）。")

    print("\n全部底表同步完成，请重启 MaaStellaSora 使最新角色与秘纹生效。")


if __name__ == "__main__":
    main()
