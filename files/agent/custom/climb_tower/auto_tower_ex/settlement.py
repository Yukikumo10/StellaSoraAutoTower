"""通关结算页评级/潜能/音符/协奏读取、改档估算与本地纪录文字日志写入。"""

from __future__ import annotations

import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction

from custom.climb_tower.climb_tower_potential.state import State
from custom.climb_tower.climb_tower_record_scan import (
    LEVEL_NODE,
    LOOP_NODE,
    POTENTIAL_LOCATION_NODE,
    POTENTIAL_RECOGNITION_NODE,
    RecordScanAction,
    UNKNOWN,
)

from . import facade_attr, get_u650_logger
from .ceiling_core import NON_ELEMENT_MELODIES, evaluate_completed_record_quality
from .harmony import NOTE_COUNT_LIMIT
from .preset import ALL_MELODY_CN_NAMES, MELODY_ID_TO_CN
from .progress import _core_progress, _donor_inventory_reliable, _normalize_owned_potentials
from .screen import _ocr_region, capture, click_box_center
from .state import (
    Universal650State,
    _compute_harmonies_from_notes,
    _lang_ocr,
    _plan_note_edit,
)

logger = get_u650_logger()

SETTLEMENT_READ_NODE = "星塔_记录界面_读取数值_agent"
SETTLEMENT_SAVE_NODE = "星塔_保存记录_agent"
SETTLEMENT_DISMISS_NODE = "星塔_点击空白处关闭_agent"
SETTLEMENT_TACIT_NODE = "星塔_默契提升_agent"
SETTLEMENT_DEFAULT_NEXT = [SETTLEMENT_SAVE_NODE, f"[JumpBack]{SETTLEMENT_DISMISS_NODE}"]

# 官方 CN StarTowerBuildRank.json: 纪录等级 -> (最小评分, 最大评分; Lv.40 无上限)
BUILD_RANK_SCORE_BOUNDS: dict[int, tuple[int, int | None]] = {
    1: (0, 199),
    2: (200, 499),
    3: (500, 999),
    4: (1000, 1499),
    5: (1500, 2299),
    6: (2300, 2639),
    7: (2640, 2979),
    8: (2980, 3319),
    9: (3320, 3659),
    10: (3660, 3999),
    11: (4000, 4179),
    12: (4180, 4359),
    13: (4360, 4539),
    14: (4540, 4719),
    15: (4720, 4899),
    16: (4900, 5079),
    17: (5080, 5259),
    18: (5260, 5439),
    19: (5440, 5619),
    20: (5620, 5799),
    21: (5800, 6119),
    22: (6120, 6439),
    23: (6440, 6759),
    24: (6760, 7079),
    25: (7080, 7399),
    26: (7400, 7719),
    27: (7720, 8039),
    28: (8040, 8359),
    29: (8360, 8679),
    30: (8680, 8999),
    31: (9000, 9329),
    32: (9330, 9659),
    33: (9660, 9989),
    34: (9990, 10319),
    35: (10320, 10649),
    36: (10650, 10979),
    37: (10980, 11309),
    38: (11310, 11639),
    39: (11640, 11999),
    40: (12000, None),
}


def _score_in_rank_bounds(score: int | None, rec_level: int) -> bool:
    if score is None or rec_level not in BUILD_RANK_SCORE_BOUNDS:
        return True
    lo, hi = BUILD_RANK_SCORE_BOUNDS[rec_level]
    return score >= lo and (hi is None or score <= hi)


def _validate_and_correct_panel_score(panel_score: int | None, rec_level: int) -> tuple[int | None, str]:
    """用官方纪录等级评分区间校验结算 OCR 分数，自动修正首位数字误识（如 8->3: Lv.30 3685->8685）."""
    if panel_score is None or rec_level not in BUILD_RANK_SCORE_BOUNDS:
        return panel_score, ""
    if _score_in_rank_bounds(panel_score, rec_level):
        return panel_score, ""
    if panel_score < 100:
        return panel_score, ""

    lo, hi = BUILD_RANK_SCORE_BOUNDS[rec_level]
    s = str(int(panel_score))
    candidates: set[int] = set()
    # 1) 同位数首位误识（如 3685 -> 8685, 6685 -> 8685, 3120 -> 9120）
    for d in "123456789":
        if d == s[0]:
            continue
        val = int(d + s[1:])
        if val >= lo and (hi is None or val <= hi):
            candidates.add(val)
    # 2) 万分以上首位 1 漏识（如 11230->1230 或 10450->0450->450）
    if lo >= 10000:
        if len(s) == 4:
            val = int("1" + s)
            if val >= lo and (hi is None or val <= hi):
                candidates.add(val)
        elif len(s) == 3:
            val = int("10" + s)
            if val >= lo and (hi is None or val <= hi):
                candidates.add(val)
    # 3) 千分档首位漏识（3位数 -> 4位数，例如 685 -> 8685）
    if 1000 <= lo < 10000 and len(s) == 3:
        for d in "123456789":
            val = int(d + s)
            if val >= lo and (hi is None or val <= hi):
                candidates.add(val)

    if len(candidates) == 1:
        fixed = next(iter(candidates))
        hi_str = str(hi) if hi is not None else "∞"
        return fixed, f"结算页评分OCR校验修正: {panel_score} -> {fixed} (Lv.{rec_level} 区间 {lo}~{hi_str})"
    return panel_score, ""

