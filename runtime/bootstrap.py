"""Standalone import bootstrap for AutoTowerEX.

Wires ``sys.path`` and extends ``custom.climb_tower.__path__`` so both:
- vendored upstream MaaStellaSora climb-tower modules
  (``vendor/maastellasora_ct/custom/climb_tower``), and
- our canonical AutoTowerEX package & facade
  (``files/agent/custom/climb_tower``)

resolve cleanly under ``custom.climb_tower.*`` with zero code duplication and
zero dependency on an external MaaStellaSora installation directory.
"""

from __future__ import annotations

import importlib
import os
import sys
import threading
from pathlib import Path
from typing import Any


_SHIM_LOCK = threading.RLock()
_SHIM_INSTALLED = False
CAPTURED_ACTION_CLASSES: dict[str, type[Any]] = {}
CAPTURED_RECOGNITION_CLASSES: dict[str, type[Any]] = {}


def ensure_inprocess_maa_bridge() -> None:
    """Lock MaaFw v6 into in-process Framework mode and capture AgentServer decorators.

    In MaaFw v6, importing ``maa.agent`` invokes ``Library.open(path, agent_server=True)``,
    which redirects ``Library.framework()`` to ``MaaAgentServer.dll`` (where ``Resource``
    and ``Toolkit`` are unimplemented) unless ``Library._api_properties_initialized`` is
    already locked in Framework mode via ``Library.version()``.
    """
    global _SHIM_INSTALLED
    with _SHIM_LOCK:
        if _SHIM_INSTALLED:
            return
        try:
            from maa.library import Library

            if not Library.is_agent_server():
                Library.version()
            from maa.agent.agent_server import AgentServer
        except Exception:
            return

        def _custom_action_decorator(name: str):
            if not name:
                raise ValueError("Custom name must not be empty")

            def _wrapper(action_cls: type[Any]) -> type[Any]:
                with _SHIM_LOCK:
                    CAPTURED_ACTION_CLASSES[name] = action_cls
                if name not in AgentServer._custom_action_holder:
                    AgentServer._custom_action_holder[name] = action_cls()
                return action_cls

            return _wrapper

        def _custom_recognition_decorator(name: str):
            if not name:
                raise ValueError("Custom name must not be empty")

            def _wrapper(reco_cls: type[Any]) -> type[Any]:
                with _SHIM_LOCK:
                    CAPTURED_RECOGNITION_CLASSES[name] = reco_cls
                if name not in AgentServer._custom_recognition_holder:
                    AgentServer._custom_recognition_holder[name] = reco_cls()
                return reco_cls

            return _wrapper

        def _register_action(name: str, action: Any) -> bool:
            with _SHIM_LOCK:
                CAPTURED_ACTION_CLASSES.setdefault(name, type(action))
                AgentServer._custom_action_holder[name] = action
            return True

        def _register_recognition(name: str, recognition: Any) -> bool:
            with _SHIM_LOCK:
                CAPTURED_RECOGNITION_CLASSES.setdefault(name, type(recognition))
                AgentServer._custom_recognition_holder[name] = recognition
            return True

        AgentServer.custom_action = staticmethod(_custom_action_decorator)  # type: ignore[assignment]
        AgentServer.custom_recognition = staticmethod(_custom_recognition_decorator)  # type: ignore[assignment]
        AgentServer.register_custom_action = staticmethod(_register_action)  # type: ignore[assignment]
        AgentServer.register_custom_recognition = staticmethod(_register_recognition)  # type: ignore[assignment]
        _SHIM_INSTALLED = True


def find_project_root(project_root: Path | None = None) -> Path:
    """Resolve the repository root containing ``vendor/``, ``files/``, and ``resources/``."""
    if project_root is not None:
        return Path(project_root).resolve()
    return Path(__file__).resolve().parents[1]


def _ensure_sys_path(entry: str, *, front: bool = True) -> None:
    norm = os.path.normcase(os.path.abspath(entry))
    existing = [
        idx for idx, p in enumerate(sys.path)
        if p and os.path.normcase(os.path.abspath(p)) == norm
    ]
    if front:
        for idx in reversed(existing):
            sys.path.pop(idx)
        sys.path.insert(0, entry)
    elif not existing:
        sys.path.append(entry)


