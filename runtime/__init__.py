"""Standalone in-process MaaFramework v6 runtime for AutoTowerEX."""

from __future__ import annotations

from typing import Any

from .bootstrap import find_project_root, setup_standalone_paths, verify_isolation
from .state_bridge import StateBridge

__all__ = [
    "RunConfig",
    "StandaloneMaaEngine",
    "StateBridge",
    "find_project_root",
    "register_all_custom_nodes",
    "setup_standalone_paths",
    "verify_isolation",
]


def __getattr__(name: str) -> Any:
    if name in ("RunConfig", "StandaloneMaaEngine", "register_all_custom_nodes"):
        from . import maa_engine

        return getattr(maa_engine, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