@AgentServer.custom_action("u650_record_log")
class Universal650RecordLogAction(CustomAction):
    """完整通关结算页读取评级、潜能、全部音符与 6 协奏并追加写入文字日志."""

    _last_read_notes_complete: bool | None = None

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        image = capture(context)
        if context.tasker.stopping:
            return False

        # 默认恢复「读取数值 -> 保存记录（带弹窗跳回兜底）」链路；仅当自动销毁确认退回塔外时改跳循环节点
        context.override_pipeline({SETTLEMENT_READ_NODE: {"next": list(SETTLEMENT_DEFAULT_NEXT)}})

        image = self._ensure_settlement_unobstructed(context, image)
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
        Universal650RecordLogAction._last_read_notes_complete = None
        tab_hits = _ocr_region(
            context,
            image,
            roi=[835, 45, 400, 60],
            expected=_lang_ocr("disc_skills_tab"),
            threshold=0.55,
        )
        if tab_hits:
            click_box_center(context, tab_hits[0].box)
            time.sleep(0.55)
            skill_img = capture(context)
            note_counts, concertos_ocr, panel_score = self._read_settlement_notes_and_concertos(
                context, skill_img, rec_level=rec_level
            )
        else:
            note_counts, concertos_ocr, panel_score = self._read_settlement_notes_and_concertos(
                context, image, rec_level=rec_level
            )

        settlement_notes_complete = Universal650RecordLogAction._last_read_notes_complete
        settlement_notes_read = bool(note_counts)
        if not note_counts and Universal650State.note_counts:
            note_counts = dict(Universal650State.note_counts)

        Universal650State.completed_runs += 1

        # 3) 先归一化去重已持有潜能，再按预设码的 3 旅人顺序分组输出潜能
        _normalize_owned_potentials()
        grouped: dict[str, list] = {}
        for p in State.owned_potentials:
            tn = getattr(p.trekker, "name", "") if p.trekker is not None else ""
            tn = tn or "未分组"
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

        can_edit = (rec_level != UNKNOWN and rec_level >= 21) or panel_score is None or panel_score >= 5800
        donor_reliable = _donor_inventory_reliable()
        progress = _core_progress(suggest=True)
        retained = None
        targets_open = None
        if donor_reliable and progress.missing >= 0:
            required_pinks = {(t["name"], name) for t in Universal650State.decoded_preset.get("trekkers", ())
                              for name in t["pink_cores"]
                              if not any(bad in name for bad in Universal650State.forbidden_names)}
            owned_pinks = {(p.trekker.name, p.name) for p in State.owned_potentials if p.core and p.level > 0}
            targets_open = not progress.unopened and required_pinks <= owned_pinks
            if targets_open:
                Universal650State.opened_target_runs += 1
            if targets_open and (progress.missing == 0 or (panel_score is not None and can_edit)):
                retained = progress.retained_optional_levels
            if retained is not None:
                Universal650State.graduated_runs += 1
                for tier in range(1, 4):
                    Universal650State.retained_optional_runs[tier - 1] += int(retained >= tier)
        if not can_edit:
            conc_lines.append("【改档估算】读取的评分低于 5800，跳过改档建议。")
        if can_edit and progress.missing >= 0:
            conc_lines.append(
                f"【潜能改档估算】目标缺{progress.missing}级，已确认供体可转{progress.movable}级，"
                f"转后仍缺{progress.after_edit}级 | 未开卡：{'、'.join(progress.unopened) or '无'}"
            )
            if progress.changes:
                conc_lines.append("  按预设补级 | " + " / ".join(f"{k}{v:+d}" for k, v in progress.changes.items()))
        if (
            can_edit and settlement_notes_read and len(calc_h) == len(Universal650State.harmonies_spec)
            and len(calc_h) >= 3
            and all(
                mid in note_counts
                for mid in Universal650State.core_note_ids
                if mid == Universal650State.master_note or mid in NON_ELEMENT_MELODIES
            )
        ):
            cur_reg = sum(min(6, int(p.level)) for p in State.owned_potentials if not p.core and p.level > 0)
            pink_cnt = sum(1 for p in State.owned_potentials if p.core and p.level > 0)
            base_score_no_h = (
                sum(min(NOTE_COUNT_LIMIT, max(0, int(v))) for v in note_counts.values()) * 15
                + cur_reg * 60
                + max(6, pink_cnt) * 180
            )
            plan_fn = facade_attr("_plan_note_edit", _plan_note_edit)
            try:
                plan = plan_fn(note_counts, base_score_no_h=base_score_no_h)
            except TypeError:
                plan = plan_fn(note_counts)
            changes = " / ".join(f"{MELODY_ID_TO_CN.get(k, k)}{v:+d}" for k, v in plan.changes.items())
            hw = Universal650State.harmony_weights
            has_mixed_hw = bool(hw and any(w >= 2 for w in hw) and any(w < 2 for w in hw))
            mode_note = "9000彩评优先，卡池高档秘纹优先" if has_mixed_hw else "按总级数与高档秘纹优先"
            if Universal650State.harmony_overrides:
                mode_note += f"，手动调权 {Universal650State.harmony_overrides_summary_text()}"
            conc_lines.append(
                f"【音符改档估算】按已读库存，协奏总级数 {calc_sum}→{plan.levels}，"
                f"搬运{plan.moved}/15枚 | {changes or '无需调整'}（{mode_note}）"
            )

        # 4) 改档后综合战力评估 + 自选结算处理（销毁淘汰档 / 破纪录点偏好 / 普通留存档解锁）
        quality = evaluate_completed_record_quality(
            decoded_preset=Universal650State.decoded_preset,
            forbidden_names=Universal650State.forbidden_names,
            harmonies_spec=Universal650State.harmonies_spec,
            harmony_weights=Universal650State.harmony_weights,
            base_harmony_weights=Universal650State.base_harmony_weights,
            master_note=Universal650State.master_note,
            core_note_ids=Universal650State.core_note_ids,
            core_note_freq=Universal650State.core_note_freq,
            owned_potentials=State.owned_potentials,
            note_counts=note_counts,
            panel_score=panel_score,
            rec_level=rec_level,
            potentials_reliable=Universal650State.potentials_reliable,
            resumed_without_checkpoint=Universal650State.resumed_without_checkpoint,
            settlement_notes_read=settlement_notes_read,
            settlement_notes_complete=settlement_notes_complete,
            donor_inventory_reliable=donor_reliable,
        )
        decision = Universal650State.decide_settlement_action(quality)
        settlement_tag = ""
        status_desc = f"已留存（{decision['reason']}）"

        if decision["action"] == "decompose":
            from .abort import decompose_settlement_record

            logger.info(f"[通用650] 触发结算自动销毁：{decision['reason']}，开始解锁并分解纪录")
            decomposed_ok = decompose_settlement_record(context)
            if context.tasker.stopping:
                return False
            if decomposed_ok:
                Universal650State.decomposed_runs += 1
                settlement_tag = "decomposed"
                status_desc = f"已自动销毁（{decision['reason']}）"
                if RecordScanAction._is_options_active(context, LOOP_NODE):
                    loop_att = dict((context.get_node_data(LOOP_NODE) or {}).get("attach", {}))
                    loop_att["record_level"] = 0
                    loop_att["potential_count"] = 0
                    context.override_pipeline({LOOP_NODE: {"attach": loop_att}})
                context.override_pipeline({SETTLEMENT_READ_NODE: {"next": [LOOP_NODE]}})
            else:
                check_img = capture(context)
                save_still_hit = context.run_recognition(SETTLEMENT_SAVE_NODE, check_img)
                if save_still_hit and save_still_hit.hit:
                    logger.warning("[通用650] 结算页自动销毁未完成且仍停留在保存界面，安全回退为正常保存纪录")
                    Universal650State.commit_kept_settlement(quality)
                    status_desc = f"销毁未成功已回退留存（{decision['reason']}）"
                else:
                    logger.warning("[通用650] 结算页已离开保存界面，按已销毁处理并交由循环节点接管后续界面")
                    Universal650State.decomposed_runs += 1
                    settlement_tag = "decomposed"
                    status_desc = f"已自动销毁（{decision['reason']}）"
                    if RecordScanAction._is_options_active(context, LOOP_NODE):
                        loop_att = dict((context.get_node_data(LOOP_NODE) or {}).get("attach", {}))
                        loop_att["record_level"] = 0
                        loop_att["potential_count"] = 0
                        context.override_pipeline({LOOP_NODE: {"attach": loop_att}})
                    context.override_pipeline({SETTLEMENT_READ_NODE: {"next": [LOOP_NODE]}})
        else:
            Universal650State.commit_kept_settlement(quality)
            if decision["should_favorite"]:
                if self._click_settlement_favorite_once(context):
                    settlement_tag = "favorite"
                    status_desc = f"已留存并点亮★偏好（{decision['reason']}）"
            elif decision["should_unlock"]:
                if self._click_settlement_unlock_once(context):
                    settlement_tag = "unlocked"
                    status_desc = f"已留存并自动解锁（{decision['reason']}）"

        per_tk_grabs = quality.get("per_trekker_grabs") or []
        if quality.get("total_grabs"):
            total_grabs = int(quality["total_grabs"])
        grab_hdr = (
            f"总抓 {total_grabs} ({'/'.join(str(x) for x in per_tk_grabs)})"
            if per_tk_grabs
            else f"总抓 {total_grabs}"
        )
        tag_hdr = (
            " | ★偏好"
            if settlement_tag == "favorite"
            else (
                " | 已解锁"
                if settlement_tag == "unlocked"
                else (" | 已自动销毁" if settlement_tag == "decomposed" else "")
            )
        )
        eval_line = (
            f"【冲顶评估】战力指数 {quality['post_edit_utility']:.2f} | "
            f"改档后核心缺 {quality['post_edit_core_gap']} 级 | "
            f"保留次选 {quality['retained_opt_levels']} 级 | "
            f"预估改档后 Lv.{quality['edited_rank_lv']} ({quality['edited_score']}分) | "
            f"结算处理：{status_desc}"
        )

        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        lv_str = f"Lv.{rec_level}" if rec_level != UNKNOWN else "Lv.?"
        score_str = f"{panel_score}分" if panel_score is not None else "分数未知"
        discs_str = " / ".join(Universal650State.discovered_discs) if Universal650State.discovered_discs else "未识别"
        entry = "\n".join([
            "=" * 72,
            f"[{ts}] 第 {Universal650State.completed_runs} 条完整纪录 (早退 {Universal650State.aborted_runs} 次) | "
            f"队伍: {'+'.join(Universal650State.trekker_order)} ({Universal650State.element}) | {lv_str} | {score_str} | {grab_hdr}{tag_hdr}",
            f"【主秘纹】{discs_str}",
            "【潜能】",
            *pot_lines,
            f"【音符】(共 {total_notes} 枚)",
            "  " + (" | ".join(note_parts) if note_parts else "(未读取)"),
            "【协奏】",
            *conc_lines,
            eval_line,
            f"【策略诊断】{Universal650State.plus3_summary_text()} | {Universal650State.experiment_settings_text()}",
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
                "per_trekker_grabs": list(per_tk_grabs),
                "post_edit_utility": quality["post_edit_utility"],
                "post_edit_core_gap": quality["post_edit_core_gap"],
                "settlement_action": settlement_tag or "kept",
                "targets_open": targets_open,
                "graduation_optional_levels": retained,
                "potentials": pot_summary,
                "notes": dict(note_counts),
                "concertos_calc": {nm: int(lv) for nm, lv in calc_h},
                "concertos_ocr": {nm: lv for nm, lv in concertos_ocr},
            },
        )
        return True

    @staticmethod
    def _ensure_settlement_unobstructed(context: Context, image):
        """若进入结算页瞬间被滞后点击误弹出潜能详情窗（点击空白处关闭），先关闭弹窗再重截清晰结算页."""
        from .abort import _safe_popup_dismiss_box

        cur_img = image
        for attempt in range(4):
            if context.tasker.stopping:
                return cur_img
            save_hit = context.run_recognition(SETTLEMENT_SAVE_NODE, cur_img)
            if save_hit and save_hit.hit:
                return cur_img
            dismiss_hit = context.run_recognition(SETTLEMENT_DISMISS_NODE, cur_img)
            if dismiss_hit and dismiss_hit.hit and dismiss_hit.best_result:
                target_box = _safe_popup_dismiss_box(dismiss_hit.best_result.box)
                logger.info(
                    f"[通用650] 结算页检测到遮挡弹窗（第{attempt + 1}次），先点击安全空白处关闭 {target_box}"
                )
                click_box_center(context, target_box)
                time.sleep(0.45)
                cur_img = capture(context)
                continue
            tacit_hit = context.run_recognition(SETTLEMENT_TACIT_NODE, cur_img)
            if tacit_hit and tacit_hit.hit and tacit_hit.best_result:
                logger.info(f"[通用650] 结算页检测到默契提升弹窗（第{attempt + 1}次），先关闭再读取数值")
                click_box_center(context, tacit_hit.best_result.box)
                time.sleep(0.45)
                cur_img = capture(context)
                continue
            break
        return cur_img

    @staticmethod
    def _click_settlement_favorite_once(context: Context) -> bool:
        """在结算页点击一次左下角「偏好」按钮（仅在确认仍处于保存记录页面时触发）."""
        img = capture(context)
        save_btn = context.run_recognition(SETTLEMENT_SAVE_NODE, img)
        if not (save_btn and save_btn.hit):
            return False
        pref_hits = _ocr_region(
            context,
            img,
            roi=[190, 615, 185, 75],
            expected=_lang_ocr("favorite"),
            threshold=0.52,
        )
        target_box = list(pref_hits[0].box) if pref_hits else [250, 637, 76, 32]
        scope = (
            "历史"
            if (Universal650State.persist_arena_watermark or Universal650State.arena_watermark_path)
            else "本轮"
        )
        logger.info(f"[通用650] 本局刷新{scope}最佳纪录(#1)，自动点亮结算页「偏好」 {target_box}")
        click_box_center(context, target_box)
        time.sleep(0.28)
        return True

    @staticmethod
    def _click_settlement_unlock_once(context: Context) -> bool:
        """在结算页单次解除 5800+ 系统自动锁（严格匹配 locked_active，绝不盲点避免把未锁档误锁）."""
        img = capture(context)
        save_btn = context.run_recognition(SETTLEMENT_SAVE_NODE, img)
        if not (save_btn and save_btn.hit):
            return False
        locked_hits = _ocr_region(
            context,
            img,
            roi=[30, 615, 190, 75],
            expected=_lang_ocr("locked_active"),
            threshold=0.52,
        )
        if not locked_hits:
            return False
        logger.info(f"[通用650] 普通留存档检测到系统自动锁「{locked_hits[0].text}」，单次点击解锁便于后续批量清理")
        click_box_center(context, locked_hits[0].box)
        time.sleep(0.28)
        return True

    @staticmethod
    def _read_settlement_notes_and_concertos(
        context: Context, image, *, rec_level: int = UNKNOWN
    ) -> tuple[dict[str, int], list[tuple[str, int | None]], int | None]:
        note_counts: dict[str, int] = {}
        concertos_ocr: list[tuple[str, int | None]] = []
        panel_score: int | None = None
        try:
            from custom.climb_tower_neural.note_ocr import normalize_image, read_inventory
            from custom.climb_tower_neural.note_setup_reader import read_settlement

            norm_img = image if image.shape[:2] == (720, 1280) else normalize_image(image)
            inv = read_inventory(context, norm_img, "settlement")
            Universal650RecordLogAction._last_read_notes_complete = bool(inv.get("complete", False))
            for k, v in (inv.get("counts") or {}).items():
                if v is not None and 0 <= int(v) <= NOTE_COUNT_LIMIT:
                    note_counts[k] = int(v)

            settle = read_settlement(context, norm_img, concerto_order=None)
            panel_score = settle.get("score")
            needs_wide_retry = (
                panel_score is None
                or panel_score < 2000
                or not _score_in_rank_bounds(panel_score, rec_level)
            )
            if needs_wide_retry:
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
                    in_bounds = [c for c in candidates if _score_in_rank_bounds(c, rec_level)]
                    if in_bounds:
                        panel_score = max(in_bounds)
                    else:
                        best_score = max(candidates)
                        if panel_score is None or best_score > panel_score:
                            panel_score = best_score
            panel_score, fix_msg = _validate_and_correct_panel_score(panel_score, rec_level)
            if fix_msg:
                logger.info(f"[通用650] {fix_msg}")
            for row in settle.get("actual_concertos") or []:
                nm = (row.get("name") or f"协奏#{row.get('slot', '?')}").strip()
                concertos_ocr.append((nm, row.get("level")))
        except Exception as exc:
            Universal650RecordLogAction._last_read_notes_complete = False
            logger.warning(f"[通用650] 结算页音符/协奏读取异常 (将保留已读部分): {exc}")
        return note_counts, concertos_ocr, panel_score