def _ensure_pkg_path(pkg, entry: str, *, front: bool = False) -> None:
    pkg_path = getattr(pkg, "__path__", None)
    if pkg_path is None:
        return
    norm = os.path.normcase(os.path.abspath(entry))
    present = any(os.path.normcase(os.path.abspath(p)) == norm for p in pkg_path)
    if not present:
        if front:
            pkg_path.insert(0, entry)
        else:
            pkg_path.append(entry)


def setup_standalone_paths(project_root: Path | None = None) -> dict[str, Path]:
    """Configure standalone import paths without touching external MaaStellaSora installs.

    Idempotent: safe to call multiple times in the same interpreter.
    """
    root = find_project_root(project_root)
    vendor_dir = root / "vendor" / "maastellasora_ct"
    vendor_custom_dir = vendor_dir / "custom"
    vendor_ct_dir = vendor_custom_dir / "climb_tower"
    files_agent_dir = root / "files" / "agent"
    files_ct_dir = files_agent_dir / "custom" / "climb_tower"
    agent_config_dir = files_agent_dir / "agent_config"
    resources_dir = root / "resources"

    if not vendor_ct_dir.is_dir():
        raise FileNotFoundError(
            f"Vendored climb-tower runtime not found at {vendor_ct_dir}. "
            "Run tools/sync_upstream.py --upstream <MaaStellaSora_dir> --apply first."
        )
    if not files_ct_dir.is_dir():
        raise FileNotFoundError(f"AutoTowerEX source directory not found at {files_ct_dir}.")

    # Ensure vendored agent logs stay inside the repo's gitignored logs/ directory
    os.environ.setdefault("AUTOTOWEREX_LOG_DIR", str(root / "logs"))

    # Keep vendor_dir ahead of files/agent so `custom` and `utils` resolve from vendor,
    # while `root` remains importable for `runtime`, `sim`, `tools`, `gui`.
    _ensure_sys_path(str(root), front=True)
    _ensure_sys_path(str(vendor_dir), front=True)

    # Remove any accidental top-level files/agent path that could shadow vendor `custom`
    norm_files_agent = os.path.normcase(os.path.abspath(str(files_agent_dir)))
    sys.path[:] = [
        p for p in sys.path
        if not p or os.path.normcase(os.path.abspath(p)) != norm_files_agent
    ]

    importlib.invalidate_caches()

    # Lock MaaFw v6 in-process Framework mode BEFORE importing custom.climb_tower
    # (which imports maa.agent.agent_server and evaluates @AgentServer decorators).
    ensure_inprocess_maa_bridge()

    # Bind `custom` and `custom.climb_tower` and extend __path__ across vendor + files/agent
    custom_pkg = importlib.import_module("custom")
    _ensure_pkg_path(custom_pkg, str(vendor_custom_dir), front=True)

    ct_pkg = importlib.import_module("custom.climb_tower")
    _ensure_pkg_path(ct_pkg, str(vendor_ct_dir), front=True)
    _ensure_pkg_path(ct_pkg, str(files_ct_dir), front=False)

    importlib.invalidate_caches()

    return {
        "project_root": root,
        "vendor_dir": vendor_dir,
        "files_ct_dir": files_ct_dir,
        "agent_config_dir": agent_config_dir,
        "resources_dir": resources_dir,
    }


def verify_isolation() -> list[str]:
    """Return any loaded module paths that point to an external MaaStellaSora installation.

    Note: ``vendor/maastellasora_ct`` inside our own repository is expected and allowed;
    only external paths outside this project root containing ``maastellasora`` are flagged.
    """
    root_norm = os.path.normcase(os.path.abspath(str(find_project_root())))
    offenders: list[str] = []
    for name, mod in list(sys.modules.items()):
        mod_file = getattr(mod, "__file__", None)
        if not mod_file or not os.path.isabs(str(mod_file)):
            continue
        norm_file = os.path.normcase(os.path.abspath(str(mod_file)))
        if norm_file.startswith(root_norm):
            continue
        if "maastellasora" in norm_file:
            offenders.append(f"{name}: {mod_file}")
    return sorted(offenders)
