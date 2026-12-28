"""650 赌局胜负判定、早退分解状态机（含高分自动解锁）与循环控制器。"""

from __future__ import annotations

import time

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition

from custom.climb_tower.climb_tower_loop import AscensionLoop, HOME_NODE_OFF
from custom.climb_tower.climb_tower_potential.state import State

from . import get_u650_logger
from .screen import _ocr_region, capture, click_box_center, read_wallet_coins
from .state import U650_SHOP_ABORT_NODE, Universal650State, _lang_ocr

logger = get_u650_logger()

SAFE_POPUP_DISMISS_MIN_Y = 665


def _safe_popup_dismiss_box(box) -> list[int]:
    """将弹窗「点击空白处关闭/继续」点击钳位到结算页底部安全空白带（潜能网格下方、垃圾桶与保存按钮之间）."""
    if box is None:
        return [620, SAFE_POPUP_DISMISS_MIN_Y - 5, 40, 20]
    try:
        x, y, w, h = int(box[0]), int(box[1]), int(box[2]), int(box[3])
    except (TypeError, IndexError, KeyError, ValueError):
        return [620, SAFE_POPUP_DISMISS_MIN_Y - 5, 40, 20]
    cy = y + h // 2
    if cy >= SAFE_POPUP_DISMISS_MIN_Y:
        return [x, y, w, h]
    cx = x + w // 2
    safe_x = max(540, min(740, cx))
    return [safe_x - 20, SAFE_POPUP_DISMISS_MIN_Y - 5, 40, 20]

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
            click_box_center(context, _safe_popup_dismiss_box(argv.box))
        if not Universal650State.gamble_650_triggered or Universal650State.gamble_650_resolved:
            return True

        time.sleep(0.45)
        img = capture(context)
        coins_after = read_wallet_coins(context, img)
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
                    img2 = capture(context)
                    hit_blank = context.run_recognition("星塔_点击空白处关闭_agent", img2)
                    if hit_blank and hit_blank.hit and hit_blank.best_result:
                        click_box_center(context, _safe_popup_dismiss_box(hit_blank.best_result.box))
                        continue
                    hit_tacit = context.run_recognition("星塔_默契提升_agent", img2)
                    if hit_tacit and hit_tacit.hit and hit_tacit.best_result:
                        click_box_center(context, hit_tacit.best_result.box)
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
            img = capture(context)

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
                click_box_center(context, hit_use.box)
                time.sleep(0.35)
                continue

            # 新版 UI：选潜能弹窗自带左上角退出，直接点退出弹放弃菜单
            take_pot = context.run_recognition("星塔_节点_进入潜能选择_agent", img)
            if take_pot and take_pot.hit:
                back_btn = self._find_top_left_exit(context, img)
                target_box = back_btn if back_btn is not None else [46, 20, 36, 36]
                logger.info(f"[通用650] 早退途中处于潜能选卡界面，直接点击左上角退出 {target_box}")
                click_box_center(context, target_box)
                time.sleep(0.35)
                continue

            if self._is_settlement_page(context, img):
                logger.info("[通用650] 已进入结算页，准备分解/放弃纪录")
                break

            auto_running_box = self._find_auto_advance_running(context, img)
            if auto_running_box is not None:
                logger.info(f"[通用650] 检测到右下角「自动前进中」，点击暂停自动前进 {auto_running_box}")
                click_box_center(context, auto_running_box)
                time.sleep(0.2)
                continue

            if self._clear_blocking_overlay_for_abort(context, img):
                time.sleep(0.3)
                continue

            if self._can_click_top_left_exit(context, img):
                fresh_img = capture(context)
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
                    click_box_center(context, [640, 645, 40, 20])
                    time.sleep(0.25)
                    continue
                if self._find_auto_advance_running(context, fresh_img) is not None:
                    continue

                back_btn = self._find_top_left_exit(context, fresh_img)
                target_box = back_btn if back_btn is not None else [46, 20, 36, 36]
                logger.info(f"[通用650] 自动前进已停止(或商店层)，点击左上角退出 {target_box}")
                click_box_center(context, target_box)
                time.sleep(0.35)
                continue

            time.sleep(0.25)

        # 阶段 B: 结算页高分自动解锁 + 销毁/分解纪录
        if not exited_tower:
            decompose_settlement_record(context)
            if context.tasker.stopping:
                return False

        Universal650State.aborted_this_run = True
        Universal650State.aborted_runs += 1
        Universal650State.clear_checkpoint()
        return True

    @staticmethod
    def _dismiss_reward_popup(context: Context, image) -> bool:
        for dismiss_node in ("星塔_点击空白处关闭_agent", "星塔_默契提升_agent"):
            d = context.run_recognition(dismiss_node, image)
            if d and d.hit and d.best_result:
                target_box = (
                    _safe_popup_dismiss_box(d.best_result.box)
                    if dismiss_node == "星塔_点击空白处关闭_agent"
                    else d.best_result.box
                )
                click_box_center(context, target_box)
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
            click_box_center(context, close_box)
            return True

        choice_pos = context.run_recognition("星塔_节点_对话选择_定位选项位置_agent", image)
        if choice_pos and choice_pos.hit and choice_pos.filtered_results:
            click_box_center(context, list(choice_pos.filtered_results[-1].box))
            return True

        next_line = _ocr_region(
            context,
            image,
            roi=[1100, 650, 180, 70],
            expected=_lang_ocr("next_skip"),
            threshold=0.65,
        )
        if next_line:
            click_box_center(context, [640, 360, 40, 40])
            return True

        dlg_icon = context.run_recognition("星塔_节点_进入对话_agent", image)
        if dlg_icon and dlg_icon.hit and dlg_icon.best_result:
            click_box_center(context, dlg_icon.best_result.box)
            return True
        return False

    @staticmethod
    def _is_outside_tower(context: Context, image) -> bool:
        for node in (
            "星塔_快速战斗按钮_agent",
            "星塔_进入星塔按钮_agent",
            "星塔_属性塔选择_agent",
            "星塔_星塔探索按钮_agent",
            "星塔_出发_agent",
            "通用_主页标记",
        ):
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
            click_box_center(context, tpl.best_result.box)
            return True
        ocr_hits = _ocr_region(
            context,
            image,
            roi=[300, 320, 760, 300],
            expected=_lang_ocr("modal_confirm"),
            threshold=0.58,
        )
        if ocr_hits:
            click_box_center(context, ocr_hits[0].box)
            return True
        return False

    @staticmethod
    def _dismiss_research_preview_modal(context: Context, image) -> bool:
        hits = _ocr_region(
            context,
            image,
            roi=[220, 95, 280, 65],
            expected=_lang_ocr("research_preview"),
            threshold=0.55,
        )
        if hits:
            logger.info(f"[通用650] 检测到误开「{hits[0].text}」弹窗，点击右上角关闭")
            click_box_center(context, [1008, 113, 38, 39])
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


