"""星塔随机事件自定义规则（650 赌局、Event 102/103/107/108）与事件识别器。"""

from __future__ import annotations

import re

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_recognition import CustomRecognition

from custom.climb_tower.climb_tower_event.custom_rules import custom_rule
from custom.climb_tower.climb_tower_event.main import EventRecognition
from custom.climb_tower.climb_tower_event.models import Choice, EventInfo
from custom.climb_tower.climb_tower_potential.state import State

from . import facade_attr, get_u650_logger
from .ceiling_core import EconomyEngine, build_ledger_from_runtime_state
from .harmony import NOTE_COUNT_LIMIT
from .preset import LANG_EVENT_KEYWORDS
from .progress import (
    _donor_inventory_reliable,
    _effective_donor_enabled,
    _get_event_note_profile,
    _hypercarry_progress,
    _potential_edit_inventory,
    _role_can_supply_levels,
)
from .screen import capture, read_wallet_coins
from .state import Universal650State, _match_melody_in_text

logger = get_u650_logger()

@custom_rule("u650_ceiling_choose_event")
def u650_ceiling_choose_event(
    context: Context,
    rule: dict,
    event_info: EventInfo,
    matched_choices: list[Choice],
) -> Choice | None:
    """统一连续冲顶事件求解器：当 enable_ceiling_core=True 时评估全事件选项上分位 %DPS，否则无损穿透下方规则."""
    st = Universal650State
    if not st.enable_ceiling_core or event_info is None or not getattr(event_info, "choices", None):
        return None

    choices = list(event_info.choices)
    # 零点击尝试刷新场景左下角音符条（失败静默沿用现有缓存）
    try:
        img_s = getattr(getattr(context, "tasker", None), "controller", None)
        img_s = getattr(img_s, "cached_image", None) if img_s is not None else None
        if img_s is not None and getattr(img_s, "size", 0) > 0:
            from custom.climb_tower_neural.note_ocr import normalize_image, read_inventory

            norm_img = img_s if img_s.shape[:2] == (720, 1280) else normalize_image(img_s)
            inv = read_inventory(context, norm_img, "scene")
            scene_counts = {
                str(k): int(v)
                for k, v in (inv.get("counts") or {}).items()
                if v is not None and 0 <= int(v) <= NOTE_COUNT_LIMIT
            }
            if scene_counts:
                st.note_counts.update(scene_counts)
                core_set = set(st.core_note_ids)
                if inv.get("complete") or len([k for k in scene_counts if k not in core_set]) >= 4:
                    st.junk_note_count = sum(v for k, v in st.note_counts.items() if k not in core_set)
    except Exception:
        pass

    coins_read = -1
    if context is not None:
        try:
            ctrl = getattr(getattr(context, "tasker", None), "controller", None)
            img_c = getattr(ctrl, "cached_image", None) if ctrl is not None else None
            if img_c is not None:
                coins_read = read_wallet_coins(context, img_c)
            if coins_read < 0:
                img_c = capture(context)
                if img_c is not None:
                    coins_read = read_wallet_coins(context, img_c)
        except Exception:
            coins_read = -1

    eff_coins = coins_read if coins_read >= 0 else (900 if st.gamble_650_won else 450)
    ledger = build_ledger_from_runtime_state(coins=eff_coins, in_shop=False)
    econ = EconomyEngine(ledger)
    picked = econ.evaluate_event_choices(choices, eff_coins)
    if picked is None:
        return None

    cons_best = str(getattr(picked, "consequence", "") or "").strip()
    # 若钱包读数缺失且最优项需要花费金币（非扣血/非扣音符），安全回退下方规则防误点买不起的选项
    if (
        coins_read < 0
        and not EconomyEngine._RE_SPEND_HP.search(cons_best)
        and not EconomyEngine._RE_SPEND_NOTES.search(cons_best)
        and EconomyEngine._RE_SPEND_COIN.search(cons_best)
    ):
        return None

    # 若命中确定性定向音符奖励（无随机、无概率），同步更新本地音符库存缓存
    if cons_best and not EconomyEngine._RE_SPEND_NOTES.search(cons_best) and not EconomyEngine._RE_NOTE_PROB.search(cons_best):
        rand_kws = ("随机", "隨機", "random", "ランダム", "랜덤", "랜럼")
        if not any(rk in cons_best.lower() for rk in rand_kws):
            mel = _match_melody_in_text(cons_best)
            if mel:
                m_nc = EconomyEngine._RE_NOTE_COUNT.search(cons_best)
                add_n = 0
                if m_nc:
                    for g in m_nc.groups():
                        if g and g.isdigit():
                            add_n = int(g)
                            break
                if add_n > 0:
                    st.note_counts[mel] = min(NOTE_COUNT_LIMIT, st.note_counts.get(mel, 0) + add_n)

    logger.info(f"[通用650] 连续冲顶事件决策 -> 「{picked.text}」({cons_best}, 金币={coins_read})")
    return picked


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
        img = capture(context)
    coins = read_wallet_coins(context, img) if img is not None else -1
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


