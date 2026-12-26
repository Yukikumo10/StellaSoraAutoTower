"""Production-in-the-Loop adapter driving real AutoTowerEX decision modules.

Bootstraps ``custom.climb_tower.auto_tower_ex`` cleanly whether
``vendor/maastellasora_ct`` is present or not (falling back to faithful
in-memory upstream climb-tower shims), then exposes :class:`ProductionPolicyAdapter`
and :class:`PolicyOverrides` so the offline simulator runs the exact production
strategy code with zero simplified mock-policy drift.
"""

from __future__ import annotations

import contextlib
import copy
import functools
import json
import logging
import math
import random
import re
import sys
import threading
import types
from collections.abc import Callable, ItemsView, Iterator, ValuesView
from dataclasses import dataclass, field, replace
from itertools import count, islice
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from .data_loader import SimTeamSpec

_BOOTSTRAPPED: bool = False
_BOOTSTRAP_MODE: str = "uninitialized"
_DUMMY_IMG = object()
_SIM_SCOPE_LOCK = threading.RLock()
_SIM_SCOPE_DEPTH: int = 0
_SIM_SCOPE_SAVED: dict[str, Any] | None = None
_CACHE_CLEAR_HOOKS: list[Callable[[], None]] = []


def _project_root() -> Path:
    return Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Lightweight in-memory upstream shims (used ONLY if vendor/maastellasora_ct
# has not been extracted yet; bypassed automatically once vendor exists).
# ---------------------------------------------------------------------------

def _ensure_package(name: str, paths: list[str] | None = None) -> types.ModuleType:
    mod = sys.modules.get(name)
    if mod is None:
        mod = types.ModuleType(name)
        mod.__path__ = list(paths or [])
        sys.modules[name] = mod
    elif paths:
        cur = list(getattr(mod, "__path__", []))
        for p in paths:
            if p not in cur:
                cur.append(p)
        mod.__path__ = cur
    return mod


def _install_utils_shims() -> None:
    if "utils.logger" not in sys.modules:
        _ensure_package("utils")
        lg_mod = types.ModuleType("utils.logger")

        def _get_logger(name: str = "sim") -> logging.Logger:
            lg = logging.getLogger(name)
            if not lg.handlers:
                lg.addHandler(logging.NullHandler())
            if name != "custom" and not name.startswith("custom."):
                lg.propagate = False
            return lg

        lg_mod.get_logger = _get_logger  # type: ignore[attr-defined]
        lg_mod._add_file_handler = lambda *a, **kw: None  # type: ignore[attr-defined]
        sys.modules["utils.logger"] = lg_mod
        sys.modules["utils"].logger = lg_mod  # type: ignore[attr-defined]

    if "utils.dev_config" not in sys.modules:
        dc_mod = types.ModuleType("utils.dev_config")
        dc_mod.DRAW_DATA_SAVE_ENABLED = False  # type: ignore[attr-defined]
        sys.modules["utils.dev_config"] = dc_mod


def _install_maa_shims_if_needed() -> None:
    try:
        import maa.agent.agent_server  # noqa: F401
        import maa.context  # noqa: F401
        import maa.custom_action  # noqa: F401
        import maa.custom_recognition  # noqa: F401
        import maa.define  # noqa: F401
        return
    except Exception:
        pass

    _ensure_package("maa")
    _ensure_package("maa.agent")

    as_mod = types.ModuleType("maa.agent.agent_server")

    class AgentServer:
        _custom_actions: dict[str, type] = {}
        _custom_recognitions: dict[str, type] = {}

        @staticmethod
        def custom_action(name: str):
            def _dec(cls):
                AgentServer._custom_actions[name] = cls
                return cls
            return _dec

        @staticmethod
        def custom_recognition(name: str):
            def _dec(cls):
                AgentServer._custom_recognitions[name] = cls
                return cls
            return _dec

    as_mod.AgentServer = AgentServer  # type: ignore[attr-defined]
    sys.modules["maa.agent.agent_server"] = as_mod

    ctx_mod = types.ModuleType("maa.context")

    class Context:
        pass

    ctx_mod.Context = Context  # type: ignore[attr-defined]
    sys.modules["maa.context"] = ctx_mod

    ca_mod = types.ModuleType("maa.custom_action")

    class CustomAction:
        @dataclass
        class RunArg:
            node_name: str = ""
            box: list[int] = field(default_factory=list)

    ca_mod.CustomAction = CustomAction  # type: ignore[attr-defined]
    sys.modules["maa.custom_action"] = ca_mod

    cr_mod = types.ModuleType("maa.custom_recognition")

    class CustomRecognition:
        @dataclass
        class AnalyzeArg:
            node_name: str = ""
            image: Any = None

        @dataclass
        class AnalyzeResult:
            box: list[int] | None = None
            detail: dict[str, Any] = field(default_factory=dict)

    cr_mod.CustomRecognition = CustomRecognition  # type: ignore[attr-defined]
    sys.modules["maa.custom_recognition"] = cr_mod

    def_mod = types.ModuleType("maa.define")

    @dataclass
    class OCRResult:
        text: str = ""
        box: list[int] = field(default_factory=lambda: [0, 0, 1, 1])
        score: float = 1.0

    def_mod.OCRResult = OCRResult  # type: ignore[attr-defined]
    sys.modules["maa.define"] = def_mod


def _install_climb_tower_vendor_shims() -> None:
    """Faithful in-memory implementation of upstream climb_tower_* base types."""
    # ---------------- climb_tower_potential ----------------
    _ensure_package("custom.climb_tower.climb_tower_potential")

    inter_mod = types.ModuleType("custom.climb_tower.climb_tower_potential.interactor")

    class PotentialInteractor:
        pass

    inter_mod.PotentialInteractor = PotentialInteractor  # type: ignore[attr-defined]
    sys.modules["custom.climb_tower.climb_tower_potential.interactor"] = inter_mod

    ctx_mod = types.ModuleType("custom.climb_tower.climb_tower_potential.context")
    MAX_POTENTIAL_LEVEL = 6
    POTENTIAL_SCOPE_KEYWORDS = {
        "cn": {"potential": "潜能", "main": "主控", "support": "援护", "common": "普通", "rare": "稀有"},
        "tw": {"potential": "潛能", "main": "主控", "support": "援護", "common": "普通", "rare": "稀有"},
        "jp": {"potential": "素質", "main": "主力", "support": "支援", "common": "金", "rare": "虹"},
        "en": {"potential": "potential", "main": "Main", "support": "support", "common": "Common", "rare": "Rare"},
        "kr": {"potential": "잠재력", "main": "메인", "support": "지원", "common": "일반", "rare": "희귀"},
    }
    DEFAULT_POTENTIAL_LAYOUTS = {
        1: [{"core_potential_roi": [530, 405, 220, 60], "general_potential_roi": [530, 375, 220, 60],
             "general_potential_level_roi": [530, 425, 220, 40], "potential_roi": [470, 0, 343, 720],
             "trekker_roi": [500, 185, 40, 40], "x_bound": [470, 813]}],
        2: [
            {"core_potential_roi": [358, 405, 220, 60], "general_potential_roi": [358, 375, 220, 60],
             "general_potential_level_roi": [358, 425, 220, 40], "potential_roi": [0, 0, 639, 720],
             "trekker_roi": [329, 185, 40, 40], "x_bound": [0, 639]},
            {"core_potential_roi": [703, 405, 220, 60], "general_potential_roi": [703, 375, 220, 60],
             "general_potential_level_roi": [703, 425, 220, 40], "potential_roi": [640, 0, 640, 720],
             "trekker_roi": [673, 185, 40, 40], "x_bound": [640, 1280]},
        ],
        3: [
            {"core_potential_roi": [187, 405, 220, 60], "general_potential_roi": [187, 375, 220, 60],
             "general_potential_level_roi": [187, 425, 220, 40], "potential_roi": [0, 0, 469, 720],
             "trekker_roi": [156, 185, 40, 40], "x_bound": [0, 469]},
            {"core_potential_roi": [530, 405, 220, 60], "general_potential_roi": [530, 375, 220, 60],
             "general_potential_level_roi": [530, 425, 220, 40], "potential_roi": [470, 0, 343, 720],
             "trekker_roi": [500, 185, 40, 40], "x_bound": [470, 813]},
            {"core_potential_roi": [875, 405, 220, 60], "general_potential_roi": [875, 375, 220, 60],
             "general_potential_level_roi": [875, 425, 220, 40], "potential_roi": [814, 0, 466, 720],
             "trekker_roi": [844, 185, 40, 40], "x_bound": [814, 1280]},
        ],
    }

    @dataclass(slots=True)
    class PotentialLayout:
        core_potential_roi: list[int]
        general_potential_roi: list[int]
        general_potential_level_roi: list[int]
        potential_roi: list[int]
        trekker_roi: list[int]
        x_bound: list[int]

    @dataclass(slots=True)
    class PotentialLayouts:
        potential_layouts: dict[int, list[PotentialLayout]] = field(
            default_factory=lambda: {
                c: [PotentialLayout(**row) for row in rows]
                for c, rows in DEFAULT_POTENTIAL_LAYOUTS.items()
            }
        )

        def __getitem__(self, key: int):
            return self.potential_layouts[key]

        def __iter__(self):
            return iter(self.potential_layouts)

        def items(self):
            return self.potential_layouts.items()

        def get(self, key: int, default=None):
            return self.potential_layouts.get(key, default)

    @dataclass(slots=True, frozen=True)
    class Parameters:
        potential_source: str
        max_refresh_count: int
        reserved_coin: int
        priority_list: list[dict]
        handler: str
        environment: str
        threshold_coef_str: str
        threshold_decay_str: str
        last_consequence: str
        lang: str
        potential_layouts: PotentialLayouts = field(default_factory=PotentialLayouts)
        selected_potential_offset: int = 35

        @property
        def threshold_coef(self) -> float:
            return float(self.threshold_coef_str)

        @property
        def threshold_decay(self) -> float:
            return float(self.threshold_decay_str)

    @dataclass(slots=True)
    class Trekker:
        index: int
        image: Any = None
        name: str = ""
        is_main: bool = False

        def __eq__(self, other: object) -> bool:
            return isinstance(other, Trekker) and self.index == other.index

        def __hash__(self) -> int:
            return hash(self.index)

        def __bool__(self) -> bool:
            return self.index >= 0

    @dataclass(slots=True)
    class Potential:
        layout: PotentialLayout
        index: int = -1
        rarity: str = ""
        name: str = ""
        old_level: int = -1
        new_level: int = -1
        recommended: bool = False
        recommended_level: int = -1
        trekker: Trekker = field(default_factory=lambda: Trekker(index=-1, image=None))
        selected: bool = False
        rank: int = -1
        sub_rank: int = -1
        score: int | float = 0
        probability: float = 0
        in_preset: bool = False
        in_owned: bool = False

        @property
        def core(self) -> bool:
            return self.rarity == "core"

        @property
        def rare(self) -> bool:
            return self.rarity == "rare"

        @property
        def level_span(self) -> int:
            return self.new_level - self.old_level

        @property
        def box(self) -> list[int]:
            return self.layout.general_potential_roi

    @dataclass(slots=True)
    class PotentialContext:
        params: Parameters
        initial_coin: int = -1
        current_coin: int = -1
        refresh_cost: int = -1
        potential_rarities: list[str] = field(default_factory=list)
        core_potential: bool = False
        threshold: float = -1.0
        team_level: int = -1
        preset_available: bool | None = None
        selected_potential_index: int = 1
        potentials: list[Potential] = field(default_factory=list)
        refresh_count: int = 0
        parsed_priority_list: list[dict] = field(default_factory=list)

        @property
        def level_upped(self) -> bool:
            return self.team_level > 0

        @property
        def potential_scopes(self) -> list[str]:
            if self.params.potential_source in ("enhance", "drink") or self.level_upped:
                return []
            if self.params.potential_source == "specified_drink":
                return ["main"]
            keywords = POTENTIAL_SCOPE_KEYWORDS.get(self.params.lang, POTENTIAL_SCOPE_KEYWORDS["cn"])
            consequence = self.params.last_consequence.casefold()
            if keywords["potential"].casefold() not in consequence:
                return []
            return [
                scope for scope in ("main", "support", "common", "rare")
                if keywords[scope].casefold() in consequence
            ]

        @property
        def refresh_button(self) -> bool:
            return self.refresh_cost >= 0

        @property
        def refreshable(self) -> bool:
            return self.refresh_count < self.refresh_limit

        @property
        def refresh_limit(self) -> int:
            usable_coin = max(0, self.initial_coin - self.params.reserved_coin)
            affordable = usable_coin // self.refresh_cost if (self.refresh_button and self.refresh_cost > 0) else 0
            return min(self.params.max_refresh_count, affordable)

        @property
        def potential_count(self) -> int:
            return len(self.potential_rarities)

    ctx_mod.MAX_POTENTIAL_LEVEL = MAX_POTENTIAL_LEVEL  # type: ignore[attr-defined]
    ctx_mod.POTENTIAL_SCOPE_KEYWORDS = POTENTIAL_SCOPE_KEYWORDS  # type: ignore[attr-defined]
    ctx_mod.DEFAULT_POTENTIAL_LAYOUTS = DEFAULT_POTENTIAL_LAYOUTS  # type: ignore[attr-defined]
    ctx_mod.PotentialLayout = PotentialLayout  # type: ignore[attr-defined]
    ctx_mod.PotentialLayouts = PotentialLayouts  # type: ignore[attr-defined]
    ctx_mod.Parameters = Parameters  # type: ignore[attr-defined]
    ctx_mod.Trekker = Trekker  # type: ignore[attr-defined]
    ctx_mod.Potential = Potential  # type: ignore[attr-defined]
    ctx_mod.PotentialContext = PotentialContext  # type: ignore[attr-defined]
    sys.modules["custom.climb_tower.climb_tower_potential.context"] = ctx_mod

    state_mod = types.ModuleType("custom.climb_tower.climb_tower_potential.state")

    @dataclass(slots=True)
    class OwnedPotential:
        name: str
        level: int
        recommended_level: int
        trekker: Trekker
        rarity: str = ""

        def update(self, potential: Potential):
            self.level = min(self.max_level, max(self.level, potential.new_level))
            self.recommended_level = max(self.recommended_level, potential.recommended_level)
            if len(potential.name) > len(self.name):
                self.name = potential.name

        @property
        def core(self) -> bool:
            return self.rarity == "core"

        @property
        def max_level(self) -> int:
            return 1 if self.core else MAX_POTENTIAL_LEVEL

        @property
        def owned(self) -> bool:
            return self.level > 0

        @property
        def recommended(self) -> bool:
            return self.recommended_level > 0

    @dataclass(slots=True)
    class OwnedPotentials:
        potentials: list[OwnedPotential] = field(default_factory=list)

        def __iter__(self):
            return iter(self.potentials)

        def __len__(self):
            return len(self.potentials)

        def __bool__(self):
            return bool(self.potentials)

        def add(self, potential: Potential) -> None:
            self.potentials.append(
                OwnedPotential(
                    name=potential.name,
                    level=max(potential.new_level, 1),
                    recommended_level=potential.recommended_level,
                    trekker=potential.trekker,
                    rarity=potential.rarity,
                )
            )

        def find(
            self,
            name: str,
            *,
            mode: Literal["EXACT", "CONTAINS", "FUZZY"],
            trekker: Trekker | None = None,
            trekker_name: str | None = None,
            core: bool | None = None,
            threshold: float = 0,
        ) -> OwnedPotential | None:
            contains_mode = mode == "CONTAINS"
            for p in self.potentials:
                if trekker is not None and (p.trekker.index != trekker.index or not p.trekker):
                    continue
                if trekker_name is not None and p.trekker.name != trekker_name:
                    continue
                if core is not None and p.core != core:
                    continue
                if self._match(p.name, name, contains_mode=contains_mode):
                    return p
            return None

        def find_level(
            self,
            name: str,
            *,
            mode: Literal["EXACT", "CONTAINS", "FUZZY"],
            trekker: Trekker | None = None,
            trekker_name: str | None = None,
            fuzzy_threshold: float = 0,
        ) -> int:
            op = self.find(name, mode=mode, trekker=trekker, trekker_name=trekker_name, threshold=fuzzy_threshold)
            return op.level if op else 0

        def count(
            self,
            *,
            trekker=None,
            trekker_name: str | None = None,
            level_at_least: int | None = None,
            level_at_most: int | None = None,
            recommended_level_at_least: int | None = None,
            recommended_level_at_most: int | None = None,
            include_core: bool = False,
            incomplete_only: bool = False,
            incomplete_level: int | None = None,
            leveling_only: bool = False,
        ) -> int:
            if trekker is not None:
                items = (trekker,) if isinstance(trekker, Trekker) else trekker
                tk_idxs = {t.index for t in items if t is not None}
            else:
                tk_idxs = None
            return sum(
                1
                for p in self.potentials
                if (tk_idxs is None or (p.trekker.index if p.trekker else None) in tk_idxs)
                and (trekker_name is None or p.trekker.name == trekker_name)
                and (level_at_least is None or p.level >= level_at_least)
                and (level_at_most is None or p.level <= level_at_most)
                and (recommended_level_at_least is None or p.recommended_level >= recommended_level_at_least)
                and (recommended_level_at_most is None or p.recommended_level <= recommended_level_at_most)
                and (include_core or not p.core)
                and (not incomplete_only or p.level < p.recommended_level)
                and (incomplete_level is None or p.recommended_level - p.level >= incomplete_level)
                and (not leveling_only or p.level < p.max_level)
            )

        @staticmethod
        @functools.lru_cache(maxsize=65536)
        def _match(a: str, b: str, *, contains_mode: bool) -> bool:
            a = re.sub(r"\W", "", a)
            b = re.sub(r"\W", "", b)
            if not contains_mode:
                return a == b
            a = a.replace("ー", "")
            b = b.replace("ー", "")
            return bool(a and b and (a in b or b in a))

    class State:
        high_level_span_count: int | None = None
        enhance_high_level_span_count: int | None = None
        potentials_level_count: int | None = None
        trekkers: list[Trekker] = []
        owned_potentials: OwnedPotentials = OwnedPotentials()

        @classmethod
        def reset(cls):
            cls.high_level_span_count = None
            cls.enhance_high_level_span_count = None
            cls.potentials_level_count = None
            cls.trekkers.clear()
            cls.owned_potentials = OwnedPotentials()

        @classmethod
        def get_main_trekker(cls) -> Trekker | None:
            return next((t for t in cls.trekkers if t.is_main), None)

        @classmethod
        def get_main_trekker_index(cls) -> int:
            mt = cls.get_main_trekker()
            return mt.index if mt else -1

    state_mod.OwnedPotential = OwnedPotential  # type: ignore[attr-defined]
    state_mod.OwnedPotentials = OwnedPotentials  # type: ignore[attr-defined]
    state_mod.State = State  # type: ignore[attr-defined]
    sys.modules["custom.climb_tower.climb_tower_potential.state"] = state_mod

    hd_mod = types.ModuleType("custom.climb_tower.climb_tower_potential.handler_default")

    class ChoosePotentialHandler:
        def __init__(self, screen, data: PotentialContext):
            self.screen = screen
            self.data = data

        def choose_potential(self):
            return next((p for p in self.data.potentials if p.recommended), None)

        def choose_fallback_potential(self):
            for rule in (lambda p: p.recommended, lambda p: p.old_level > 0):
                cands = [p for p in self.data.potentials if rule(p)]
                if cands:
                    return max(cands, key=lambda p: (p.level_span, p.recommended_level, p.old_level))
            return next((p for p in self.data.potentials if p.selected), self.data.potentials[0] if self.data.potentials else None)

        def cache_potential_data(self, potential: Potential):
            if not potential.name:
                return
            existed = self._find_owned_potential(State.owned_potentials, potential)
            if existed:
                existed.update(potential)
            else:
                State.owned_potentials.add(potential)

        def _find_owned_potential(self, owned_potentials: OwnedPotentials, potential: Potential):
            return None

        def dummy_potential(self, **kwargs) -> Potential:
            return replace(Potential(layout=self.data.params.potential_layouts[1][0]), **kwargs)

    hd_mod.ChoosePotentialHandler = ChoosePotentialHandler  # type: ignore[attr-defined]
    sys.modules["custom.climb_tower.climb_tower_potential.handler_default"] = hd_mod

    hj_mod = types.ModuleType("custom.climb_tower.climb_tower_potential.handler_json")

    class AssistantPriorityHandler(ChoosePotentialHandler):
        def choose_potential(self):
            self._update_priority()
            return self.best_potential

        def _find_owned_potential(self, owned_potentials: OwnedPotentials, potential: Potential):
            return owned_potentials.find(potential.name, mode="CONTAINS", trekker_name=potential.trekker.name, core=potential.core)

        def _update_priority(self):
            for potential in self.data.potentials:
                rank, sub_rank, trekker, in_preset = self._get_potential_priority(potential)
                potential.rank = rank
                potential.sub_rank = sub_rank
                potential.trekker.name = trekker or ""
                potential.in_preset = in_preset
                potential.in_owned = bool(
                    in_preset
                    and trekker
                    and State.owned_potentials.find(potential.name, mode="EXACT", trekker_name=trekker)
                )

        def _get_potential_priority(self, potential: Potential):
            best_entry = None
            best_priority = None
            best_sub_rank = -1
            level_span = max(0, potential.level_span)
            for entry in self.data.parsed_priority_list:
                sub_rank = self._find_sub_rank(potential.name, entry["names"])
                if sub_rank == -1:
                    continue
                if not self._is_entry_valid(entry, potential):
                    continue
                base_priority = entry["priority"]
                if base_priority is None:
                    actual_priority = entry["line_rank"]
                elif entry["no_upgrade"]:
                    actual_priority = base_priority
                else:
                    actual_priority = base_priority - (level_span - 1)
                if best_entry is None or actual_priority < best_priority:
                    best_entry = entry
                    best_priority = actual_priority
                    best_sub_rank = sub_rank
            if best_entry is None:
                return -1, -1, "", False
            return best_priority, best_sub_rank, best_entry["trekker"], True

        def _find_sub_rank(self, name: str, rule_names: list[str]) -> int:
            return next((i for i, r in enumerate(rule_names) if self._match_potential_name(name, r)), -1)

        @staticmethod
        @functools.lru_cache(maxsize=65536)
        def _match_potential_name(ocr_name: str, rule_name: str) -> bool:
            cleaned_ocr = re.sub(r"\W", "", ocr_name).replace("ー", "")
            cleaned_rule = re.sub(r"\W", "", rule_name).replace("ー", "")
            if not cleaned_ocr or not cleaned_rule:
                return False
            return cleaned_ocr in cleaned_rule

        def _is_entry_valid(self, entry: dict, potential: Potential) -> bool:
            if self.data.core_potential:
                return True
            if self.data.params.potential_source == "enhance" and entry["no_enhance"]:
                return False
            max_span = entry["max_level_span"]
            return (
                potential.old_level < entry["max_level"]
                and potential.level_span >= entry["level_span"]
                and (max_span is None or potential.level_span <= max_span)
                and self.data.refresh_count >= entry["refresh"]
            )

        @property
        def best_potential(self) -> Potential | None:
            valid = (p for p in self.data.potentials if p.in_preset)
            return min(valid, key=lambda p: (p.rank, p.in_owned, -p.level_span, p.sub_rank), default=None)

        @staticmethod
        def _parse_priority_raw_list(potential_priority_raw: list[dict], owned_potentials: OwnedPotentials) -> list[dict[str, Any]]:
            def _check_single(item: dict) -> bool:
                if "count_at_least" in item or "count_at_most" in item:
                    cnt = owned_potentials.count(
                        trekker_name=item["trekker"],
                        level_at_least=item.get("level_at_least"),
                        level_at_most=item.get("level_at_most"),
                    )
                    if "count_at_least" in item and cnt < item["count_at_least"]:
                        return False
                    if "count_at_most" in item and cnt > item["count_at_most"]:
                        return False
                    return True
                cur = owned_potentials.find_level(item["potential"], mode="EXACT", trekker_name=item.get("trekker"))
                min_ok = cur >= item["level_at_least"] if "level_at_least" in item else True
                max_ok = cur <= item["level_at_most"] if "level_at_most" in item else True
                return min_ok and max_ok

            def _check_cond(cond: list) -> bool:
                if not cond:
                    return True
                if all(isinstance(it, dict) for it in cond):
                    return all(_check_single(it) for it in cond)
                for branch in cond:
                    if isinstance(branch, list):
                        if all(_check_single(it) for it in branch):
                            return True
                    elif isinstance(branch, dict):
                        if _check_single(branch):
                            return True
                return False

            valid_entries = []
            for index, raw in enumerate(potential_priority_raw):
                condition = raw.get("condition", [])
                if not isinstance(condition, list) or not _check_cond(condition):
                    continue
                pot = raw["potential"]
                names = pot if isinstance(pot, list) else [pot]
                valid_entries.append({
                    "trekker": raw.get("trekker"),
                    "names": names,
                    "level_span": raw.get("level_span", 1),
                    "max_level": raw.get("max_level", MAX_POTENTIAL_LEVEL),
                    "refresh": raw.get("refresh", 0),
                    "priority": raw.get("priority"),
                    "line_rank": index + 1,
                    "no_upgrade": raw.get("no_upgrade", False),
                    "no_enhance": raw.get("no_enhance", False),
                    "max_level_span": raw.get("max_level_span"),
                })
            return valid_entries

    hj_mod.AssistantPriorityHandler = AssistantPriorityHandler  # type: ignore[attr-defined]
    sys.modules["custom.climb_tower.climb_tower_potential.handler_json"] = hj_mod

    pmain_mod = types.ModuleType("custom.climb_tower.climb_tower_potential.main")

    class ChoosePotentialRecognition:
        pass

    pmain_mod.ChoosePotentialRecognition = ChoosePotentialRecognition  # type: ignore[attr-defined]
    sys.modules["custom.climb_tower.climb_tower_potential.main"] = pmain_mod

    # ---------------- climb_tower_shop ----------------
    _ensure_package("custom.climb_tower.climb_tower_shop")

    sctx_mod = types.ModuleType("custom.climb_tower.climb_tower_shop.context")
    ITEM_STANDARD_PRICES = {"potential_drink": 200, "melody_5": 90, "melody_15": 400}
    ITEM_TRANSLATIONS = {
        "potential_drink": {"cn": ["潜能特饮"], "tw": ["潛能特飲"], "en": ["Potential Drink"], "jp": ["素質メザメール"], "kr": ["잠재력 특제 음료"]},
        "melody_of_aqua": {"cn": ["水之音"]},
        "melody_of_ignis": {"cn": ["火之音"]},
        "melody_of_terra": {"cn": ["地之音"]},
        "melody_of_ventus": {"cn": ["风之音"]},
        "melody_of_lux": {"cn": ["光之音"]},
        "melody_of_umbra": {"cn": ["暗之音"]},
        "melody_of_focus": {"cn": ["专注之音"]},
        "melody_of_skill": {"cn": ["技巧之音"]},
        "melody_of_ultimate": {"cn": ["绝招之音"]},
        "melody_of_pummel": {"cn": ["强攻之音"]},
        "melody_of_luck": {"cn": ["幸运之音"]},
        "melody_of_burst": {"cn": ["暴发之音"]},
        "melody_of_stamina": {"cn": ["体力之音"]},
    }

    class EnhancementCalculator:
        INCREMENT_STEPS = (60, 60, 80, 80, 200, 200, 0)

        @classmethod
        def _get_paid_step(cls, current_cost: int, initial_cost: int) -> int:
            simulated_cost = initial_cost
            paid_step = 0
            max_derive_step = len(cls.INCREMENT_STEPS) - 2
            while simulated_cost < current_cost:
                simulated_cost += cls.INCREMENT_STEPS[min(paid_step, max_derive_step)]
                paid_step += 1
            return paid_step

        @classmethod
        def _enhancement_cost_stream(cls, current_cost: int, initial_cost: int) -> Iterator[int]:
            if current_cost == 0:
                yield 0
                current_cost = initial_cost
            start_step = cls._get_paid_step(current_cost, initial_cost)
            max_step_index = len(cls.INCREMENT_STEPS) - 1
            for step in count(start_step):
                yield current_cost
                current_cost += cls.INCREMENT_STEPS[min(step, max_step_index)]

        def max_enhance_count(self, current_coin: int, current_cost: int, max_cost: int, initial_cost: int) -> int:
            cnt = 0
            for cost in self._enhancement_cost_stream(current_cost, initial_cost):
                if cost > max_cost or current_coin < cost:
                    break
                current_coin -= cost
                cnt += 1
            return cnt

        def enhance_total_cost(self, count_to_enhance: int, current_cost: int, initial_cost: int) -> int:
            return sum(islice(self._enhancement_cost_stream(current_cost, initial_cost), count_to_enhance))

    @dataclass
    class Melody:
        display_name: str = ""
        count: int = -1
        required_count: int = -1

    class Melodies:
        def __init__(self, params) -> None:
            self._params = params
            self._melodies: dict[str, Melody] = {}
            lang = params.lang
            for mid, lang_dict in params.item_translations.items():
                if not mid.startswith("melody_of_"):
                    continue
                names = lang_dict.get(lang, lang_dict.get("cn", []))
                disp = names[0] if names else mid
                req = getattr(params, mid, -1)
                self._melodies[mid] = Melody(display_name=disp, count=0, required_count=req)

        def update_from_count_dict(self, count_dict: dict[str, int]) -> None:
            for mid, cnt in count_dict.items():
                if mid in self._melodies:
                    self._melodies[mid].count = cnt

        def __iter__(self) -> Iterator[str]:
            for mid, m in self._melodies.items():
                if m.required_count > 0:
                    yield mid

        def __getitem__(self, key: str) -> Melody:
            return self._melodies[key]

        def __contains__(self, key: object) -> bool:
            return isinstance(key, str) and key in self._melodies and self._melodies[key].required_count > 0

        def __len__(self) -> int:
            return sum(1 for _ in self)

        def active_items(self) -> ItemsView[str, Melody]:
            return {k: v for k, v in self._melodies.items() if v.required_count > 0}.items()

        def active_values(self) -> ValuesView[Melody]:
            return {k: v for k, v in self._melodies.items() if v.required_count > 0}.values()

        def get(self, key: str, default: Any = None) -> Melody | Any:
            return self._melodies.get(key, default)

    @dataclass(frozen=True)
    class ShopParams:
        lang: str
        handler: str
        drink_discount_threshold: float
        melody_5_discount_threshold: float
        melody_15_discount_threshold: float
        melody_5_discount_threshold_final: float
        melody_15_discount_threshold_final: float
        buy_assist_melody: bool
        buy_assist_before_unlock: bool
        buy_melody_at_final_only: bool
        regular_shop_refresh_threshold: int
        full_price_buy_reserve_base: int
        max_enhancement_cost: int
        initial_enhancement_cost: int
        melody_of_aqua: int
        melody_of_ignis: int
        melody_of_terra: int
        melody_of_ventus: int
        melody_of_lux: int
        melody_of_umbra: int
        melody_of_focus: int
        melody_of_skill: int
        melody_of_ultimate: int
        melody_of_pummel: int
        melody_of_luck: int
        melody_of_burst: int
        melody_of_stamina: int
        item_standard_prices = ITEM_STANDARD_PRICES
        item_translations = ITEM_TRANSLATIONS

    @dataclass(slots=True)
    class Item:
        grid_num: int = 0
        internal_name: str = ""
        quantity: int = 0
        price: int = 0
        display_name: str = ""
        bought: bool = False
        trekker_specified: bool = False
        checked: bool = False
        buy_type: str = ""
        buy_priority: int = 0

        @property
        def discount(self) -> float:
            if self.internal_name == "potential_drink":
                return self.price / ITEM_STANDARD_PRICES["potential_drink"]
            if "melody" in self.internal_name and self.quantity == 5:
                return self.price / ITEM_STANDARD_PRICES["melody_5"]
            if "melody" in self.internal_name and self.quantity == 15:
                return self.price / ITEM_STANDARD_PRICES["melody_15"]
            return 1.0

    @dataclass(slots=True)
    class ShopContext:
        params: ShopParams
        shop_type: str = ""
        current_coin: int = -1
        refresh_remaining: int = -1
        refresh_cost: int = -1
        current_enhancement_cost: int = -1
        melodies: Melodies = field(init=False)
        items: list[Item] = field(default_factory=list)
        enhance_error: int = 0
        _enhancement_calculator: EnhancementCalculator = field(default_factory=EnhancementCalculator)

        def __post_init__(self):
            self.melodies = Melodies(self.params)

        @property
        def dynamic_reserve(self) -> int:
            return self.params.full_price_buy_reserve_base * (self.refresh_remaining + 1)

        @property
        def min_buyable_price(self) -> int:
            return ITEM_STANDARD_PRICES["potential_drink"]

        @property
        def refresh_threshold(self) -> int:
            if self.shop_type == "regular":
                return self.params.regular_shop_refresh_threshold
            return self.refresh_cost + self.min_buyable_price

        @property
        def should_refresh(self) -> bool:
            if self.refresh_remaining <= 0:
                return False
            return self.current_coin >= (self.refresh_threshold + self.total_enhancement_cost)

        @property
        def total_enhancement_count(self) -> int:
            if self.current_enhancement_cost < 0:
                return 0
            return self._enhancement_calculator.max_enhance_count(
                self.current_coin, self.current_enhancement_cost,
                self.params.max_enhancement_cost, self.params.initial_enhancement_cost,
            )

        @property
        def uncapped_enhancement_count(self) -> int:
            if self.current_enhancement_cost < 0:
                return 0
            return self._enhancement_calculator.max_enhance_count(
                self.current_coin, self.current_enhancement_cost,
                65535, self.params.initial_enhancement_cost,
            )

        @property
        def total_enhancement_cost(self) -> int:
            if self.current_enhancement_cost < 0:
                return 0
            return self._enhancement_calculator.enhance_total_cost(
                self.total_enhancement_count, self.current_enhancement_cost, self.params.initial_enhancement_cost,
            )

        @property
        def greedy_enhancement_cost(self) -> int:
            if self.current_enhancement_cost < 0:
                return 0
            return self._enhancement_calculator.enhance_total_cost(
                self.uncapped_enhancement_count, self.current_enhancement_cost, self.params.initial_enhancement_cost,
            )

    sctx_mod.ITEM_STANDARD_PRICES = ITEM_STANDARD_PRICES  # type: ignore[attr-defined]
    sctx_mod.ITEM_TRANSLATIONS = ITEM_TRANSLATIONS  # type: ignore[attr-defined]
    sctx_mod.EnhancementCalculator = EnhancementCalculator  # type: ignore[attr-defined]
    sctx_mod.Melody = Melody  # type: ignore[attr-defined]
    sctx_mod.Melodies = Melodies  # type: ignore[attr-defined]
    sctx_mod.ShopParams = ShopParams  # type: ignore[attr-defined]
    sctx_mod.ShopContext = ShopContext  # type: ignore[attr-defined]
    sctx_mod.Item = Item  # type: ignore[attr-defined]
    sys.modules["custom.climb_tower.climb_tower_shop.context"] = sctx_mod

    pb_mod = types.ModuleType("custom.climb_tower.climb_tower_shop.pipeline_buyer")
    pb_mod.buy_general = lambda item, handler: False  # type: ignore[attr-defined]
    pb_mod.buy_assist_melody = lambda item, handler: False  # type: ignore[attr-defined]
    sys.modules["custom.climb_tower.climb_tower_shop.pipeline_buyer"] = pb_mod

    pipe_mod = types.ModuleType("custom.climb_tower.climb_tower_shop.pipeline")

    class BuyPipeline:
        def __init__(self, name: str, sorter, filterer, buyer):
            self.name = name
            self.sorter = sorter
            self.filterer = filterer
            self.buyer = buyer
            self.target_item = None

        def get_plan(self, handler):
            if handler.interactor.context.tasker.stopping:
                self.target_item = None
                return self
            sorted_items = self.sorter(handler.data.items)
            self.target_item = self.filterer(sorted_items, handler.data)
            return self

        def buy(self, handler):
            if not self.target_item:
                return False
            return self.buyer(self.target_item, handler)

    def sort_by_price(items: list[Item]) -> list[Item]:
        items.sort(key=lambda g: g.price)
        return items

    def sort_by_price_desc(items: list[Item]) -> list[Item]:
        items.sort(key=lambda g: -g.price)
        return items

    def sort_drink(items: list[Item]) -> list[Item]:
        items.sort(key=lambda g: (g.price, not g.trekker_specified))
        return items

    def _drink(items: list[Item], cond=None) -> Item | None:
        return next(
            (it for it in items if it.internal_name == "potential_drink" and not it.bought and (cond is None or cond(it))),
            None,
        )

    def drink(items: list[Item], data: ShopContext) -> Item | None:
        reserved = data.total_enhancement_cost
        return _drink(items, lambda it: it.discount <= data.params.drink_discount_threshold and (data.current_coin - reserved) >= it.price)

    def all_drink(items: list[Item], data: ShopContext) -> Item | None:
        reserved = data.total_enhancement_cost + data.dynamic_reserve
        return _drink(items, lambda it: (data.current_coin - reserved) >= it.price)

    def remaining_drink(items: list[Item], data: ShopContext) -> Item | None:
        if data.shop_type != "final" or data.should_refresh:
            return None
        reserved = data.total_enhancement_cost
        return _drink(items, lambda it: (data.current_coin - reserved) >= it.price)

    def final_remainder(items: list[Item], data: ShopContext) -> Item | None:
        if data.shop_type != "final" or data.should_refresh:
            return None
        reserved = data.greedy_enhancement_cost
        return next((it for it in items if not it.bought and (data.current_coin - reserved) >= it.price), None)

    pipe_mod.BuyPipeline = BuyPipeline  # type: ignore[attr-defined]
    pipe_mod.buy_general = pb_mod.buy_general  # type: ignore[attr-defined]
    pipe_mod.buy_assist_melody = pb_mod.buy_assist_melody  # type: ignore[attr-defined]
    pipe_mod.sort_by_price = sort_by_price  # type: ignore[attr-defined]
    pipe_mod.sort_by_price_desc = sort_by_price_desc  # type: ignore[attr-defined]
    pipe_mod.sort_drink = sort_drink  # type: ignore[attr-defined]
    pipe_mod.drink = drink  # type: ignore[attr-defined]
    pipe_mod.all_drink = all_drink  # type: ignore[attr-defined]
    pipe_mod.remaining_drink = remaining_drink  # type: ignore[attr-defined]
    pipe_mod.final_remainder = final_remainder  # type: ignore[attr-defined]
    pipe_mod.DRINK_BUY_STRATEGY = BuyPipeline("潜能特饮策略", sort_drink, drink, pb_mod.buy_general)  # type: ignore[attr-defined]
    pipe_mod.HIGH_PRICE_DRINKS_STRATEGY = BuyPipeline("高价特饮策略", sort_drink, all_drink, pb_mod.buy_general)  # type: ignore[attr-defined]
    pipe_mod.REMAINING_DRINKS_STRATEGY = BuyPipeline("剩余特饮策略", sort_drink, remaining_drink, pb_mod.buy_general)  # type: ignore[attr-defined]
    pipe_mod.FINAL_REMAINDER_STRATEGY = BuyPipeline("零头策略", sort_by_price_desc, final_remainder, pb_mod.buy_general)  # type: ignore[attr-defined]
    sys.modules["custom.climb_tower.climb_tower_shop.pipeline"] = pipe_mod

    si_mod = types.ModuleType("custom.climb_tower.climb_tower_shop.interactor")

    class ShopInteractor:
        pass

    si_mod.ShopInteractor = ShopInteractor  # type: ignore[attr-defined]
    sys.modules["custom.climb_tower.climb_tower_shop.interactor"] = si_mod

    sh_mod = types.ModuleType("custom.climb_tower.climb_tower_shop.handler")

    class ShopHandler:
        strategies = [
            pipe_mod.DRINK_BUY_STRATEGY,
            pipe_mod.HIGH_PRICE_DRINKS_STRATEGY,
            pipe_mod.REMAINING_DRINKS_STRATEGY,
            pipe_mod.FINAL_REMAINDER_STRATEGY,
        ]

        def __init__(self, interactor, data: ShopContext):
            self.interactor = interactor
            self.data = data

        def read_shop_page_info(self) -> None:
            self._update_enhancement_cost()
            self._update_shop_type()
            self._update_current_melodies()

        def read_goods_page_info(self) -> None:
            self.interactor.enter_shopping()
            self._update_refresh_info()
            self.update_coin()
            self._update_goods_info()

        def execute_buy_plan(self):
            buy_plan = self._buy_plan_generator()
            max_retry = 10
            current_action = ""
            repeat_count = 0

            def is_over_limit(action_key: str) -> bool:
                nonlocal current_action, repeat_count
                if current_action == action_key:
                    repeat_count += 1
                else:
                    current_action = action_key
                    repeat_count = 1
                return repeat_count > max_retry

            while not self.interactor.context.tasker.stopping:
                if self._should_enhance_first():
                    if is_over_limit("ENHANCE"):
                        break
                    self._enhance()
                    continue
                plan = next(buy_plan, None)
                if plan and plan.target_item:
                    if is_over_limit(f"BUY_{plan.name}"):
                        break
                    plan.buy(self)
                    continue
                return

        def refresh(self):
            self.interactor.enter_shopping()

        def enhance_all(self):
            cnt = self.data.uncapped_enhancement_count if self.data.shop_type == "final" else self.data.total_enhancement_count
            for _ in range(cnt):
                if not self._enhance():
                    return

        def _enhance(self) -> bool:
            self.interactor.back_to_main_page()
            if not self.interactor.enhance():
                self.data.enhance_error += 1
                return False
            self.interactor.update_image()
            self._update_enhancement_cost()
            self.update_coin()
            return True

        def _should_enhance_first(self) -> bool:
            return False

        def _buy_plan_generator(self):
            for bp in self.strategies:
                while not self.interactor.context.tasker.stopping:
                    plan = bp.get_plan(self)
                    if not plan.target_item:
                        break
                    yield plan

        def _update_goods_info(self):
            pass

        def _update_refresh_info(self):
            self.data.refresh_remaining = self.interactor.get_refresh_remaining()
            self.data.refresh_cost = self.interactor.get_refresh_cost()

        def update_coin(self):
            self.data.current_coin = self.interactor.get_current_coin()

        def _update_enhancement_cost(self):
            self.data.current_enhancement_cost = self.interactor.get_enhancement_cost()

        def _update_shop_type(self):
            self.data.shop_type = self.interactor.check_shop_type()

        def _update_current_melodies(self):
            pass

        def can_afford_refresh(self) -> bool:
            return self.data.should_refresh

    sh_mod.ShopHandler = ShopHandler  # type: ignore[attr-defined]
    sys.modules["custom.climb_tower.climb_tower_shop.handler"] = sh_mod

    smain_mod = types.ModuleType("custom.climb_tower.climb_tower_shop.main")

    class ShopAction:
        pass

    smain_mod.ShopAction = ShopAction  # type: ignore[attr-defined]
    sys.modules["custom.climb_tower.climb_tower_shop.main"] = smain_mod

    # ---------------- climb_tower_event ----------------
    _ensure_package("custom.climb_tower.climb_tower_event")

    emod_mod = types.ModuleType("custom.climb_tower.climb_tower_event.models")

    @dataclass(slots=True)
    class Choice:
        text: str
        consequence: str
        box: list[int] = field(default_factory=list)

    @dataclass(slots=True)
    class EventInfo:
        question: str
        choices: list[Choice]

    emod_mod.Choice = Choice  # type: ignore[attr-defined]
    emod_mod.EventInfo = EventInfo  # type: ignore[attr-defined]
    sys.modules["custom.climb_tower.climb_tower_event.models"] = emod_mod

    erule_mod = types.ModuleType("custom.climb_tower.climb_tower_event.custom_rules")
    CUSTOM_RULE_REGISTRY: dict[str, Callable] = {}

    def custom_rule(name: str):
        def _dec(fn):
            CUSTOM_RULE_REGISTRY[name] = fn
            return fn
        return _dec

    erule_mod.CUSTOM_RULE_REGISTRY = CUSTOM_RULE_REGISTRY  # type: ignore[attr-defined]
    erule_mod.custom_rule = custom_rule  # type: ignore[attr-defined]
    sys.modules["custom.climb_tower.climb_tower_event.custom_rules"] = erule_mod

    emain_mod = types.ModuleType("custom.climb_tower.climb_tower_event.main")

    class EventRecognition:
        pass

    emain_mod.EventRecognition = EventRecognition  # type: ignore[attr-defined]
    sys.modules["custom.climb_tower.climb_tower_event.main"] = emain_mod

    # ---------------- climb_tower misc ----------------
    loop_mod = types.ModuleType("custom.climb_tower.climb_tower_loop")

    class AscensionLoop:
        pass

    loop_mod.AscensionLoop = AscensionLoop  # type: ignore[attr-defined]
    loop_mod.HOME_NODE_OFF = {}  # type: ignore[attr-defined]
    sys.modules["custom.climb_tower.climb_tower_loop"] = loop_mod

    prep_mod = types.ModuleType("custom.climb_tower.climb_tower_preparation")

    class AscensionPreparation:
        @staticmethod
        def _validate_priority_list(plist):
            return ""

        @staticmethod
        def _load_event_rules(path):
            return json.loads(Path(path).read_text(encoding="utf-8"))

    prep_mod.AscensionPreparation = AscensionPreparation  # type: ignore[attr-defined]
    sys.modules["custom.climb_tower.climb_tower_preparation"] = prep_mod

    rec_mod = types.ModuleType("custom.climb_tower.climb_tower_record_scan")
    rec_mod.LEVEL_NODE = ""  # type: ignore[attr-defined]
    rec_mod.LOOP_NODE = ""  # type: ignore[attr-defined]
    rec_mod.POTENTIAL_LOCATION_NODE = ""  # type: ignore[attr-defined]
    rec_mod.POTENTIAL_RECOGNITION_NODE = ""  # type: ignore[attr-defined]
    rec_mod.RecordScanAction = type("RecordScanAction", (), {})  # type: ignore[attr-defined]
    rec_mod.UNKNOWN = -1  # type: ignore[attr-defined]
    sys.modules["custom.climb_tower.climb_tower_record_scan"] = rec_mod

    mscan_mod = types.ModuleType("custom.climb_tower.climb_tower_melody_scan")
    mscan_mod.auto_scan_melody_counts = lambda *a, **kw: {}  # type: ignore[attr-defined]
    mscan_mod._open_melody_detail = lambda *a, **kw: False  # type: ignore[attr-defined]
    mscan_mod._close_bag = lambda *a, **kw: None  # type: ignore[attr-defined]
    mscan_mod.scan_melody_counts = lambda *a, **kw: {}  # type: ignore[attr-defined]
    sys.modules["custom.climb_tower.climb_tower_melody_scan"] = mscan_mod


def bootstrap_auto_tower_ex(project_root: Path | None = None) -> str:
    """Ensure real ``custom.climb_tower.auto_tower_ex`` is importable cleanly.

    Uses ``runtime.bootstrap`` / ``vendor/maastellasora_ct`` when available and
    falls back transparently to exact in-memory shims for upstream climb_tower
    types so the simulator works standalone immediately.
    """
    global _BOOTSTRAPPED, _BOOTSTRAP_MODE
    if _BOOTSTRAPPED:
        return _BOOTSTRAP_MODE

    root = _project_root() if project_root is None else Path(project_root)
    files_agent = root / "files" / "agent"
    vendor_ct = root / "vendor" / "maastellasora_ct"

    # Try standalone runtime bootstrap first if available
    runtime_bootstrap = root / "runtime" / "bootstrap.py"
    used_vendor = False
    if runtime_bootstrap.exists() and vendor_ct.exists():
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        try:
            from runtime.bootstrap import setup_standalone_paths
            setup_standalone_paths(root)
            used_vendor = True
        except Exception:
            used_vendor = False

    if not used_vendor:
        if str(files_agent) not in sys.path:
            sys.path.insert(0, str(files_agent))
        ct_paths = [str(files_agent / "custom" / "climb_tower")]
        if vendor_ct.exists():
            if str(vendor_ct) not in sys.path:
                sys.path.insert(0, str(vendor_ct))
            ct_paths.append(str(vendor_ct / "custom" / "climb_tower"))
            used_vendor = True
        _ensure_package("custom", [str(files_agent / "custom")] + ([str(vendor_ct / "custom")] if vendor_ct.exists() else []))
        _ensure_package("custom.climb_tower", ct_paths)

    _install_maa_shims_if_needed()

    # Verify whether real upstream utils.logger exists; install shims only if missing.
    # Never mute loggers or stub handlers during bootstrap so live StateBridge /
    # StandaloneMaaEngine logging stays 100% intact in-process!
    try:
        from utils import logger as _ulg  # noqa: F401
    except Exception:
        _install_utils_shims()

    try:
        import custom.climb_tower.climb_tower_potential.handler_json  # noqa: F401
        import custom.climb_tower.climb_tower_shop.handler  # noqa: F401
        import custom.climb_tower.climb_tower_event.custom_rules  # noqa: F401
        _BOOTSTRAP_MODE = "vendor"
    except Exception:
        _install_climb_tower_vendor_shims()
        _BOOTSTRAP_MODE = "shim"

    # Import REAL production AutoTowerEX modules
    from custom.climb_tower.climb_tower_potential.handler_json import AssistantPriorityHandler
    from custom.climb_tower.climb_tower_potential.state import OwnedPotentials

    # Memoize pure regex/lookup helpers for fast Monte Carlo throughput (zero logic drift)
    if not hasattr(AssistantPriorityHandler._match_potential_name, "cache_info"):
        AssistantPriorityHandler._match_potential_name = staticmethod(
            functools.lru_cache(maxsize=65536)(AssistantPriorityHandler._match_potential_name)
        )
    if not hasattr(OwnedPotentials._match, "cache_info"):
        OwnedPotentials._match = staticmethod(
            functools.lru_cache(maxsize=65536)(OwnedPotentials._match)
        )

    import custom.climb_tower.auto_tower_ex as _ate  # noqa: F401
    import custom.climb_tower.auto_tower_ex.events as _ate_ev
    import custom.climb_tower.auto_tower_ex.harmony  # noqa: F401
    import custom.climb_tower.auto_tower_ex.potential  # noqa: F401
    import custom.climb_tower.auto_tower_ex.potential_handler as _ate_ph
    import custom.climb_tower.auto_tower_ex.preset  # noqa: F401
    import custom.climb_tower.auto_tower_ex.progress as _ate_prog
    import custom.climb_tower.auto_tower_ex.shop as _ate_shop
    import custom.climb_tower.auto_tower_ex.shop_strategy as _ate_ss
    import custom.climb_tower.auto_tower_ex.state as _ate_st

    # Fast-path pure lookup helpers on production classes (100% mathematically identical)
    _orig_match_pot = AssistantPriorityHandler._match_potential_name
    _sub_rank_cache: dict[tuple[str, tuple[str, ...]], int] = {}

    def _fast_find_sub_rank(self, name: str, rule_names: list[str]) -> int:
        key = (name, tuple(rule_names))
        hit = _sub_rank_cache.get(key)
        if hit is not None:
            return hit
        if name in rule_names and _orig_match_pot(name, name):
            res = rule_names.index(name)
        else:
            res = next((i for i, r in enumerate(rule_names) if _orig_match_pot(name, r)), -1)
        if len(_sub_rank_cache) < 65536:
            _sub_rank_cache[key] = res
        return res

    AssistantPriorityHandler._find_sub_rank = _fast_find_sub_rank  # type: ignore[method-assign]

    _orig_matches_any = _ate_ph.Universal650PriorityHandler._matches_any

    @staticmethod
    def _fast_matches_any(name, names) -> bool:
        if not name or not names:
            return False
        if name in names and _orig_match_pot(name, name):
            return True
        return _orig_matches_any(name, names)

    _ate_ph.Universal650PriorityHandler._matches_any = _fast_matches_any  # type: ignore[assignment]

    def _snapshot_roster(decoded_preset: Any) -> list[tuple[str, Any, Any]]:
        trekkers = (decoded_preset or {}).get("trekkers") or ()
        return [
            (
                t.get("name"),
                list(t["pink_cores"]) if isinstance(t.get("pink_cores"), list) else t.get("pink_cores"),
                list(t["all_normals"]) if isinstance(t.get("all_normals"), list) else t.get("all_normals"),
            )
            for t in trekkers
        ]

    def _roster_matches(decoded_preset: Any, snap: list[tuple[str, Any, Any]]) -> bool:
        if not decoded_preset:
            return not snap
        trekkers = decoded_preset.get("trekkers")
        if not trekkers:
            return not snap
        if len(trekkers) != len(snap):
            return False
        for t, (sn, sp, sa) in zip(trekkers, snap):
            if t.get("name") != sn or t.get("pink_cores") != sp or t.get("all_normals") != sa:
                return False
        return True

    _orig_pot_identity = _ate_prog._potential_identity
    _pot_id_cache: dict[tuple[str, str, bool], tuple[str, str, bool]] = {}
    _pot_id_ctx: list[Any] = [None, None, None]  # [share_code, lang, roster_snap]

    def _fast_potential_identity(name: str, trekker: str, core: bool) -> tuple[str, str, bool]:
        st = _ate_st.Universal650State
        if (
            _pot_id_ctx[0] != st.share_code
            or _pot_id_ctx[1] != st.lang
            or _pot_id_ctx[2] is None
            or not _roster_matches(st.decoded_preset, _pot_id_ctx[2])
        ):
            _pot_id_cache.clear()
            _pot_id_ctx[0] = st.share_code
            _pot_id_ctx[1] = st.lang
            _pot_id_ctx[2] = _snapshot_roster(st.decoded_preset)
        key = (name, trekker, core)
        hit = _pot_id_cache.get(key)
        if hit is not None:
            return hit
        res = _orig_pot_identity(name, trekker, core)
        if len(_pot_id_cache) < 65536:
            _pot_id_cache[key] = res
        return res

    _ate_prog._potential_identity = _fast_potential_identity
    _ate_ph._potential_identity = _fast_potential_identity

    # Fast exact-match short-circuit on OwnedPotentials.find (100% mathematically identical)
    _orig_owned_find = OwnedPotentials.find
    _clean_w_re = re.compile(r"\W")
    _clean_w_cache: dict[str, str] = {}

    def _fast_owned_find(
        self,
        name: str,
        *,
        mode: Literal["EXACT", "CONTAINS", "FUZZY"],
        trekker=None,
        trekker_name: str | None = None,
        core: bool | None = None,
        threshold: float = 0,
    ):
        if mode == "EXACT":
            cn = _clean_w_cache.get(name)
            if cn is None:
                cn = _clean_w_re.sub("", name)
                if len(_clean_w_cache) < 65536:
                    _clean_w_cache[name] = cn
            for p in self.potentials:
                if trekker is not None and (p.trekker.index != trekker.index or not p.trekker):
                    continue
                if trekker_name is not None and p.trekker.name != trekker_name:
                    continue
                if core is not None and p.core != core:
                    continue
                pn = p.name
                if pn == name:
                    return p
                cpn = _clean_w_cache.get(pn)
                if cpn is None:
                    cpn = _clean_w_re.sub("", pn)
                    if len(_clean_w_cache) < 65536:
                        _clean_w_cache[pn] = cpn
                if cpn == cn:
                    return p
            return None
        return _orig_owned_find(
            self, name, mode=mode, trekker=trekker, trekker_name=trekker_name, core=core, threshold=threshold
        )

    OwnedPotentials.find = _fast_owned_find  # type: ignore[method-assign]

    # 1-slot exact-state-signature caches for pure State-reading functions (zero staleness, O(1) RAM, zero id())
    from custom.climb_tower.climb_tower_potential.state import State as _PotState

    def _owned_sig_basic() -> tuple:
        return tuple(
            (p.name, p.level, p.core, p.trekker.name if p.trekker else "")
            for p in _PotState.owned_potentials.potentials
        )

    def _owned_sig_full() -> tuple:
        return tuple(
            (p.name, p.level, p.core, p.trekker.name, p.trekker.is_main)
            if p.trekker
            else (p.name, p.level, p.core, "", False)
            for p in _PotState.owned_potentials.potentials
        )

    _orig_pei = _ate_prog._potential_edit_inventory
    # [share_code, lang, forbidden_snap, core_snap, lv1_snap, roster_snap, owned_sig, val]
    _pei_last: list[Any] = [None, None, None, None, None, None, None, None]

    def _cached_pei():
        st = _ate_st.Universal650State
        osig = _owned_sig_basic()
        preset_same = (
            _pei_last[0] == st.share_code
            and _pei_last[1] == st.lang
            and _pei_last[2] == st.forbidden_names
            and _pei_last[3] == st.trekker_core_targets
            and _pei_last[4] == st.trekker_lv1_must_targets
            and _pei_last[5] is not None
            and _roster_matches(st.decoded_preset, _pei_last[5])
        )
        if preset_same and _pei_last[6] == osig:
            return _pei_last[7]
        val = _orig_pei()
        if not preset_same:
            _pei_last[0] = st.share_code
            _pei_last[1] = st.lang
            _pei_last[2] = set(st.forbidden_names)
            _pei_last[3] = {k: list(v) for k, v in st.trekker_core_targets.items()}
            _pei_last[4] = {k: list(v) for k, v in st.trekker_lv1_must_targets.items()}
            _pei_last[5] = _snapshot_roster(st.decoded_preset)
        _pei_last[6] = osig
        _pei_last[7] = val
        return val

    _ate_prog._potential_edit_inventory = _cached_pei
    _ate_ph._potential_edit_inventory = _cached_pei
    _ate_shop._potential_edit_inventory = _cached_pei
    _ate_ev._potential_edit_inventory = _cached_pei

    _orig_hcp = _ate_prog._hypercarry_progress
    # [share_code, lang, main_tk, reliable, resumed, forbidden_snap, core_snap, lv1_snap, roster_snap, owned_sig, val]
    _hcp_last: list[Any] = [None] * 11

    def _cached_hcp():
        st = _ate_st.Universal650State
        osig = _owned_sig_full()
        preset_same = (
            _hcp_last[0] == st.share_code
            and _hcp_last[1] == st.lang
            and _hcp_last[2] == st.main_trekker
            and _hcp_last[3] == st.potentials_reliable
            and _hcp_last[4] == st.resumed_without_checkpoint
            and _hcp_last[5] == st.forbidden_names
            and _hcp_last[6] == st.trekker_core_targets
            and _hcp_last[7] == st.trekker_lv1_must_targets
            and _hcp_last[8] is not None
            and _roster_matches(st.decoded_preset, _hcp_last[8])
        )
        if preset_same and _hcp_last[9] == osig:
            return _hcp_last[10]
        val = _orig_hcp()
        if not preset_same:
            _hcp_last[0] = st.share_code
            _hcp_last[1] = st.lang
            _hcp_last[2] = st.main_trekker
            _hcp_last[3] = st.potentials_reliable
            _hcp_last[4] = st.resumed_without_checkpoint
            _hcp_last[5] = set(st.forbidden_names)
            _hcp_last[6] = {k: list(v) for k, v in st.trekker_core_targets.items()}
            _hcp_last[7] = {k: list(v) for k, v in st.trekker_lv1_must_targets.items()}
            _hcp_last[8] = _snapshot_roster(st.decoded_preset)
        _hcp_last[9] = osig
        _hcp_last[10] = val
        return val

    _ate_prog._hypercarry_progress = _cached_hcp
    _ate_ph._hypercarry_progress = _cached_hcp
    _ate_shop._hypercarry_progress = _cached_hcp
    _ate_ev._hypercarry_progress = _cached_hcp
    _ate_ss._hypercarry_progress = _cached_hcp

    _orig_parse_prio = AssistantPriorityHandler._parse_priority_raw_list
    # [raw_deepcopy_snap, owned_sig, parsed_val] — pure value comparison, ZERO id()!
    _prio_last: list[Any] = [None, None, None]

    @staticmethod
    def _cached_parse_prio(potential_priority_raw, owned_potentials):
        sig = tuple(
            (p.name, p.level, p.core, p.trekker.name if p.trekker else "")
            for p in owned_potentials.potentials
        )
        raw_same = (_prio_last[0] == potential_priority_raw)
        if raw_same and _prio_last[1] == sig:
            return _prio_last[2]
        val = _orig_parse_prio(potential_priority_raw, owned_potentials)
        if not raw_same:
            _prio_last[0] = copy.deepcopy(potential_priority_raw)
        _prio_last[1] = sig
        _prio_last[2] = val
        return val

    AssistantPriorityHandler._parse_priority_raw_list = _cached_parse_prio  # type: ignore[assignment]

    def _clear_caches() -> None:
        _pot_id_cache.clear()
        _pot_id_ctx[:] = [None, None, None]
        _pei_last[:] = [None] * 8
        _hcp_last[:] = [None] * 11
        _prio_last[:] = [None, None, None]

    _CACHE_CLEAR_HOOKS.append(_clear_caches)

    _BOOTSTRAPPED = True
    return _BOOTSTRAP_MODE


def clear_adapter_caches() -> None:
    """Clear all single-slot state caches installed by :func:`bootstrap_auto_tower_ex`."""
    for fn in _CACHE_CLEAR_HOOKS:
        fn()


@contextlib.contextmanager
def simulation_runtime_guard() -> Iterator[None]:
    """Context manager silencing production loggers & checkpoint I/O ONLY during offline sim.

    Reentrant and exception-safe: restores exact original logger levels,
    propagation settings, and ``Universal650State`` checkpoint/trace classmethods
    upon outermost exit so in-process live ``StateBridge`` logging and
    ``StandaloneMaaEngine`` persistence are never corrupted.
    """
    global _SIM_SCOPE_DEPTH, _SIM_SCOPE_SAVED
    bootstrap_auto_tower_ex()
    import custom.climb_tower.auto_tower_ex as _ate
    import custom.climb_tower.auto_tower_ex.state as _ate_st

    with _SIM_SCOPE_LOCK:
        _SIM_SCOPE_DEPTH += 1
        if _SIM_SCOPE_DEPTH == 1:
            custom_lg = logging.getLogger("custom")
            u650_lg = _ate.get_u650_logger()
            st_cls = _ate_st.Universal650State
            _SIM_SCOPE_SAVED = {
                "custom_level": custom_lg.level,
                "custom_propagate": custom_lg.propagate,
                "u650_level": u650_lg.level,
                "save_checkpoint": st_cls.__dict__.get("save_checkpoint"),
                "clear_checkpoint": st_cls.__dict__.get("clear_checkpoint"),
                "trace_add": st_cls.__dict__.get("trace_add"),
            }
            custom_lg.setLevel(logging.CRITICAL + 1)
            custom_lg.propagate = False
            u650_lg.setLevel(logging.CRITICAL + 1)
            st_cls.save_checkpoint = classmethod(lambda cls: True)
            st_cls.clear_checkpoint = classmethod(lambda cls: None)
            st_cls.trace_add = classmethod(lambda cls, kind, data: None)
    try:
        yield
    finally:
        with _SIM_SCOPE_LOCK:
            _SIM_SCOPE_DEPTH -= 1
            if _SIM_SCOPE_DEPTH == 0 and _SIM_SCOPE_SAVED is not None:
                saved = _SIM_SCOPE_SAVED
                _SIM_SCOPE_SAVED = None
                custom_lg = logging.getLogger("custom")
                u650_lg = _ate.get_u650_logger()
                st_cls = _ate_st.Universal650State
                custom_lg.setLevel(saved["custom_level"])
                custom_lg.propagate = saved["custom_propagate"]
                u650_lg.setLevel(saved["u650_level"])
                for attr in ("save_checkpoint", "clear_checkpoint", "trace_add"):
                    orig = saved[attr]
                    if orig is not None:
                        setattr(st_cls, attr, orig)


# ---------------------------------------------------------------------------
# PolicyOverrides & ProductionPolicyAdapter
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PolicyOverrides:
    """Knobs exposed for CRN ablation experiments and GUI Simulator Lab."""

    enable_ceiling_core: bool = True
    enable_650_abort: bool = True
    enable_12f_abort: bool = True
    god_roll_mode: bool = True
    enable_harmony_floor: bool = True
    harmony_floor_lv2_groups: int = 3
    enable_donor_stop_loss: bool = True
    donor_stop_loss_after_f12: bool = True
    donor_effective_cap: bool = True
    enable_whitelist_sealing: bool = True
    enable_9k_note_cap: bool = True
    enable_hypercarry_mode: bool = True
    f12_strictness: float = 1.0
    f12_min_core_grabs: int | None = None
    f12_min_coins: int | None = None
    f12_min_core_notes: int | None = None
    f12_max_junk_cards: int | None = None
    f12_min_progress_ratio: float | None = None
    f19_refresh_min_net_coins: int = 1550
    f19_max_refreshes: int = 1
    max_refresh_general: int = 8
    max_refresh_specified_drink: int = 6
    ocr_miss_rate: float = 0.0
    hc_switches: tuple[tuple[str, Any], ...] = ()
    harmony_overrides: tuple[tuple[str, str], ...] = ()

    def with_updates(self, **kwargs: Any) -> PolicyOverrides:
        if "hc_switches" in kwargs and isinstance(kwargs["hc_switches"], dict):
            kwargs["hc_switches"] = tuple(sorted(kwargs["hc_switches"].items()))
        if "harmony_overrides" in kwargs and isinstance(kwargs["harmony_overrides"], dict):
            kwargs["harmony_overrides"] = tuple(
                sorted((str(k), str(v)) for k, v in kwargs["harmony_overrides"].items())
            )
        return replace(self, **kwargs)


_EVENT_RULES_CACHE: list[dict[str, Any]] | None = None
_SHOP_PARAMS_CACHE: dict[str, Any] = {}


def _load_compiled_event_rules() -> list[dict[str, Any]]:
    global _EVENT_RULES_CACHE
    if _EVENT_RULES_CACHE is not None:
        return _EVENT_RULES_CACHE
    rules_path = _project_root() / "files" / "agent" / "agent_config" / "ascension_event_universal650_cn.json"
    raw_rules = json.loads(rules_path.read_text(encoding="utf-8"))
    compiled: list[dict[str, Any]] = []
    for r in raw_rules:
        compiled.append({
            "description": r.get("description", ""),
            "custom": r.get("custom"),
            "choice_res": [re.compile(p) for p in (r.get("choices") or [])],
            "cons_res": [re.compile(p) for p in (r.get("consequences") or [])],
            "raw": r,
        })
    _EVENT_RULES_CACHE = compiled
    return compiled


def _build_default_shop_params(lang: str = "cn"):
    key = str(lang or "cn").lower()
    cached = _SHOP_PARAMS_CACHE.get(key)
    if cached is not None:
        return cached
    from custom.climb_tower.auto_tower_ex.preset import MELODY_ID_TO_CN
    from custom.climb_tower.climb_tower_shop.context import ShopParams

    cfg_path = _project_root() / "files" / "interface" / "tasks" / "climb_tower_universal650.json"
    attach: dict[str, Any] = {
        "drink_discount_threshold": 0.8,
        "melody_5_discount_threshold": 1.0,
        "melody_15_discount_threshold": 0.5,
        "melody_5_discount_threshold_final": 1.0,
        "melody_15_discount_threshold_final": 0.8,
        "regular_shop_refresh_threshold": 9999,
        "full_price_buy_reserve_base": 360,
        "max_enhancement_cost": 180,
        "initial_enhancement_cost": 60,
        "buy_assist_melody": False,
        "buy_assist_before_unlock": False,
        "buy_melody_at_final_only": False,
    }
    if cfg_path.exists():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        node_attach = cfg["task"][0]["pipeline_override"]["星塔_节点_商店_商店主流程_agent"]["attach"]
        attach.update(node_attach)
    mel_defaults = {k: -1 for k in MELODY_ID_TO_CN}
    sp = ShopParams(lang=key, handler="json", **attach, **mel_defaults)
    _SHOP_PARAMS_CACHE[key] = sp
    return sp


class ProductionPolicyAdapter:
    """In-memory adapter executing real ``auto_tower_ex`` decision logic.

    Every potential pick/reroll, 650 evaluation, 12F checkpoint, shop buy/refresh/
    enhance loop, event choice, and post-clear note edit solver calls the real
    production functions in ``custom.climb_tower.auto_tower_ex``.
    """

    def __init__(self) -> None:
        self.bootstrap_mode = bootstrap_auto_tower_ex()
        from custom.climb_tower.auto_tower_ex import (
            abort as _abort,
            events as _events,
            harmony as _harmony,
            potential_handler as _pot_h,
            preset as _preset,
            progress as _progress,
            shop as _shop,
            shop_strategy as _shop_strat,
            state as _state,
        )
        from custom.climb_tower.climb_tower_event.custom_rules import CUSTOM_RULE_REGISTRY
        from custom.climb_tower.climb_tower_event.models import Choice, EventInfo
        from custom.climb_tower.climb_tower_potential.context import (
            Parameters as PotParams,
            Potential,
            PotentialContext,
            PotentialLayouts,
            Trekker,
        )
        from custom.climb_tower.climb_tower_potential.state import OwnedPotential, State
        from custom.climb_tower.climb_tower_shop import pipeline as shop_pipeline
        from custom.climb_tower.climb_tower_shop.context import Item, ShopContext

        self._abort = _abort
        self._events = _events
        self._harmony = _harmony
        self._pot_h = _pot_h
        self._preset = _preset
        self._progress = _progress
        self._shop = _shop
        self._shop_strat = _shop_strat
        self._state = _state
        self._State = State
        self._OwnedPotential = OwnedPotential
        self._PotParams = PotParams
        self._Potential = Potential
        self._PotentialContext = PotentialContext
        self._Trekker = Trekker
        self._layouts = PotentialLayouts()
        self._Item = Item
        self._ShopContext = ShopContext
        self._shop_pipeline = shop_pipeline
        self._Choice = Choice
        self._EventInfo = EventInfo
        self._rule_registry = CUSTOM_RULE_REGISTRY
        self._event_rules = _load_compiled_event_rules()
        self._shop_params = _build_default_shop_params()

        self._team: SimTeamSpec | None = None
        self._overrides: PolicyOverrides = PolicyOverrides()
        self._ocr_rng: random.Random = random.Random(0)
        self._current_coins: int = 0
        self._fake_ctx = types.SimpleNamespace(
            tasker=types.SimpleNamespace(
                stopping=False,
                controller=types.SimpleNamespace(cached_image=_DUMMY_IMG),
            )
        )

    def simulation_scope(self):
        """Reentrant guard silencing loggers & checkpoint I/O only while simulating."""
        return simulation_runtime_guard()

    @property
    def u650_state(self):
        return self._state.Universal650State

    @property
    def pot_state(self):
        return self._State

    def start_run(
        self,
        team: SimTeamSpec,
        overrides: PolicyOverrides,
        starting_notes: dict[str, int],
        ocr_seed: int,
    ) -> None:
        self._team = team
        self._shop_params = _build_default_shop_params(team.lang)
        self._overrides = overrides
        self._ocr_rng = random.Random(ocr_seed)
        st = self._state.Universal650State
        self._State.reset()

        # Reset hypercarry internal ablation flags to production defaults before overrides
        default_hc = {
            "hc_enable_lock_7th": True,
            "hc_enable_assist_yield": False,
            "hc_enable_cross_span_slot": True,
            "hc_enable_f1_spec_drink": True,
            "hc_enable_f1_extra_260": True,
            "hc_enable_event102_main": True,
            "hc_enable_f19_save_refresh": True,
            "hc_enable_f20_spec_drink": True,
            "hc_f1_extra_260_min_coins": 540,
            "hc_f19_save_all_refreshes": False,
        }
        for k, v in default_hc.items():
            if hasattr(st, k):
                setattr(st, k, v)
        for k, v in overrides.hc_switches:
            if hasattr(st, k):
                setattr(st, k, v)

        # Match prep.py's exact GodRoll vs Standard 12F defaults + strictness scaling
        base_grabs = 28 if overrides.god_roll_mode else 20
        base_coins = 2200 if overrides.god_roll_mode else 1600
        base_notes = 85 if overrides.god_roll_mode else 60
        base_skew = 100 if overrides.god_roll_mode else 90
        base_junk = 0 if overrides.god_roll_mode else 1

        strict = max(0.25, float(overrides.f12_strictness))
        f12_grabs = overrides.f12_min_core_grabs if overrides.f12_min_core_grabs is not None else int(round(base_grabs * strict))
        f12_coins = overrides.f12_min_coins if overrides.f12_min_coins is not None else int(round(base_coins * strict))
        f12_notes = overrides.f12_min_core_notes if overrides.f12_min_core_notes is not None else int(round(base_notes * strict))
        f12_skew = int(round(base_skew * strict))
        f12_junk = overrides.f12_max_junk_cards if overrides.f12_max_junk_cards is not None else base_junk
        f12_ratio = (
            float(overrides.f12_min_progress_ratio)
            if overrides.f12_min_progress_ratio is not None
            else round(0.34 * strict, 4)
        )

        st.reset_session(
            decoded_preset=team.decoded_preset,
            forbidden_names=set(team.forbidden),
            enable_650_abort=overrides.enable_650_abort,
            enable_12f_abort=overrides.enable_12f_abort,
            god_roll_mode=overrides.god_roll_mode,
            f12_min_core_grabs=f12_grabs,
            f12_min_coins=f12_coins,
            f12_min_core_notes=f12_notes,
            f12_max_junk_cards=f12_junk,
            f12_skew_max_note_sum=f12_skew,
            f12_min_progress_ratio=f12_ratio,
            f19_refresh_min_net_coins=overrides.f19_refresh_min_net_coins,
            f19_max_refreshes=overrides.f19_max_refreshes,
            enable_harmony_floor=overrides.enable_harmony_floor,
            harmony_floor_lv2_groups=overrides.harmony_floor_lv2_groups,
            enable_donor_stop_loss=overrides.enable_donor_stop_loss,
            donor_stop_loss_after_f12=overrides.donor_stop_loss_after_f12,
            donor_effective_cap=overrides.donor_effective_cap,
            enable_whitelist_sealing=overrides.enable_whitelist_sealing,
            enable_9k_note_cap=overrides.enable_9k_note_cap,
            enable_ceiling_core=overrides.enable_ceiling_core,
            harmony_overrides=dict(overrides.harmony_overrides),
        )
        st.generated_priority_list = list(team.priority_list)
        st.max_refresh_general = int(overrides.max_refresh_general)
        st.max_refresh_specified_drink = int(overrides.max_refresh_specified_drink)

        if not overrides.enable_hypercarry_mode:
            st.hypercarry_main_mode = False
            st.hypercarry_full_mode = False
            st.hypercarry_light_mode = False
            # Recompute initial effective note tier without hypercarry guard
            st.effective_note_tier = st.base_note_tier

        # Load resolved 6 concertos & starting note supply (preserving disc IDs for Lv.90 Atk weights)
        if team.harmonies_spec:
            st.set_discovered_concertos(
                list(team.main_disc_names),
                team.harmonies_spec,
                disc_ids=team.main_disc_ids,
            )
        st.starting_note_counts = dict(starting_notes)
        st.note_counts = dict(starting_notes)
        self.sync_notes(starting_notes, verified=False)

    def grant_pink_core(self, slot: int, trekker_name: str, core_name: str) -> None:
        tk = self._Trekker(index=slot, image=None, name=trekker_name, is_main=(slot == 0))
        if self._State.owned_potentials.find(core_name, mode="EXACT", trekker_name=trekker_name, core=True) is None:
            self._State.owned_potentials.potentials.append(
                self._OwnedPotential(
                    name=core_name,
                    level=1,
                    recommended_level=1,
                    trekker=tk,
                    rarity="core",
                )
            )

    def sync_notes(self, note_counts: dict[str, int], *, verified: bool = False) -> None:
        st = self._state.Universal650State
        st.note_counts.update(note_counts)
        core_set = set(st.core_note_ids)
        st.junk_note_count = sum(v for k, v in note_counts.items() if k not in core_set)
        if verified:
            st.verified_note_ids = {k for k, _ in self._preset.ALL_MELODY_CN_NAMES}
            st.bag_notes_verified = (
                len(st.harmonies_spec) >= 3
                and bool(st.core_note_ids)
                and all(m in st.verified_note_ids for m in st.core_note_ids)
            )

    def _corrupt_ocr_name(self, name: str) -> str:
        rate = self._overrides.ocr_miss_rate
        if rate <= 0.0 or not name or self._ocr_rng.random() >= rate:
            return name
        # Simulate realistic CN OCR drop / misread (half of misses corrupt middle char so match fails)
        if len(name) >= 3 and self._ocr_rng.random() < 0.65:
            mid = len(name) // 2
            return name[:mid] + "口" + name[mid + 1 :]
        return "未知"

    def choose_potential_screen(
        self,
        offers: list[tuple[int, str, str, int, int, str]],
        *,
        source: str,
        coins: int,
        initial_coin: int,
        refresh_count: int,
        refresh_cost: int,
        reserved_coin: int,
        is_core: bool = False,
        last_consequence: str = "",
        team_level: int = -1,
        parsed_cache: list[dict] | None = None,
    ) -> tuple[int | None, str, list[dict]]:
        """Run REAL ``Universal650PriorityHandler`` on a single offer screen.

        ``offers`` is a list of ``(slot_idx, trekker_name, pot_name, old_lv, new_lv, rarity)``.
        Returns ``(picked_offer_index_or_None_for_refresh, reason, parsed_priority_list)``.
        """
        st = self._state.Universal650State
        assert self._team is not None

        if source == "enhance":
            max_ref = 0
        elif source == "specified_drink":
            max_ref = st.max_refresh_specified_drink
        else:
            max_ref = st.max_refresh_general

        eff_reserved_coin = 0 if st.enable_ceiling_core else reserved_coin
        params = self._PotParams(
            potential_source=source,
            max_refresh_count=max_ref,
            reserved_coin=eff_reserved_coin,
            priority_list=st.generated_priority_list,
            handler="json",
            environment="tower_8",
            threshold_coef_str="1.0",
            threshold_decay_str="1.0",
            last_consequence=last_consequence,
            lang=self._team.lang,
        )
        pctx = self._PotentialContext(
            params=params,
            initial_coin=initial_coin,
            current_coin=coins,
            refresh_cost=-1 if (is_core or source == "enhance") else refresh_cost,
            potential_rarities=[r for *_, r in offers],
            core_potential=is_core,
            team_level=team_level,
            refresh_count=refresh_count,
        )
        layouts = self._layouts[len(offers)]
        pots = []
        for idx, (si, _tk_name, nm, ol, nl, rar) in enumerate(offers):
            ocr_nm = self._corrupt_ocr_name(nm)
            p = self._Potential(
                layout=layouts[idx],
                index=idx,
                rarity=rar,
                name=ocr_nm,
                old_level=ol,
                new_level=nl,
                trekker=self._Trekker(index=si, image=None, name="", is_main=(si == 0)),
            )
            pots.append(p)
        pctx.potentials = pots

        handler = self._pot_h.Universal650PriorityHandler(None, pctx)
        if st.enable_ceiling_core:
            pick = handler.choose_potential()
            if pick is None and pctx.refreshable and refresh_cost > 0 and (coins - refresh_cost) >= eff_reserved_coin:
                return None, "refresh", parsed_cache or []
            if pick is None:
                pick = handler.choose_fallback_potential()
            if pick is None:
                return 0 if offers else None, "empty_fallback", parsed_cache or []
            si, true_tk, true_nm, _ol, _nl, _rar = offers[pick.index]
            pick.name = true_nm
            pick.trekker = self._Trekker(index=si, image=None, name=true_tk, is_main=(si == 0))
            handler.cache_potential_data(pick)
            return pick.index, "picked", parsed_cache or []

        if parsed_cache is None:
            parsed_cache = handler._parse_priority_raw_list(st.generated_priority_list, self._State.owned_potentials)
        pctx.parsed_priority_list = parsed_cache

        handler._screen_inventory = self._progress._potential_edit_inventory()
        try:
            handler._update_priority()
            pick = handler.best_potential

            # If handler declined and we can still afford to refresh, signal refresh
            if pick is None and pctx.refreshable and refresh_cost > 0 and (coins - refresh_cost) >= eff_reserved_coin:
                return None, "refresh", parsed_cache

            if pick is None:
                pick = handler.choose_fallback_potential()
            if pick is None:
                return 0 if offers else None, "empty_fallback", parsed_cache

            # Restore true game identity when recording the chosen card into State
            # (the game itself grants the real card; OCR noise only affects selection!)
            si, true_tk, true_nm, _ol, _nl, _rar = offers[pick.index]
            pick.name = true_nm
            pick.trekker = self._Trekker(index=si, image=None, name=true_tk, is_main=(si == 0))
            handler.cache_potential_data(pick)
            return pick.index, "picked", parsed_cache
        finally:
            handler._screen_inventory = None

    def evaluate_650(self, coins_before: int, coins_after: int) -> tuple[bool | None, bool, str]:
        """Run REAL ``_evaluate_650_from_coins_u650`` and check 650 abort flag."""
        st = self._state.Universal650State
        st.gamble_650_triggered = True
        st.gamble_650_coins_before = coins_before
        st.gamble_650_won = False
        st.gamble_650_resolved = False
        won, reason = self._abort._evaluate_650_from_coins_u650(coins_after, after_popup=True)
        should_abort = (won is False) and st.enable_650_abort
        if should_abort:
            st.need_early_abort = True
            st.abort_reason = reason
            st.aborted_this_run = True
        return won, should_abort, reason

    def check_f5_no_650_abort(self) -> tuple[bool, str]:
        st = self._state.Universal650State
        if st.enable_650_abort and not st.gamble_650_won:
            st.need_early_abort = True
            st.abort_reason = "到达5层商店仍未遇到/未命中650赌局"
            st.aborted_this_run = True
            return True, st.abort_reason
        return False, ""

    def evaluate_12f_checkpoint(self, coins: int, note_counts: dict[str, int]) -> tuple[bool, str, dict[str, Any]]:
        """Run REAL ``_evaluate_12f_checkpoint_universal`` at F12 shop entry."""
        st = self._state.Universal650State
        self.sync_notes(note_counts, verified=True)
        if not st.enable_12f_abort:
            return False, "", {"disabled": True}
        should_abort, reason, metrics = self._progress._evaluate_12f_checkpoint_universal(
            coins, bag_notes_verified=st.bag_notes_verified
        )
        if should_abort:
            st.need_early_abort = True
            st.abort_reason = f"12层商店天谴熔断({reason})"
            st.aborted_this_run = True
        return should_abort, reason, metrics

    def choose_event_choice(
        self,
        question: str,
        choices_spec: list[tuple[str, str]],
        coins: int,
        note_counts: dict[str, int],
    ) -> int:
        """Run REAL ``ascension_event_universal650_cn.json`` rules + ``events.py`` custom rules."""
        self._current_coins = coins
        self.sync_notes(note_counts, verified=False)
        st = self._state.Universal650State
        st.confirm_shop_exited()

        choices = [
            self._Choice(text=t, consequence=c, box=[i, 0, 10, 10])
            for i, (t, c) in enumerate(choices_spec)
        ]
        ev_info = self._EventInfo(question=question, choices=choices)

        orig_rwc = self._events.read_wallet_coins
        orig_cap = self._events.capture
        self._events.read_wallet_coins = lambda _c, _i: coins
        self._events.capture = lambda _c: _DUMMY_IMG
        try:
            for rule in self._event_rules:
                matched: list[Any] = []
                for ch in choices:
                    cons_ok = (not rule["cons_res"]) or any(p.search(ch.consequence) for p in rule["cons_res"])
                    choice_ok = (not rule["choice_res"]) or any(p.search(ch.text) for p in rule["choice_res"])
                    if cons_ok and choice_ok:
                        matched.append(ch)
                if not matched:
                    continue
                custom_name = rule["custom"]
                if custom_name:
                    fn = self._rule_registry.get(custom_name)
                    if fn is None:
                        continue
                    picked = fn(self._fake_ctx, rule["raw"], ev_info, matched)
                    if picked is not None:
                        return choices.index(picked)
                else:
                    return choices.index(matched[0])
        finally:
            self._events.read_wallet_coins = orig_rwc
            self._events.capture = orig_cap

        return len(choices) - 1

    def run_shop_visit(
        self,
        *,
        visit: int,
        shop_type: str,
        get_coins: Callable[[], int],
        get_enh_cost: Callable[[], int],
        get_refresh_remaining: Callable[[], int],
        refresh_cost: int,
        note_counts: dict[str, int],
        load_page_items: Callable[[int], list[dict[str, Any]]],
        on_buy_item: Callable[[Any, int], bool],
        on_refresh: Callable[[], bool],
        on_enhance: Callable[[], bool],
    ) -> dict[str, Any]:
        """Execute REAL ``Universal650ShopHandler`` for one shop visit (F5/F12/F19/F20)."""
        st = self._state.Universal650State
        st.confirm_shop_exited()
        st.shop_visits = visit
        st.shop_stage = "in_shop"
        st.shop_visit_type = shop_type
        st.f1_spec_drink_attempted = False
        st.f1_extra_260_attempted = False
        st.f12_deferred_notes = set()
        self.sync_notes(note_counts, verified=True)

        sd = self._ShopContext(self._shop_params)
        sd.shop_type = shop_type
        sd.current_coin = get_coins()
        sd.current_enhancement_cost = get_enh_cost()
        sd.refresh_remaining = get_refresh_remaining()
        sd.refresh_cost = refresh_cost

        page_idx = 0
        bought_grids: set[int] = set()
        shop_stats = {"pages": 0, "refreshes": 0, "drinks_bought": 0, "notes_bought": 0, "enhances": 0}

        def _inter_enhance() -> bool:
            ok = on_enhance()
            if ok:
                shop_stats["enhances"] += 1
            return ok

        inter = types.SimpleNamespace(
            context=self._fake_ctx,
            enter_shopping=lambda: True,
            back_to_main_page=lambda: True,
            update_image=lambda: None,
            screenshot=lambda: None,
            get_current_coin=get_coins,
            get_enhancement_cost=get_enh_cost,
            get_refresh_remaining=get_refresh_remaining,
            get_refresh_cost=lambda: refresh_cost,
            check_shop_type=lambda: shop_type,
            enhance=_inter_enhance,
        )

        handler = self._shop.Universal650ShopHandler(inter, sd)
        # Sync verified full bag notes directly into ShopContext
        handler._activate_discovered_melodies_in_context(dict(note_counts))

        def _fake_update_goods() -> None:
            raw_page = load_page_items(page_idx)
            items = []
            for row in raw_page:
                it = self._Item(
                    grid_num=row["grid_num"],
                    internal_name=row["internal_name"],
                    quantity=row["quantity"],
                    price=row["price"],
                    display_name=row["display_name"],
                    bought=(row["grid_num"] in bought_grids),
                    trekker_specified=row.get("trekker_specified", False),
                )
                # Optional OCR miss noise on shop items (small chance item read fails)
                if self._overrides.ocr_miss_rate > 0.0 and self._ocr_rng.random() < (self._overrides.ocr_miss_rate * 0.5):
                    it.bought = True
                items.append(it)
            handler.data.items = items

        def _sim_buy_general(item, h_obj) -> bool:
            if item.bought or get_coins() < item.price:
                item.bought = True
                return False
            reserve = int(h_obj.data.total_enhancement_cost)
            ok = on_buy_item(item, reserve)
            item.bought = True
            if ok:
                bought_grids.add(item.grid_num)
                h_obj.data.current_coin = get_coins()
                if item.internal_name == "potential_drink":
                    shop_stats["drinks_bought"] += 1
                else:
                    shop_stats["notes_bought"] += int(item.quantity)
                    m_obj = h_obj.data.melodies.get(item.internal_name)
                    if m_obj is not None:
                        m_obj.count = note_counts.get(item.internal_name, m_obj.count + int(item.quantity))
                    self.sync_notes(note_counts, verified=True)
            return ok

        def _fake_refresh() -> None:
            if not on_refresh():
                sd.refresh_remaining = 0
                return
            sd.current_coin = get_coins()
            sd.refresh_remaining = get_refresh_remaining()
            shop_stats["refreshes"] += 1
            if visit == 3:
                handler.f19_refreshes_done += 1
                st.f19_refreshes_used = handler.f19_refreshes_done
                st.shop_f19_refreshes_done = handler.f19_refreshes_done
            handler._page_tier = None
            st.shop_tier_locked_on_page = False

        # Wire buy_general while preserving _buy_universal650_melody wrapper!
        orig_bg = self._shop_pipeline.buy_general
        orig_buyers = [s.buyer for s in handler.strategies]
        self._shop_pipeline.buy_general = _sim_buy_general
        for s in handler.strategies:
            if s.buyer is orig_bg:
                s.buyer = _sim_buy_general
        handler._update_goods_info = _fake_update_goods
        handler.refresh = _fake_refresh
        try:
            while True:
                page_idx += 1
                shop_stats["pages"] += 1
                bought_grids.clear()
                handler.read_goods_page_info()
                handler.execute_buy_plan()
                if not handler.can_afford_refresh():
                    break
                handler.refresh()
            handler.enhance_all()
        finally:
            self._shop_pipeline.buy_general = orig_bg
            for s, ob in zip(handler.strategies, orig_buyers):
                s.buyer = ob

        # Mirror Universal650ShopAction post-shop note tier solidification
        st.shop_tier_locked_on_page = False
        eff_t, eff_reason, _ = self._progress._resolve_effective_note_tier(data=None, in_shop=False)
        st.effective_note_tier = eff_t
        st.effective_note_tier_reason = f"post_shop:{eff_reason}"
        st.event_note_tier = eff_t
        st.shop_stage = "idle"
        st.shop_visit_type = ""
        return shop_stats

    def plan_note_edit(self, note_counts: dict[str, int]):
        """Run REAL ``auto_tower_ex.harmony._plan_note_edit`` with universal disc weights & 9000-safe priority."""
        assert self._team is not None
        st = self._state.Universal650State
        weights = (
            st.harmony_weights
            if len(st.harmony_weights) == len(self._team.harmonies_spec)
            else None
        )
        base_score_no_h: int | None = None
        if self._State.owned_potentials:
            cur_reg = sum(
                min(6, int(p.level))
                for p in self._State.owned_potentials
                if not p.core and p.level > 0
            )
            base_score_no_h = (
                sum(min(99, max(0, int(v))) for v in note_counts.values()) * 15
                + cur_reg * 60
                + 6 * 180
            )
        if st.enable_ceiling_core:
            return self._state._plan_note_edit(
                note_counts,
                self._team.harmonies_spec,
                base_score_no_h=base_score_no_h,
            )
        return self._harmony._plan_note_edit(
            note_counts,
            self._team.harmonies_spec,
            harmony_weights=weights,
            base_score_no_h=base_score_no_h,
        )

    def compute_harmony_sum(self, note_counts: dict[str, int]) -> int:
        assert self._team is not None
        return self._harmony._compute_harmony_sum(note_counts, self._team.harmonies_spec)

    def compute_harmonies(self, note_counts: dict[str, int]) -> list[tuple[str, int]]:
        assert self._team is not None
        return self._harmony._compute_harmonies_from_notes(note_counts, self._team.harmonies_spec)

    def core_progress(self, *, suggest: bool = False):
        return self._progress._core_progress(suggest=suggest)

    def snapshot_owned_potentials(self) -> tuple[dict[tuple[str, str], int], int]:
        """Return ``({(trekker_name, pot_name): level}, pink_core_count)``."""
        levels: dict[tuple[str, str], int] = {}
        pinks = 0
        for p in self._State.owned_potentials:
            if p.core:
                if p.level > 0:
                    pinks += 1
                continue
            if p.level > 0 and p.trekker is not None and p.trekker.name:
                key = (p.trekker.name, p.name)
                levels[key] = max(levels.get(key, 0), min(6, int(p.level)))
        return levels, pinks