def decompose_settlement_record(
    context: Context,
    *,
    max_steps: int = 45,
    post_confirm_cooldown_s: float = 3.5,
) -> bool:
    """在结算页自动解锁高分系统锁并点击垃圾桶/分解按钮销毁当前纪录，确认退回塔外后返回 ``True``。

    早退分解与 20 层淘汰档自动销毁共用此流程；不修改 ``Universal650State.aborted_this_run``。
    点击确认弹窗后进入短暂冷却，避免慢速模拟器切场淡出期间误重击垃圾桶坐标（与难度页「研究预览」重叠）。
    """
    act_cls = Universal650AbortAndDecomposeAction
    trash_clicks = 0
    confirm_cooldown_until = 0.0
    cooldown_sec = max(0.0, float(post_confirm_cooldown_s))
    for _ in range(max(5, int(max_steps))):
        if context.tasker.stopping:
            return False
        img = capture(context)

        if act_cls._is_outside_tower(context, img):
            logger.info("[通用650] 已退出结算页并完成纪录分解")
            return True

        if act_cls._dismiss_reward_popup(context, img):
            time.sleep(0.25)
            continue

        if act_cls._click_confirm_if_present(context, img):
            trash_clicks = 0
            confirm_cooldown_until = time.monotonic() + cooldown_sec
            time.sleep(0.35)
            continue

        if time.monotonic() < confirm_cooldown_until:
            time.sleep(0.25)
            continue

        save_btn = context.run_recognition("星塔_保存记录_agent", img)
        if save_btn and save_btn.hit:
            locked_hits = _ocr_region(
                context,
                img,
                roi=[30, 615, 190, 75],
                expected=_lang_ocr("locked_active"),
                threshold=0.5,
            )
            if locked_hits:
                logger.info(f"[通用650] 检测到高分纪录自动「{locked_hits[0].text}」，先点击解锁再销毁")
                click_box_center(context, locked_hits[0].box)
                trash_clicks = 0
                time.sleep(0.3)
                continue
            if trash_clicks >= 2:
                click_box_center(context, [60, 638, 110, 34])
                trash_clicks = 0
                time.sleep(0.3)
                continue

            pref_hits = _ocr_region(
                context,
                img,
                roi=[190, 615, 185, 75],
                expected=_lang_ocr("favorite"),
                threshold=0.55,
            )
            if pref_hits:
                px, py, _, _ = pref_hits[0].box
                trash_box = [max(400, int(px + 174)), max(620, int(py - 11)), 36, 36]
            else:
                trash_box = [432, 637, 30, 33]
            logger.info(f"[通用650] 点击结算页销毁纪录垃圾桶图标 {trash_box}")
            click_box_center(context, trash_box)
            trash_clicks += 1
            time.sleep(0.4)
            continue

        if act_cls._dismiss_research_preview_modal(context, img):
            time.sleep(0.35)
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
            click_box_center(context, decomp[0].box)
            time.sleep(0.35)
            continue

        time.sleep(0.25)

    final_img = capture(context)
    if act_cls._is_outside_tower(context, final_img):
        logger.info("[通用650] 已退出结算页并完成纪录分解")
        return True
    return False


@AgentServer.custom_action("u650_loop")
class Universal650LoopAction(CustomAction):
    """早退重开不扣目标局数；完整通关重置单局状态并交由 AscensionLoop 计次."""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        context.override_pipeline({U650_SHOP_ABORT_NODE: {"enabled": False}})
        if Universal650State.aborted_this_run:
            logger.info(f"[通用650] 本局为早退重开({Universal650State.abort_reason})，不消耗剩余目标局数，继续下一局！")
            logger.info(f"[通用650] 早退策略诊断 | {Universal650State.plus3_summary_text()} | "
                        f"{Universal650State.experiment_settings_text()}")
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