def _find_30_coin_choice(event_info: EventInfo | None) -> Choice | None:
    """查找事件中明确免费赠送 30 辉光币的保守选项（兼容五区服后果文本）."""
    if event_info is None or not getattr(event_info, "choices", None):
        return None
    spend_kws = ("消耗", "spend", "消費", "소모")
    coin30_re = re.compile(
        r"(?:获得|獲得|obtain\s*\S{0,6})\s*30(?!\d)|30\s*枚\s*獲得|30(?:0|(?![\d%]))\D{0,4}?획득",
        re.IGNORECASE,
    )
    for ch in event_info.choices:
        cons = (ch.consequence or "").strip()
        if not cons:
            continue
        cons_low = cons.lower()
        if any(sk in cons_low for sk in spend_kws):
            continue
        if coin30_re.search(cons):
            return ch
    return None


@custom_rule("u650_pick_free_potential")
def u650_pick_free_potential(
    context: Context,
    rule: dict,
    event_info: EventInfo,
    matched_choices: list[Choice],
) -> Choice | None:
    """免费潜能事件（含 Event127 免费援护潜能 vs 免费 5 音符）：
    当仅匹配到限定援护免费潜能、同屏存在免费音符项且全队援护已基本毕业（无未开核且总缺级 <= 1）时，
    放行让后续规则改领免费音符冲彩评；其余情况直接领取免费潜能。
    """
    if not matched_choices:
        return None
    kw = LANG_EVENT_KEYWORDS.get(Universal650State.lang) or LANG_EVENT_KEYWORDS["cn"]
    sup_kws = kw["support"] + ("援护", "援護", "Support", "支援", "지원")
    non_sup = [c for c in matched_choices if not any(k in (c.consequence or "") for k in sup_kws)]
    if non_sup:
        return non_sup[0]

    if event_info is not None and _donor_inventory_reliable():
        spend_kws = ("消耗", "spend", "消費", "소모")
        note_kws = ("音符", "musical note", "소리")
        has_free_notes = any(
            not any(sk in (ch.consequence or "").lower() for sk in spend_kws)
            and any(nk in (ch.consequence or "").lower() for nk in note_kws)
            for ch in (event_info.choices or ())
        )
        if has_free_notes:
            st = Universal650State
            inv = facade_attr("_potential_edit_inventory", _potential_edit_inventory)()
            supports = [r for r in st.trekker_order if r != st.main_trekker]
            if supports:
                sup_unop = sum(inv.missing_for(r) for r in supports)
                sup_gap = sum(v for (tk, _), v in inv.gaps.items() if tk in supports)
                if sup_unop == 0 and sup_gap <= 1:
                    logger.info("[通用650] 免费援护事件：全队援护核心已基本毕业(缺级<=1)，转领免费音符保彩评")
                    return None
    return matched_choices[0]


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
    if st.shop_visits >= 3 and assist_choice and main_choice and _effective_donor_enabled():
        inventory = facade_attr("_potential_edit_inventory", _potential_edit_inventory)()
        main = st.main_trekker
        if not inventory.unopened and inventory.gaps and all(role == main for role, _ in inventory.gaps):
            # 援护已满时，先看便宜的援护选项是否还有可转移收益。
            can_transfer = any(
                _role_can_supply_levels(role, inventory)
                for role in st.trekker_order if role != main
            )
            if not can_transfer and context is not None:
                controller = getattr(getattr(context, "tasker", None), "controller", None)
                image = getattr(controller, "cached_image", None)
                coins = read_wallet_coins(context, image) if image is not None else -1
                if coins >= 160:
                    logger.info("[通用650] Event102 援护无可转移增量，选主控直接补级")
                    return main_choice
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
                        img = capture(context)
                    if img is not None:
                        coins = read_wallet_coins(context, img)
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
    if _donor_inventory_reliable():
        inv = facade_attr("_potential_edit_inventory", _potential_edit_inventory)()
        supports = [r for r in st.trekker_order if r != main_tk]
        if supports:
            sup_unop = sum(inv.missing_for(r) for r in supports)
            sup_gap = sum(v for (tk, _), v in inv.gaps.items() if tk in supports)
            if sup_unop == 0 and sup_gap <= 2:
                main_need = inv.missing_for(main_tk) > 0 or any(tk == main_tk for tk, _ in inv.gaps)
                coins_now = -1
                if context is not None:
                    try:
                        img = getattr(context.tasker.controller, "cached_image", None)
                        if img is None:
                            img = capture(context)
                        if img is not None:
                            coins_now = read_wallet_coins(context, img)
                    except Exception:
                        coins_now = -1
                if main_need and main_choice is not None and coins_now >= 160:
                    logger.info(f"[通用650] Event102 援护核心已近满(缺级={sup_gap})，切选160币主控潜能(金币={coins_now})")
                    return main_choice
                safe_30 = _find_30_coin_choice(event_info) or _find_free_leave_choice(event_info)
                if safe_30 is not None and (not main_need or (0 <= coins_now < 160)):
                    logger.info(f"[通用650] Event102 援护已近满且无需120币盲抽，改拿保守项「{safe_30.consequence or safe_30.text}」省币")
                    return safe_30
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
                        paid_coins = read_wallet_coins(context, img_c)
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
        coins = read_wallet_coins(context, img_c) if img_c is not None else -1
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
            img = capture(context)
        coins = read_wallet_coins(context, img) if img is not None else -1
        if coins >= keep_coins:
            logger.info(
                f"[通用650] 金币充裕({coins}>={keep_coins}, 档位={profile.name})，跳过5随机音符换150币改保音符"
            )
            return None
    return matched_choices[0]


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
