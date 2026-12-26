"""Thread-safe live runtime state bridge and structured log ring buffer.

Designed to connect the in-process MaaFramework worker thread with CLI monitors
and Phase 2 PySide6 GUI dashboards (timers or Qt signal adapters) without
requiring PySide6 at import time.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from collections import deque
from datetime import datetime
from typing import Any, Callable


def _infer_phase_from_node(node_name: str, current_phase: str) -> str:
    if not node_name:
        return current_phase
    if "入口" in node_name or "prep" in node_name:
        return "prep"
    if "编队角色" in node_name or "选择队伍" in node_name:
        return "party_select"
    if "编队秘纹" in node_name:
        return "setup_scan"
    if "早退" in node_name or "中止" in node_name or "放弃" in node_name:
        return "aborting"
    if "商店" in node_name:
        return "shop"
    if "潜能" in node_name:
        return "potential"
    if "对话" in node_name or "事件" in node_name:
        return "event"
    if "记录界面" in node_name or "保存记录" in node_name:
        return "settlement"
    if "循环" in node_name:
        return "loop"
    if "爬塔" in node_name or "星塔_" in node_name:
        return "climbing"
    return current_phase


def _infer_floor_label(shop_visits: int, shop_stage: str, shop_visit_type: str, phase: str) -> tuple[str, int]:
    if phase == "idle":
        return "-", 0
    if phase == "settlement":
        return "F20 (结算)", 20
    if shop_visit_type == "final" or shop_visits >= 4:
        return ("F20 (最终商店)" if shop_stage in ("in_shop", "pending_exit") else "F20"), 20
    if shop_visits == 3:
        return ("F19 (商店)" if shop_stage in ("in_shop", "pending_exit") else "F19-20"), 19
    if shop_visits == 2:
        return ("F12 (商店)" if shop_stage in ("in_shop", "pending_exit") else "F13-18"), (12 if shop_stage != "idle" else 13)
    if shop_visits == 1:
        return ("F5 (商店)" if shop_stage in ("in_shop", "pending_exit") else "F6-11"), (5 if shop_stage != "idle" else 6)
    if phase in ("prep", "party_select", "setup_scan", "starting"):
        return "准备中", 0
    return "F1-4", 1


class _StateBridgeLogHandler(logging.Handler):
    """Forwards Python logging records into StateBridge's structured ring buffer."""

    def __init__(self, bridge: "StateBridge") -> None:
        super().__init__(level=logging.INFO)
        self._bridge = bridge

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record) if self.formatter else record.getMessage()
            self._bridge.append_log(
                level=record.levelname.lower(),
                message=msg,
                logger_name=record.name,
            )
        except Exception:
            pass


