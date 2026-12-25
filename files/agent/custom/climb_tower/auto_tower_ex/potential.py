"""纯潜能决策、库存模型与改档收益。"""

from __future__ import annotations

from typing import NamedTuple


POTENTIAL_EDIT_LIMIT = 5


class CoreProgress(NamedTuple):
    missing: int
    unopened: tuple[str, ...]
    movable: int
    after_edit: int
    changes: dict[str, int]
    retained_optional_levels: int | None = None


class _PotentialInventory(NamedTuple):
    """同一时点的潜能库存。选牌、商店、事件与结算共用改档口径。"""
    levels: dict[tuple[str, str], int]
    gaps: dict[tuple[str, str], int]
    unopened: dict[tuple[str, str], int]
    surplus: dict[tuple[str, str], int]

    @property
    def movable(self) -> int:
        return min(POTENTIAL_EDIT_LIMIT, sum(self.surplus.values()))

    @property
    def transferable(self) -> int:
        return min(self.movable, sum(self.gaps.values()))

    @property
    def direct_room(self) -> int:
        return sum(self.gaps.values()) - self.transferable

    def donor_gain(self, old: int, new: int) -> int:
        return _donor_edit_gain(old, new, sum(self.surplus.values()), sum(self.gaps.values()))

    def free_slots(self, role: str, main: str) -> int:
        return (6 if role == main else 5) - sum(tk == role for tk, _ in self.levels)

    def missing_for(self, role: str) -> int:
        return sum(tk == role for tk, _ in self.unopened)


def _donor_levels(level: int) -> int:
    return max(0, min(6, level) - 1)


def _donor_edit_gain(old: int, new: int, surplus: int, gaps: int) -> int:
    added = _donor_levels(new) - _donor_levels(old)
    return min(POTENTIAL_EDIT_LIMIT, surplus + added, gaps) - min(POTENTIAL_EDIT_LIMIT, surplus, gaps)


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


class _Offer(NamedTuple):
    """一张牌的只读特征。index 是回到当前屏幕的唯一引用。"""
    index: int
    role: str
    old: int
    new: int
    span: int
    rank: int
    sub_rank: int
    in_preset: bool
    in_owned: bool
    optional: bool
    target: bool
    must: bool
    lv6: bool
    main_target: bool
    secondary: bool
    missing_main: bool
    forbidden: bool
    identity: tuple[str, str]
    direct_gain: int
    opens_lv6: bool
    defer_opening: bool
    frees_slot: bool

    @property
    def plus3(self) -> bool:
        return self.old == 0 and self.new == 3


class _Donor(NamedTuple):
    card: _Offer
    gain: int
    priority: int
    pending: int
    missing: int
    slot_blocked: bool
    legacy_cap: bool

    def order(self):
        return -self.gain, self.card.old == 0, self.card.plus3, -self.priority


class _SealCandidate(NamedTuple):
    """预设白名单内可用于封口降权的新卡候选（绝不触碰预设外未标卡）."""
    card: _Offer
    priority: int
    free_slots: int

    def order(self):
        return -self.priority, self.card.new != 2, self.free_slots, self.card.index


class _Pick(NamedTuple):
    """card 为空时交由宿主刷新或兜底。仅名册重新确认的牌需要写回身份。"""
    card: _Offer | None
    reason: str
    normalize: bool = False