class StateBridge:
    """Thread-safe snapshot & log hub bridging MaaFw worker execution to UI/CLI."""

    def __init__(self, *, max_logs: int = 300) -> None:
        self._lock = threading.RLock()
        self._running: bool = False
        self._stopping: bool = False
        self._phase: str = "idle"
        self._current_node: str = ""
        self._last_error: str = ""
        self._started_at: float | None = None
        self._finished_at: float | None = None
        self._last_coins: int | None = None
        self._active_config: dict[str, Any] = {}
        self._logs: deque[dict[str, Any]] = deque(maxlen=max(10, int(max_logs)))
        self._subscribers: list[Callable[[str, dict[str, Any]], None]] = []
        self._log_handler: _StateBridgeLogHandler | None = None

    def attach_logger(self, logger_names: tuple[str, ...] = ("custom", "runtime")) -> None:
        """Attach a single deduplicated log handler to runtime/custom loggers."""
        with self._lock:
            if self._log_handler is None:
                self._log_handler = _StateBridgeLogHandler(self)
            handler = self._log_handler
        for name in logger_names:
            lg = logging.getLogger(name)
            if handler not in lg.handlers:
                lg.addHandler(handler)

    def detach_logger(self, logger_names: tuple[str, ...] = ("custom", "runtime")) -> None:
        with self._lock:
            handler = self._log_handler
        if handler is None:
            return
        for name in logger_names:
            lg = logging.getLogger(name)
            if handler in lg.handlers:
                lg.removeHandler(handler)

    def subscribe(self, callback: Callable[[str, dict[str, Any]], None]) -> None:
        """Register an event callback ``fn(event_kind, payload)`` (Qt-signal friendly)."""
        with self._lock:
            if callback not in self._subscribers:
                self._subscribers.append(callback)

    def unsubscribe(self, callback: Callable[[str, dict[str, Any]], None]) -> None:
        with self._lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

    def _notify(self, kind: str, payload: dict[str, Any]) -> None:
        with self._lock:
            subs = list(self._subscribers)
        for cb in subs:
            try:
                cb(kind, payload)
            except Exception:
                pass

    def append_log(
        self,
        level: str,
        message: str,
        *,
        logger_name: str = "",
        node: str = "",
    ) -> dict[str, Any]:
        entry = {
            "ts": datetime.now().strftime("%H:%M:%S"),
            "level": str(level or "info").lower(),
            "logger": str(logger_name or ""),
            "node": str(node or self._current_node),
            "message": str(message),
        }
        with self._lock:
            self._logs.append(entry)
        self._notify("log", entry)
        return entry

    def get_recent_logs(self, limit: int = 80) -> list[dict[str, Any]]:
        with self._lock:
            if limit <= 0:
                return []
            return list(self._logs)[-limit:]

    def clear_logs(self) -> None:
        with self._lock:
            self._logs.clear()

    def on_run_started(self, config_summary: dict[str, Any] | None = None) -> None:
        with self._lock:
            self._running = True
            self._stopping = False
            self._phase = "starting"
            self._current_node = "星塔_入口_agent"
            self._last_error = ""
            self._started_at = time.time()
            self._finished_at = None
            self._active_config = dict(config_summary or {})
        self.append_log("info", "AutoTowerEX standalone task started.", logger_name="runtime.maa_engine")
        self._notify("state", {"running": True, "phase": "starting"})

    def on_stop_requested(self) -> None:
        with self._lock:
            if self._running:
                self._stopping = True
                self._phase = "stopping"
        self.append_log("info", "Stop requested.", logger_name="runtime.maa_engine")
        self._notify("state", {"running": self._running, "stopping": True, "phase": self._phase})

    def on_run_finished(self, *, succeeded: bool, error: str = "") -> None:
        with self._lock:
            self._running = False
            self._stopping = False
            self._finished_at = time.time()
            self._last_error = str(error or "")
            self._phase = "idle" if succeeded and not error else ("error" if error else "idle")
        lvl = "info" if succeeded and not error else "error"
        msg = "Task finished." if succeeded and not error else f"Task ended with error: {error or 'stopped'}"
        self.append_log(lvl, msg, logger_name="runtime.maa_engine")
        self._notify("state", {"running": False, "succeeded": succeeded, "error": self._last_error})

    def on_node_event(self, node_name: str, status: str, detail: dict[str, Any] | None = None) -> None:
        with self._lock:
            if node_name:
                self._current_node = node_name
                self._phase = _infer_phase_from_node(node_name, self._phase)
        self._notify("node", {"node": node_name, "status": status, "detail": dict(detail or {})})

    def update_coins(self, coins: int) -> None:
        if coins >= 0:
            with self._lock:
                self._last_coins = int(coins)

    @staticmethod
    def _load_runtime_states() -> tuple[Any, Any, Any]:
        """Safely fetch Universal650State, State, and _compute_harmonies_from_notes if loaded."""
        u650_state = None
        pot_state = None
        calc_harmonies = None

        st_mod = sys.modules.get("custom.climb_tower.auto_tower_ex.state")
        if st_mod is not None:
            u650_state = getattr(st_mod, "Universal650State", None)
            calc_harmonies = getattr(st_mod, "_compute_harmonies_from_notes", None)

        pot_mod = sys.modules.get("custom.climb_tower.climb_tower_potential.state")
        if pot_mod is not None:
            pot_state = getattr(pot_mod, "State", None)

        return u650_state, pot_state, calc_harmonies

    def get_live_snapshot(self, *, log_limit: int = 50) -> dict[str, Any]:
        """Return a JSON-serializable thread-safe snapshot of live AutoTowerEX state."""
        with self._lock:
            running = self._running
            stopping = self._stopping
            phase = self._phase
            current_node = self._current_node
            last_error = self._last_error
            started_at = self._started_at
            finished_at = self._finished_at
            last_coins = self._last_coins
            recent_logs = list(self._logs)[-max(0, int(log_limit)):] if log_limit > 0 else []

        u650, pot_state, calc_harmonies = self._load_runtime_states()

        # Defaults when auto_tower_ex has not yet started a session
        shop_visits = 0
        shop_stage = "idle"
        shop_visit_type = ""
        refresh_left = 2
        plus3_used = 0
        plus3_reliable = True
        enhance_plus2_count = 0
        coins: int | None = last_coins

        gamble_650: dict[str, Any] = {
            "triggered": False,
            "won": False,
            "resolved": False,
            "coins_before": -1,
            "status": "idle",
        }
        f12_status: dict[str, Any] = {
            "evaluated": False,
            "passed": None,
            "reason": "",
            "record": None,
        }
        core_progress: dict[str, Any] = {
            "total_targets": 0,
            "opened": 0,
            "maxed": 0,
            "missing_levels": 0,
            "owned_count": 0,
            "by_trekker": {},
        }
        notes: dict[str, Any] = {
            "counts": {},
            "core_note_ids": [],
            "master_note": "",
            "junk_count": 0,
            "total": 0,
            "tier": 2,
            "tier_reason": "base",
        }
        concertos: dict[str, Any] = {
            "discovered": False,
            "discs": [],
            "count": 0,
            "levels": [],
            "total_levels": 0,
        }
        checkpoint: dict[str, Any] = {
            "exists": False,
            "path": "",
            "resumed": False,
            "resumed_cold": False,
        }
        counters: dict[str, Any] = {
            "completed_runs": 0,
            "aborted_runs": 0,
            "decomposed_runs": 0,
            "opened_target_runs": 0,
            "graduated_runs": 0,
        }
        team: dict[str, Any] = {
            "element": "",
            "main_trekker": "",
            "trekkers": [],
            "lang": "cn",
            "share_code": "",
            "hypercarry_shape": [0, 0, 0],
        }
        abort: dict[str, Any] = {
            "need_early_abort": False,
            "aborted_this_run": False,
            "reason": "",
        }

        if u650 is not None:
            try:
                shop_visits = int(getattr(u650, "shop_visits", 0) or 0)
                shop_stage = str(getattr(u650, "shop_stage", "idle") or "idle")
                shop_visit_type = str(getattr(u650, "shop_visit_type", "") or "")

                donor_shop = getattr(u650, "donor_shop_context", None)
                if donor_shop is not None and getattr(donor_shop, "refresh_remaining", None) is not None:
                    refresh_left = max(0, int(donor_shop.refresh_remaining))
                    shop_coin = getattr(donor_shop, "current_coin", None)
                    if isinstance(shop_coin, int) and shop_coin >= 0:
                        coins = shop_coin
                else:
                    used = int(getattr(u650, "f19_refreshes_used", 0) or 0)
                    refresh_left = max(0, 2 - used)

                plus3_used = int(getattr(u650, "new_plus3_count", 0) or 0)
                plus3_reliable = bool(getattr(u650, "plus3_count_reliable", True))
                enhance_plus2_count = int(getattr(u650, "enhance_plus2_count", 0) or 0)

                trig = bool(getattr(u650, "gamble_650_triggered", False))
                won = bool(getattr(u650, "gamble_650_won", False))
                resolved = bool(getattr(u650, "gamble_650_resolved", False))
                cb = int(getattr(u650, "gamble_650_coins_before", -1))
                g_status = (
                    "won" if won
                    else ("lost" if resolved else ("pending" if trig else "idle"))
                )
                gamble_650 = {
                    "triggered": trig,
                    "won": won,
                    "resolved": resolved,
                    "coins_before": cb,
                    "status": g_status,
                }

                cp12 = getattr(u650, "checkpoint_12f_record", None)
                if isinstance(cp12, dict):
                    f12_status = {
                        "evaluated": True,
                        "passed": bool(cp12.get("passed")),
                        "reason": str(cp12.get("reason") or ""),
                        "record": dict(cp12),
                    }
                    if coins is None and isinstance(cp12.get("coins"), int) and cp12["coins"] >= 0:
                        coins = cp12["coins"]

                # Fallback coins from recent run_trace entries
                if coins is None:
                    trace = getattr(u650, "run_trace", None) or []
                    for row in reversed(trace):
                        if isinstance(row, dict):
                            cval = row.get("coin", row.get("coins"))
                            if isinstance(cval, int) and cval >= 0:
                                coins = cval
                                break
                if coins is None and cb >= 0:
                    coins = cb

                # Core potential progress
                targets_by_tk = dict(getattr(u650, "trekker_core_targets", None) or {})
                owned_pots = getattr(pot_state, "owned_potentials", None) if pot_state is not None else None
                owned_count = len(owned_pots) if owned_pots is not None else 0
                total_targets = 0
                opened = 0
                maxed = 0
                missing_levels = 0
                by_trekker: dict[str, dict[str, Any]] = {}
                for tk, t_names in targets_by_tk.items():
                    tk_items: list[dict[str, Any]] = []
                    for cname in t_names:
                        total_targets += 1
                        lv = 0
                        if owned_pots is not None:
                            try:
                                lv = int(owned_pots.find_level(cname, mode="EXACT", trekker_name=tk) or 0)
                                if lv <= 0:
                                    lv = int(owned_pots.find_level(cname, mode="CONTAINS") or 0)
                            except Exception:
                                lv = 0
                        if lv >= 1:
                            opened += 1
                        if lv >= 6:
                            maxed += 1
                        missing_levels += max(0, 6 - lv)
                        tk_items.append({"name": cname, "level": lv, "target": 6})
                    by_trekker[tk] = {
                        "targets": len(t_names),
                        "opened": sum(1 for x in tk_items if x["level"] >= 1),
                        "maxed": sum(1 for x in tk_items if x["level"] >= 6),
                        "potentials": tk_items,
                    }
                core_progress = {
                    "total_targets": total_targets,
                    "opened": opened,
                    "maxed": maxed,
                    "missing_levels": missing_levels,
                    "owned_count": owned_count,
                    "by_trekker": by_trekker,
                }

                # Notes
                note_counts = {
                    str(k): int(v)
                    for k, v in (getattr(u650, "note_counts", None) or {}).items()
                    if isinstance(v, (int, float))
                }
                notes = {
                    "counts": note_counts,
                    "core_note_ids": list(getattr(u650, "core_note_ids", None) or []),
                    "master_note": str(getattr(u650, "master_note", "") or ""),
                    "junk_count": int(getattr(u650, "junk_note_count", 0) or 0),
                    "total": sum(note_counts.values()),
                    "tier": int(getattr(u650, "effective_note_tier", 2) or 2),
                    "tier_reason": str(getattr(u650, "effective_note_tier_reason", "base") or "base"),
                }

                # Concertos
                h_spec = getattr(u650, "harmonies_spec", None) or []
                h_weights = list(getattr(u650, "harmony_weights", None) or [])
                h_levels: list[dict[str, Any]] = []
                if h_spec and calc_harmonies is not None:
                    try:
                        for i, (nm, lv) in enumerate(calc_harmonies(note_counts)):
                            w = int(h_weights[i]) if i < len(h_weights) else 1
                            h_levels.append({"name": str(nm), "level": int(lv), "weight": w})
                    except Exception:
                        pass
                concertos = {
                    "discovered": bool(getattr(u650, "concertos_discovered", False)),
                    "discs": list(getattr(u650, "discovered_discs", None) or []),
                    "count": len(h_spec),
                    "levels": h_levels,
                    "total_levels": sum(x["level"] for x in h_levels),
                }

                # Checkpoint
                cp_path_obj = None
                if hasattr(u650, "checkpoint_path"):
                    try:
                        cp_path_obj = u650.checkpoint_path()
                    except Exception:
                        cp_path_obj = None
                checkpoint = {
                    "exists": bool(cp_path_obj and cp_path_obj.is_file()),
                    "path": str(cp_path_obj) if cp_path_obj is not None else "",
                    "resumed": bool(getattr(u650, "resumed_from_checkpoint", False)),
                    "resumed_cold": bool(getattr(u650, "resumed_without_checkpoint", False)),
                }

                counters = {
                    "completed_runs": int(getattr(u650, "completed_runs", 0) or 0),
                    "aborted_runs": int(getattr(u650, "aborted_runs", 0) or 0),
                    "decomposed_runs": int(getattr(u650, "decomposed_runs", 0) or 0),
                    "opened_target_runs": int(getattr(u650, "opened_target_runs", 0) or 0),
                    "graduated_runs": int(getattr(u650, "graduated_runs", 0) or 0),
                }

                hc_shape = getattr(u650, "hypercarry_shape", (0, 0, 0))
                team = {
                    "element": str(getattr(u650, "element", "") or ""),
                    "main_trekker": str(getattr(u650, "main_trekker", "") or ""),
                    "trekkers": list(getattr(u650, "trekker_order", None) or []),
                    "lang": str(getattr(u650, "lang", "cn") or "cn"),
                    "share_code": str(getattr(u650, "share_code", "") or ""),
                    "hypercarry_shape": list(hc_shape) if isinstance(hc_shape, (tuple, list)) else [0, 0, 0],
                }

                abort = {
                    "need_early_abort": bool(getattr(u650, "need_early_abort", False)),
                    "aborted_this_run": bool(getattr(u650, "aborted_this_run", False)),
                    "reason": str(getattr(u650, "abort_reason", "") or ""),
                }
            except Exception:
                pass

        floor_label, floor_num = _infer_floor_label(shop_visits, shop_stage, shop_visit_type, phase)
        elapsed_sec = (
            (finished_at - started_at) if (started_at is not None and finished_at is not None)
            else ((time.time() - started_at) if (started_at is not None and running) else 0.0)
        )

        return {
            "running": running,
            "stopping": stopping,
            "phase": phase,
            "current_node": current_node,
            "floor": floor_label,
            "floor_num": floor_num,
            "coins": coins,
            "gamble_650": gamble_650,
            "f12_status": f12_status,
            "shop_visits": shop_visits,
            "shop_stage": shop_stage,
            "refresh_left": refresh_left,
            "plus3_used": plus3_used,
            "plus3_cap": 10,
            "plus3_reliable": plus3_reliable,
            "enhance_plus2_count": enhance_plus2_count,
            "enhance_plus2_cap": 5,
            "core_progress": core_progress,
            "notes": notes,
            "concertos": concertos,
            "checkpoint": checkpoint,
            "counters": counters,
            "team": team,
            "abort": abort,
            "elapsed_sec": round(max(0.0, elapsed_sec), 1),
            "last_error": last_error,
            "recent_logs": recent_logs,
        }