class _PotentialDecision(NamedTuple):
    """单屏决策。输入只含数值与名册特征，可重放，不访问客户端或全局状态。"""
    inventory: _PotentialInventory
    offers: tuple[_Offer, ...]
    donors: tuple[_Donor, ...]
    visits: int
    main: str
    prefer_support: bool
    enhance: bool
    has_plus2: bool
    plus3_threshold: int | None
    compare_opening: bool
    stop_loss: bool
    dynamic_cap: bool
    can_search_once: bool
    restricted: bool
    refreshed: bool
    remaining_plus3: int | None
    final_tail: bool
    hypercarry: HypercarryProgress | None
    light_mode: bool
    cross_span: bool
    lock_main: bool
    yield_assist: bool
    hunt_main: bool
    rich_search: bool
    seal_candidates: tuple[_SealCandidate, ...] = ()

    @property
    def late(self) -> bool:
        return self.visits in (3, 4)

    def choose(self) -> tuple[_Pick, frozenset[str]]:
        reasons = set()
        action = self._select(reasons)
        if action.card is None and not self.enhance and self.seal_candidates:
            sealed = self._seal_role_with_whitelist()
            if sealed is not None:
                return sealed, frozenset(reasons)
        return action, frozenset(reasons)

    def _seal_role_with_whitelist(self) -> _Pick | None:
        """利用主控6/援护5持卡权重断崖，在队友仍缺未开核时优先用预设白名单替补封口降权."""
        best = min(self.seal_candidates, key=_SealCandidate.order, default=None)
        if best is None:
            return None
        return _Pick(best.card, f"替补白名单封口降权(余{best.free_slots}槽)", True)

    def _select(self, reasons: set[str]) -> _Pick:
        valid = [p for p in self.offers if p.in_preset]
        cores = [p for p in valid if not p.optional or p.target]
        if self.plus3_threshold is not None:
            action = self._visible_plus3(self.plus3_threshold, reasons)
            if action is not None:
                return action

        # 旧核 +1 与已有供体 +2（已持备选或已持 Lv.1+♥ 机制卡）同屏时，全楼层优先拿净补 +2 级。
        core_plus1_only = self._core_plus1_only(cores)
        if core_plus1_only:
            upgrades = [d for d in self.donors if d.card.old and d.card.span == 2 and d.gain >= 2]
            if upgrades and any(not p.optional for p in cores):
                return self._take_donor(min(upgrades, key=_Donor.order), "已有供体 +2 优先于核心 +1")

        competing = self.late and core_plus1_only

        opening = self._open_core(valid)
        if opening is not None:
            return _Pick(opening, "优先开缺核", True)

        if self.stop_loss:
            if (not cores or competing) and (self.late or self.refreshed):
                action = self._regular_donor(bool(cores), reasons)
                if action is not None:
                    return action
            if cores:
                valid = cores
        if not valid:
            return _Pick(None, "无符合条件的预设候选")
        if self.enhance:
            return self._enhancement(valid)
        return self._ordinary(valid)

    def _core_plus1_only(self, cores) -> bool:
        return (bool(cores)
                and all(p.old >= 1 and p.span == 1
                        and p.lv6 and not p.frees_slot for p in cores)
                and not any(p.old == 0 and p.span > 0 and p.target for p in self.offers))

    def _open_core(self, valid) -> _Offer | None:
        if not self.compare_opening:
            return None
        upgrades = [p for p in valid if not p.optional]
        if any(p.old < 1 or p.span != 1 or not p.lv6 for p in upgrades):
            return None
        late = self.late and self.dynamic_cap
        choices = []
        for p in self.offers:
            if not p.opens_lv6:
                continue
            role, _ = p.identity
            if not late and not any(u.role == role for u in upgrades):
                continue
            if self.inventory.free_slots(role, self.main) <= 1 and any(
                v.role == role and v.new == 6 for v in valid
            ):
                continue
            choices.append(p)
        return min(choices, key=lambda p: (p.secondary, p.identity[0] != self.main), default=None)

    @staticmethod
    def _take_donor(donor: _Donor, reason: str) -> _Pick:
        return _Pick(donor.card, f"{reason}，净补{donor.gain}级", True)

    def _visible_plus3(self, threshold: int, reasons) -> _Pick | None:
        deferred = False
        for p in self.offers:
            if p.forbidden or p.span <= 0:
                continue
            if not p.old and p.target:
                if not p.defer_opening:
                    return None
                deferred = True
                threshold = max(threshold, 2)
            if p.frees_slot:
                return None
            if p.direct_gain > 0:
                threshold = max(threshold, p.direct_gain + int(bool(self.inventory.unopened)))
        choices = []
        for d in self.donors:
            if not d.card.plus3:
                continue
            role = d.card.identity[0]
            if d.slot_blocked:
                reasons.add("替补常规位不足")
            elif (
                not d.card.old
                and d.missing > 0
                and (self.inventory.free_slots(role, self.main) - d.missing) < 2
            ):
                reasons.add("替补+3防卡池断崖")
            elif d.gain >= threshold:
                choices.append(d)
        if not choices:
            return None
        if deferred and self.can_search_once:
            return _Pick(None, "暂缓开核 +1，按预算搜核一次")
        return self._take_donor(min(choices, key=_Donor.order), "接有效备选 +3")

    def _plus3_reserve(self, gain: int) -> str:
        """只为兜底估算余次。全程 +3 优先分支按实际净增比较。"""
        left = self.remaining_plus3
        if left is None:
            return "+3已用次数未核实"
        if left > sum(goal == 6 for goal in self.inventory.unopened.values()):
            return ""
        if self.dynamic_cap and self.late and gain == 2 and (left >= 2 or (left == 1 and self.final_tail)):
            return ""
        return "剩余+3不足以覆盖未开六级核心与替补"

    def _regular_donor(self, competing: bool, reasons) -> _Pick | None:
        if not competing and any(p.span > 0 and p.target for p in self.offers):
            return None
        blocked = False
        choices = []
        for d in self.donors:
            p = d.card
            new = not p.old
            if competing and p.new < 2:
                continue
            crowded = d.missing or d.pending > 2
            if crowded and (new or not (competing or self.dynamic_cap)) and not (
                p.plus3 and self.dynamic_cap and self.late
            ):
                rejection = "替补所属角色仍缺目标或缺级较多"
            elif new and self.visits == 2 and p.new != 2:
                continue
            elif d.slot_blocked:
                blocked = True
                rejection = "替补常规位不足"
            elif competing and d.gain < (1 if new and p.new == 2 else 2):
                rejection = "替补+3无法净转两级"
            elif d.gain <= 0:
                if new and (self.inventory.gaps or self.inventory.unopened):
                    blocked = True
                rejection = "替补无净补级"
            else:
                rejection = self._plus3_reserve(d.gain) if p.plus3 else ""
                if not rejection and d.legacy_cap and (new or not competing):
                    rejection = "替补总等级封顶"
            if not rejection:
                choices.append(d)
            elif p.plus3:
                reasons.add(rejection)
        if not choices:
            return _Pick(None, "备选无安全卡位或增益") if blocked and not competing else None
        donor = min(choices, key=_Donor.order)
        if not competing and self._search_instead(donor):
            return _Pick(None, "保留一次搜核机会")
        return self._take_donor(donor, "替补优先于核心+1" if competing else "后段替补止损")

    def _search_instead(self, d: _Donor) -> bool:
        if not self.can_search_once:
            return False
        if self.dynamic_cap and (self.restricted or (d.card.old and not self.inventory.unopened)
                                 or (d.card.plus3 and d.gain == 2)):
            return False
        if self.late and not d.card.old and d.card.new == 2 and not d.pending:
            return False
        return d.pending > 0 or (d.gain == 1 and bool(self.inventory.unopened) and not self.restricted)

    def _upgrade_order(self, p: _Offer) -> int:
        if p.span == 1 and p.old == 5:
            return 0
        if self.has_plus2 and p.span == 1 and p.old == 4:
            return 2
        return 1

    def _enhancement(self, valid) -> _Pick:
        hp = self.hypercarry
        if hp and self.visits < 3:
            cross = self.cross_span and hp.regular >= 6 and hp.upgradable == 3

            def key(p):
                finish = p.main_target and p.new >= 6
                # 只有首个补位窗口允许主控满级优先于跨度；♥ 心标仅作同阶同跨度破平。
                head = (not finish, -p.span, p.secondary) if cross else (-p.span, not finish, p.secondary)
                assist = self.yield_assist and p.role != self.main and p.new >= 6
                return (*head, not p.main_target, assist, self._upgrade_order(p), p.rank, p.sub_rank)

            chosen = min(valid, key=key)
            if cross and chosen.span < max(p.span for p in valid):
                return _Pick(chosen, "偏主控强化跨跨度腾位(3->2)")
            return _Pick(chosen, "偏主控强化")
        if self.light_mode:
            chosen = min(valid, key=lambda p: (
                p.span < 2, p.role != self.main, self._upgrade_order(p), p.secondary, p.rank, p.sub_rank,
            ))
        elif self.prefer_support:
            chosen = min(valid, key=lambda p: (
                -p.span, p.new != 6, self._upgrade_order(p) if self.has_plus2 else 1,
                p.role == self.main, p.secondary, -p.old, p.rank, p.sub_rank,
            ))
        else:
            chosen = min(valid, key=lambda p: (
                p.span < 2, p.rank, self._upgrade_order(p), p.secondary, p.sub_rank,
            ))
        return _Pick(chosen, "强化")

    def _ordinary(self, valid) -> _Pick:
        hp = self.hypercarry
        if hp and self.lock_main and hp.regular >= 6:
            openings = [p for p in valid if p.missing_main]
            if openings:
                chosen = min(openings, key=lambda p: (-p.span, p.secondary, p.rank, p.sub_rank))
                return _Pick(chosen, "偏主控优先接住主控缺核")

        yield_early = hp and self.yield_assist and self.visits < 3
        if yield_early and self.hunt_main:
            if self.visits == 0 and not any(p.main_target or p.must for p in valid):
                return _Pick(None, "偏主控5层前找主控")
            if all(p.role != self.main and not p.old and p.span >= 3 for p in valid):
                return _Pick(None, "偏主控+3保护让牌")

        def key(p):
            # 备选优先集中升级，核心同档优先开卡；♥ 心标仅在同屏同阶同跨度时破平。
            owned = (p.old < 1) if p.optional else p.in_owned
            head = (p.rank, owned, -p.span)
            tail = (self._upgrade_order(p) if self.has_plus2 else 1, p.secondary, p.sub_rank)
            if not yield_early:
                return (*head, *tail)
            assist = p.role != self.main
            bucket = 2 if p.optional else int(assist and not p.old and p.span >= 3)
            finish = p.old >= 1 and p.new >= 6
            frees = hp.regular >= 6 and hp.upgradable == 3 and p.main_target and finish
            return (bucket, assist and finish, *head, not frees, *tail)

        chosen = min(valid, key=key)
        if self.rich_search and chosen.old >= 1 and chosen.span == 1 and chosen.rank >= 8:
            return _Pick(None, "冲顶模式前期高富局刷新搏大核")
        return _Pick(chosen, "常规选牌")
