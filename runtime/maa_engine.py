"""In-process MaaFramework v6 engine for standalone AutoTowerEX execution.

Replaces MFAAvalonia + AgentServer IPC with direct in-process ``Tasker``,
``Resource``, ``Win32Controller`` / ``AdbController`` / ``PlayCoverController``,
and ``Toolkit`` calls while reusing the exact canonical ``auto_tower_ex``
scripts and vendored MaaStellaSora climb-tower runtime.
"""

from __future__ import annotations

import argparse
import ctypes
import importlib
import json
import math
import re
import shutil
import subprocess
import sys
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from maa.library import Library

# CRITICAL (MaaFw v6): lock Library into in-process MaaFramework mode BEFORE
# importing `maa.agent.agent_server`. Importing `maa.agent` runs
# `Library.open(path, agent_server=True)`, which silently switches
# `Library.framework()` to `MaaAgentServer.dll` (breaking Resource/Tasker/Toolkit)
# unless `Library._api_properties_initialized` is already locked via `Library.version()`.
_MAAFW_VERSION = Library.version()

from maa.agent.agent_server import AgentServer
from maa.context import Context, ContextEventSink
from maa.controller import AdbController, Controller, PlayCoverController, Win32Controller
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.define import MaaWin32InputMethodEnum, MaaWin32ScreencapMethodEnum
from maa.event_sink import NotificationType
from maa.resource import Resource
from maa.tasker import Tasker, TaskerEventSink
from maa.toolkit import Toolkit

from .bootstrap import (
    CAPTURED_ACTION_CLASSES,
    CAPTURED_RECOGNITION_CLASSES,
    ensure_inprocess_maa_bridge,
    find_project_root,
    setup_standalone_paths,
    verify_isolation,
)
from .state_bridge import StateBridge


DEFAULT_ENTRY_NODE = "星塔_入口_agent"
DEFAULT_WIN32_CLASS_REGEX = r"UnityWndClass"
DEFAULT_WIN32_WINDOW_REGEX = r"xtlr|星塔旅人|ステラソラ|StellaSora"
SUPPORTED_LANGS = ("cn", "tw", "en", "jp", "kr")
UNITY_16_9_LAUNCH_ARGS = "-screen-fullscreen 0 -screen-width 1280 -screen-height 720"

_COMMON_ASPECT_RATIOS: tuple[tuple[float, str], ...] = (
    (16.0 / 9.0, "16:9"),
    (16.0 / 10.0, "16:10"),
    (21.0 / 9.0, "21:9"),
    (64.0 / 27.0, "21:9"),
    (32.0 / 9.0, "32:9"),
    (3.0 / 2.0, "3:2"),
    (4.0 / 3.0, "4:3"),
    (5.0 / 4.0, "5:4"),
    (9.0 / 16.0, "9:16"),
)


class _Win32Rect(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


def is_win32_controller(controller_type: str | None) -> bool:
    """Return ``True`` when the configured controller targets a Windows desktop game window."""
    return str(controller_type or "win32_bg").strip().lower() in ("win32_bg", "win32_fg")


def is_running_as_admin() -> bool:
    """Return ``True`` if the current process already holds Windows Administrator privileges."""
    if sys.platform != "win32":
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def build_elevation_launch_spec(
    project_root: Path,
    argv: list[str] | None = None,
) -> tuple[str, str, str]:
    """Build ``(executable, parameters, working_dir)`` for elevated UAC relaunch.

    Prefers ``SuperVita.exe`` in ``project_root`` when present (covering portable
    releases and local launcher builds cleanly without console flicker), and
    falls back to ``pythonw.exe`` / ``sys.executable`` + ``app.py`` in source checkouts.
    """
    root = Path(project_root).resolve()
    raw_args = list(argv) if argv is not None else list(sys.argv[1:])

    forwarded: list[str] = []
    skip_next = False
    for tok in raw_args:
        if skip_next:
            skip_next = False
            continue
        low = str(tok).strip().lower()
        if low == "--screenshot-dir":
            skip_next = True
            continue
        if low.startswith("--screenshot-dir="):
            continue
        forwarded.append(str(tok))

    launcher_exe = root / "SuperVita.exe"
    if launcher_exe.is_file():
        return str(launcher_exe), subprocess.list2cmdline(forwarded), str(root)

    py_exe = Path(sys.executable)
    if sys.platform == "win32" and py_exe.name.lower() == "python.exe":
        sibling_pyw = py_exe.with_name("pythonw.exe")
        if sibling_pyw.is_file():
            py_exe = sibling_pyw

    app_py = root / "app.py"
    cmd_args = [str(app_py), *forwarded]
    return str(py_exe), subprocess.list2cmdline(cmd_args), str(root)


def relaunch_as_admin(
    project_root: Path,
    argv: list[str] | None = None,
) -> tuple[bool, str]:
    """Invoke Windows UAC (``ShellExecuteW`` with ``runas``) to launch an elevated SuperVita instance."""
    if sys.platform != "win32":
        return False, "当前系统不支持 Windows 管理员提权。"
    exe, params, cwd = build_elevation_launch_spec(project_root, argv=argv)
    try:
        ret = int(
            ctypes.windll.shell32.ShellExecuteW(
                None,
                "runas",
                exe,
                params or None,
                cwd,
                1,  # SW_SHOWNORMAL
            )
        )
    except Exception as exc:
        return False, f"请求管理员权限失败：{exc}"
    if ret > 32:
        return True, ""
    if ret == 5:
        return False, "已取消管理员授权，当前继续以普通权限运行。"
    return False, f"未能拉起管理员进程（Windows 返回码 {ret}）。"


def get_win32_client_size(hwnd: int) -> tuple[int, int] | None:
    """Return ``(width, height)`` of a Win32 window's client area, or ``(0, 0)`` if minimized."""
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        user32 = ctypes.windll.user32
        handle = ctypes.c_void_p(int(hwnd))
        if hasattr(user32, "IsWindow") and not user32.IsWindow(handle):
            return None
        if hasattr(user32, "IsIconic") and user32.IsIconic(handle):
            return (0, 0)
        rect = _Win32Rect()
        if not user32.GetClientRect(handle, ctypes.byref(rect)):
            return None
        return (max(0, int(rect.right - rect.left)), max(0, int(rect.bottom - rect.top)))
    except Exception:
        return None


def inspect_game_aspect_ratio(
    width: int,
    height: int,
    *,
    tolerance: float = 0.03,
) -> dict[str, Any]:
    """Validate whether a game viewport ``(width, height)`` matches the 16:9 pipeline coordinate space."""
    w = int(width or 0)
    h = int(height or 0)
    if w <= 0 or h <= 0:
        return {
            "ok": False,
            "issue": "minimized",
            "width": w,
            "height": h,
            "ratio": 0.0,
            "ratio_label": "已最小化",
        }

    ratio = float(w) / float(h)
    target = 16.0 / 9.0
    is_16_9 = abs(ratio - target) / target <= float(tolerance)

    ratio_label = ""
    if is_16_9:
        ratio_label = "16:9"
    else:
        for ref_ratio, label in _COMMON_ASPECT_RATIOS:
            if abs(ratio - ref_ratio) / ref_ratio <= 0.025:
                ratio_label = label
                break
        if not ratio_label:
            g = math.gcd(w, h)
            rw, rh = w // g, h // g
            if rw <= 32 and rh <= 32:
                ratio_label = f"{rw}:{rh}"
            else:
                ratio_label = f"{ratio:.2f}:1"

    return {
        "ok": is_16_9,
        "issue": "" if is_16_9 else "non_16_9",
        "width": w,
        "height": h,
        "ratio": round(ratio, 4),
        "ratio_label": ratio_label,
    }

_REGISTRY_LOCK = threading.RLock()


def load_custom_modules(project_root: Path | None = None) -> None:
    """Bootstrap standalone paths and import all upstream climb-tower + AutoTowerEX modules."""
    ensure_inprocess_maa_bridge()
    setup_standalone_paths(project_root)

    # Importing `custom.climb_tower` loads the 8 vendored upstream climb-tower modules.
    # Importing `custom.climb_tower.universal_650_script` loads all AutoTowerEX custom nodes
    # and registers its 5 @custom_rule event handlers.
    importlib.import_module("custom.climb_tower")
    importlib.import_module("custom.climb_tower.universal_650_script")


def register_all_custom_nodes(
    resource: Resource,
    *,
    project_root: Path | None = None,
) -> dict[str, list[str]]:
    """Register every captured custom action & recognition directly onto a ``Resource``."""
    load_custom_modules(project_root)

    actions: dict[str, CustomAction] = {}
    recognitions: dict[str, CustomRecognition] = {}

    with _REGISTRY_LOCK:
        for name, inst in AgentServer._custom_action_holder.items():
            actions[name] = inst
        for name, cls in CAPTURED_ACTION_CLASSES.items():
            actions[name] = cls()

        for name, inst in AgentServer._custom_recognition_holder.items():
            recognitions[name] = inst
        for name, cls in CAPTURED_RECOGNITION_CLASSES.items():
            recognitions[name] = cls()

    registered_actions: list[str] = []
    for name in sorted(actions):
        if not resource.register_custom_action(name, actions[name]):
            raise RuntimeError(f"Failed to register custom action: {name}")
        registered_actions.append(name)

    registered_recognitions: list[str] = []
    for name in sorted(recognitions):
        if not resource.register_custom_recognition(name, recognitions[name]):
            raise RuntimeError(f"Failed to register custom recognition: {name}")
        registered_recognitions.append(name)

    return {
        "actions": registered_actions,
        "recognitions": registered_recognitions,
    }


def _normalize_lang(lang: str | None) -> str:
    raw = str(lang or "cn").strip().lower()
    mapping = {
        "cn": "cn",
        "zh": "cn",
        "zh_cn": "cn",
        "zh-cn": "cn",
        "tw": "tw",
        "zh_tw": "tw",
        "zh-tw": "tw",
        "zh_hant": "tw",
        "en": "en",
        "en_us": "en",
        "en-us": "en",
        "jp": "jp",
        "ja": "jp",
        "ja_jp": "jp",
        "kr": "kr",
        "ko": "kr",
        "ko_kr": "kr",
    }
    norm = mapping.get(raw, "cn")
    return norm if norm in SUPPORTED_LANGS else "cn"


def _hwnd_to_int(hwnd: Any) -> int:
    if isinstance(hwnd, ctypes.c_void_p):
        return int(hwnd.value or 0)
    if isinstance(hwnd, str):
        text = hwnd.strip()
        return int(text, 16) if text.lower().startswith("0x") else int(text)
    return int(hwnd or 0)


@dataclass
class RunConfig:
    """User-configurable parameters for a standalone AutoTowerEX run."""

    preset_code: str = ""
    lang: str = "cn"
    party_index: int = 0
    enable_650_abort: bool = True
    enable_12f_abort: bool = True
    enable_telemetry: bool = False
    controller_type: str = "win32_bg"  # win32_bg | win32_fg | adb | playcover
    hwnd_or_addr: int | str | None = None
    adb_path: str = ""
    playcover_uuid: str = ""
    resume_checkpoint: bool = True
    start_inside_tower: bool = False
    loop_count: int = 1
    god_roll_mode: bool = True
    forbidden_list: str = ""
    harmony_overrides: dict[str, str] = field(default_factory=dict)
    enable_auto_decompose: bool = False
    keep_top_k: int = 5
    enable_auto_favorite: bool = False
    enable_auto_unlock_ordinary: bool = False
    persist_arena_watermark: bool = False
    arena_watermark_path: str = "user_data/arena_watermarks.json"
    record_log_path: str = "logs/auto_tower_ex/爬塔纪录日志.txt"
    min_potential_count: int = 0
    min_record_level: int = 0
    telemetry_endpoint: str | None = None

    def normalized_lang(self) -> str:
        return _normalize_lang(self.lang)

    def platform(self) -> str:
        return "windows" if self.controller_type in ("win32_bg", "win32_fg") else "mobile"

    def to_summary_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["lang"] = self.normalized_lang()
        return data


def build_pipeline_override(config: RunConfig, project_root: Path | None = None) -> dict[str, Any]:
    """Construct the exact MaaFw v2 ``pipeline_override`` matching AutoTowerEX task options."""
    root = find_project_root(project_root)
    lang = config.normalized_lang()
    cfg_dir = root / "files" / "agent" / "agent_config"
    event_file = f"ascension_event_universal650_{lang}.json"
    if not (cfg_dir / event_file).is_file():
        event_file = "ascension_event_universal650_cn.json"

    entry_attach: dict[str, Any] = {
        "preset_share_code": str(config.preset_code or "").strip(),
        "forbidden_potentials": str(config.forbidden_list or "").strip(),
        "harmony_overrides": dict(config.harmony_overrides or {}),
        "event_rules": event_file,
        "lang": lang,
        "reset_state": True,
        "enable_650_abort": bool(config.enable_650_abort),
        "enable_12f_abort": bool(config.enable_12f_abort),
        "enable_checkpoint_resume": bool(config.resume_checkpoint),
        "god_roll_mode": bool(config.god_roll_mode),
        "f12_min_core_grabs": 20,
        "f12_min_coins": 1600,
        "f12_min_core_notes": 60,
        "f12_max_junk_cards": 1,
        "target_party": int(config.party_index),
        "enable_telemetry_upload": bool(config.enable_telemetry),
        "enable_auto_decompose": bool(config.enable_auto_decompose),
        "keep_top_k": max(1, min(15, int(config.keep_top_k))),
        "enable_auto_favorite": bool(config.enable_auto_favorite),
        "enable_auto_unlock_ordinary": bool(config.enable_auto_unlock_ordinary),
        "persist_arena_watermark": bool(config.persist_arena_watermark),
        "arena_watermark_path": str(config.arena_watermark_path or "user_data/arena_watermarks.json"),
        "record_log_path": str(config.record_log_path or "logs/auto_tower_ex/爬塔纪录日志.txt"),
    }
    if config.telemetry_endpoint is not None:
        entry_attach["telemetry_endpoint"] = config.telemetry_endpoint

    loop_attach: dict[str, Any] = {
        "loop_count": max(1, int(config.loop_count)),
    }
    if int(config.min_potential_count) > 0:
        loop_attach["min_potential_count"] = int(config.min_potential_count)
    if int(config.min_record_level) > 0:
        loop_attach["min_record_level"] = int(config.min_record_level)

    override: dict[str, Any] = {
        "星塔_入口_agent": {
            "action": {"type": "Custom", "param": {"custom_action": "u650_prep"}},
            "attach": entry_attach,
        },
        "星塔_编队角色_选择队伍_agent": {
            "action": {"type": "Custom", "param": {"custom_action": "u650_select_party"}},
        },
        "星塔_编队秘纹_agent": {
            "action": {"type": "Custom", "param": {"custom_action": "u650_read_setup_and_start"}},
        },
        "星塔_节点_进入潜能选择_agent": {
            "pre_delay": 0,
            "post_delay": 60,
            "next": [
                "通用650_潜能早退跳出",
                "星塔_节点_选择潜能_agent",
            ],
        },
        "星塔_节点_选择潜能_agent": {
            "recognition": {"param": {"custom_recognition": "u650_choose_potential"}},
            "pre_delay": 0,
            "post_delay": 0,
            "post_wait_freezes": 0,
            "attach": {
                "handler": "json",
                "max_refresh_count": 8,
                "reserved_coin": 0,
            },
        },
        "星塔_节点_选择潜能_拿走_agent": {"pre_delay": 0, "post_delay": 120},
        "星塔_节点_选择潜能_已确认拿走_agent": {"pre_delay": 0, "post_delay": 120},
        "星塔_节点_进行对话选择_agent": {
            "recognition": {"param": {"custom_recognition": "u650_event_recognition"}},
        },
        "星塔_爬塔流程_agent": {
            "next": [
                "[JumpBack]星塔_点击空白处关闭_agent",
                "通用650_检测早退",
                "星塔_节点_进入商店_agent",
                "[JumpBack]星塔_节点_进入潜能选择_agent",
                "[JumpBack]星塔_节点_进入对话_agent",
                "[JumpBack]星塔_节点_进入对话选择_agent",
            ],
        },
        "星塔_点击空白处关闭_agent": {
            "action": {"type": "Custom", "param": {"custom_action": "u650_popup_click"}},
            "post_delay": 450,
        },
        "星塔_节点_商店_商店主流程_agent": {
            "action": {"type": "Custom", "param": {"custom_action": "u650_shop_action"}},
            "next": [
                "通用650_商店早退触发",
                "星塔_节点_商店_离开商店_agent",
                "星塔_节点_商店_离开星塔_agent",
            ],
            "attach": {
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
            },
        },
        "星塔_节点_商店_离开商店_agent": {
            "action": {"type": "Custom", "param": {"custom_action": "u650_leave_shop"}},
        },
        "星塔_记录界面_读取数值_agent": {
            "action": {"type": "Custom", "param": {"custom_action": "u650_record_log"}},
        },
        "星塔_循环用节点_agent": {
            "action": {"type": "Custom", "param": {"custom_action": "u650_loop"}},
            "attach": loop_attach,
            "next": [
                "[JumpBack]星塔_确认_agent",
                "通用_返回主页",
                "星塔_快速战斗按钮_agent",
                "星塔_进入星塔按钮_agent",
                "星塔_属性塔选择_agent",
                "星塔_星塔探索按钮_agent",
                "星塔_出发_agent",
            ],
        },
    }

    if config.start_inside_tower:
        override["星塔_跳过进入星塔流程_agent"] = {"enabled": True}

    return override


class _BridgeTaskerSink(TaskerEventSink):
    def __init__(self, bridge: StateBridge) -> None:
        super().__init__()
        self._bridge = bridge

    def on_tasker_task(
        self,
        tasker: Tasker,
        noti_type: NotificationType,
        detail: TaskerEventSink.TaskerTaskDetail,
    ) -> None:
        self._bridge.on_node_event(
            detail.entry,
            noti_type.name.lower(),
            {"task_id": detail.task_id, "reason": detail.reason},
        )


class _BridgeContextSink(ContextEventSink):
    def __init__(self, bridge: StateBridge) -> None:
        super().__init__()
        self._bridge = bridge

    def on_node_pipeline_node(
        self,
        context: Context,
        noti_type: NotificationType,
        detail: ContextEventSink.NodePipelineNodeDetail,
    ) -> None:
        if noti_type == NotificationType.Starting:
            self._bridge.on_node_event(detail.name, "starting", {"node_id": detail.node_id})

    def on_node_action(
        self,
        context: Context,
        noti_type: NotificationType,
        detail: ContextEventSink.NodeActionDetail,
    ) -> None:
        if noti_type in (NotificationType.Starting, NotificationType.Failed):
            self._bridge.on_node_event(detail.name, f"action_{noti_type.name.lower()}", {"action_id": detail.action_id})


def _discover_known_emulator_adb_paths() -> list[Path]:
    """Locate installed emulator ADB binaries via Windows Registry & PATH (read-only, zero user paths).

    Bridges elevated emulators (e.g. BlueStacks ``HD-Player.exe`` running as Admin) whose
    executable path cannot be queried by a non-elevated ``Toolkit.find_adb_devices()`` scan.
    """
    candidates: list[Path] = []
    seen: set[str] = set()

    def _add(p: Path | str | None) -> None:
        if not p:
            return
        try:
            path_obj = Path(str(p).strip().strip('"'))
            if path_obj.is_file():
                key = str(path_obj.resolve()).lower()
                if key not in seen:
                    seen.add(key)
                    candidates.append(path_obj)
        except Exception:
            pass

    if sys.platform == "win32":
        try:
            import winreg

            reg_specs: tuple[tuple[Any, str, tuple[str, ...], tuple[str, ...]], ...] = (
                (
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SOFTWARE\BlueStacks_nxt",
                    ("InstallDir",),
                    ("HD-Adb.exe",),
                ),
                (
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SOFTWARE\BlueStacks_nxt_cn",
                    ("InstallDir",),
                    ("HD-Adb.exe",),
                ),
                (
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SOFTWARE\BlueStacks_bgp64",
                    ("InstallDir",),
                    ("HD-Adb.exe",),
                ),
                (
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SOFTWARE\leidian\ldplayer9",
                    ("InstallDir",),
                    ("adb.exe",),
                ),
                (
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SOFTWARE\leidian\ldplayer",
                    ("InstallDir",),
                    ("adb.exe",),
                ),
                (
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayer-12.0",
                    ("InstallLocation", "DisplayIcon"),
                    ("shell/adb.exe", "nx_main/adb.exe", "vmonitor/bin/adb_server.exe"),
                ),
                (
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayerGlobal-12.0",
                    ("InstallLocation", "DisplayIcon"),
                    ("shell/adb.exe", "nx_main/adb.exe", "vmonitor/bin/adb_server.exe"),
                ),
            )
            for root_key, subkey, val_names, rel_bins in reg_specs:
                try:
                    with winreg.OpenKey(root_key, subkey) as handle:
                        for vname in val_names:
                            try:
                                raw_val, _ = winreg.QueryValueEx(handle, vname)
                            except OSError:
                                continue
                            if not raw_val:
                                continue
                            base = Path(str(raw_val).strip().strip('"'))
                            if base.is_file():
                                base = base.parent
                            for rel in rel_bins:
                                _add(base / rel)
                                _add(base.parent / rel)
                except OSError:
                    continue
        except Exception:
            pass

    for exe_name in ("HD-Adb", "adb"):
        found = shutil.which(exe_name)
        if found:
            _add(found)

    return candidates


class StandaloneMaaEngine:
    """In-process MaaFramework v6 runtime controller for AutoTowerEX."""

    def __init__(
        self,
        project_root: Path | None = None,
        state_bridge: StateBridge | None = None,
    ) -> None:
        self.project_root = find_project_root(project_root)
        self.resources_root = self.project_root / "resources"
        self.state_bridge = state_bridge or StateBridge()
        self._lock = threading.RLock()
        self._tasker: Tasker | None = None
        self._resource: Resource | None = None
        self._controller: Controller | None = None
        self._worker: threading.Thread | None = None
        self._tasker_sink: _BridgeTaskerSink | None = None
        self._context_sink: _BridgeContextSink | None = None
        self._toolkit_inited = False
        self._last_registered_nodes: dict[str, list[str]] = {"actions": [], "recognitions": []}

    def _ensure_toolkit_init(self) -> None:
        if self._toolkit_inited:
            return
        log_dir = self.project_root / "logs" / "maafw"
        log_dir.mkdir(parents=True, exist_ok=True)
        Toolkit.init_option(log_dir)
        self._toolkit_inited = True

    def discover_windows(
        self,
        *,
        class_regex: str = DEFAULT_WIN32_CLASS_REGEX,
        window_regex: str = DEFAULT_WIN32_WINDOW_REGEX,
    ) -> list[dict[str, Any]]:
        """Discover matching Stella Sora desktop game windows safely via MaaFw Toolkit."""
        self._ensure_toolkit_init()
        try:
            windows = Toolkit.find_desktop_windows() or []
        except Exception:
            return []

        cls_pat = re.compile(class_regex, re.IGNORECASE) if class_regex else None
        win_pat = re.compile(window_regex, re.IGNORECASE) if window_regex else None

        matched: list[dict[str, Any]] = []
        for win in windows:
            cname = str(getattr(win, "class_name", "") or "")
            wname = str(getattr(win, "window_name", "") or "")
            if cls_pat and not cls_pat.search(cname):
                continue
            if win_pat and not win_pat.search(wname):
                continue
            hwnd_int = _hwnd_to_int(getattr(win, "hwnd", 0))
            entry: dict[str, Any] = {
                "hwnd": hwnd_int,
                "class_name": cname,
                "window_name": wname,
            }
            csize = get_win32_client_size(hwnd_int)
            if csize is not None:
                entry["client_width"] = csize[0]
                entry["client_height"] = csize[1]
                entry["aspect"] = inspect_game_aspect_ratio(csize[0], csize[1])
            matched.append(entry)
        return matched

    def inspect_target_window(self, config: RunConfig) -> dict[str, Any] | None:
        """Inspect the active Win32 game window client size & 16:9 aspect status before starting."""
        ctype = str(config.controller_type or "win32_bg").strip().lower()
        if ctype not in ("win32_bg", "win32_fg"):
            return None

        hwnd = _hwnd_to_int(config.hwnd_or_addr) if config.hwnd_or_addr else 0
        win_name = ""
        if hwnd:
            csize = get_win32_client_size(hwnd)
            if csize is None:
                hwnd = 0
        if not hwnd:
            windows = self.discover_windows()
            if not windows:
                return None
            first = windows[0]
            hwnd = int(first["hwnd"])
            win_name = str(first.get("window_name") or "")
            if isinstance(first.get("aspect"), dict):
                return {
                    **first["aspect"],
                    "hwnd": hwnd,
                    "window_name": win_name,
                }

        csize = get_win32_client_size(hwnd)
        if csize is None:
            return None
        info = inspect_game_aspect_ratio(csize[0], csize[1])
        info["hwnd"] = hwnd
        info["window_name"] = win_name
        return info

    def discover_adb_devices(self, *, specified_adb: str | Path | None = None) -> list[dict[str, Any]]:
        """Discover connected ADB emulator/device targets safely via MaaFw Toolkit.

        Falls back to known emulator ADB binaries from the Windows Registry (e.g.
        BlueStacks ``HD-Adb.exe``) when default discovery misses an elevated emulator process.
        """
        self._ensure_toolkit_init()
        raw_devices: list[Any] = []
        if specified_adb is not None:
            try:
                raw_devices.extend(Toolkit.find_adb_devices(specified_adb=str(specified_adb)) or [])
            except Exception:
                pass
        else:
            try:
                raw_devices.extend(Toolkit.find_adb_devices() or [])
            except Exception:
                pass

            seen_bins = {
                str(Path(str(getattr(d, "adb_path", "") or "")).resolve()).lower()
                for d in raw_devices
                if str(getattr(d, "adb_path", "") or "").strip()
            }
            for cand_adb in _discover_known_emulator_adb_paths():
                cand_key = str(cand_adb.resolve()).lower()
                if cand_key in seen_bins:
                    continue
                try:
                    extra = Toolkit.find_adb_devices(specified_adb=str(cand_adb)) or []
                except Exception:
                    extra = []
                if extra:
                    raw_devices.extend(extra)
                    seen_bins.add(cand_key)

        result: list[dict[str, Any]] = []
        seen_addrs: set[str] = set()
        for dev in raw_devices:
            addr = str(getattr(dev, "address", "") or "").strip()
            if addr and addr in seen_addrs:
                continue
            if addr:
                seen_addrs.add(addr)
            result.append(
                {
                    "name": str(getattr(dev, "name", "") or ""),
                    "adb_path": str(getattr(dev, "adb_path", "") or ""),
                    "address": addr,
                    "screencap_methods": int(getattr(dev, "screencap_methods", 0) or 0),
                    "input_methods": int(getattr(dev, "input_methods", 0) or 0),
                    "config": dict(getattr(dev, "config", None) or {}),
                }
            )
        return result

    def build_resource(self, lang: str = "cn", platform: str = "windows") -> Resource:
        """Load pruned base + optional region/platform overlays and register all custom nodes."""
        self._ensure_toolkit_init()
        norm_lang = _normalize_lang(lang)
        bundle_paths: list[Path] = [self.resources_root / "base"]

        if norm_lang != "cn":
            region_dir = self.resources_root / norm_lang
            if region_dir.is_dir():
                bundle_paths.append(region_dir)

        if str(platform or "").lower() == "windows":
            win_dir = self.resources_root / "windows"
            if win_dir.is_dir():
                bundle_paths.append(win_dir)

        for bpath in bundle_paths:
            if not bpath.is_dir():
                raise FileNotFoundError(f"Resource bundle directory not found: {bpath}")

        resource = Resource()
        for bpath in bundle_paths:
            job = resource.post_bundle(bpath).wait()
            if not job.succeeded:
                raise RuntimeError(f"MaaFw failed to load resource bundle: {bpath}")

        self._last_registered_nodes = register_all_custom_nodes(resource, project_root=self.project_root)
        return resource

    def build_controller(self, config: RunConfig) -> Controller:
        """Create the configured Win32, ADB, or PlayCover MaaFw controller."""
        self._ensure_toolkit_init()
        ctype = str(config.controller_type or "win32_bg").strip().lower()

        if ctype in ("win32_bg", "win32_fg"):
            hwnd = _hwnd_to_int(config.hwnd_or_addr) if config.hwnd_or_addr else 0
            if not hwnd:
                windows = self.discover_windows()
                if not windows:
                    raise RuntimeError(
                        "No matching Stella Sora game window found (UnityWndClass / xtlr|星塔旅人|ステラソラ|StellaSora)."
                    )
                hwnd = int(windows[0]["hwnd"])
            kbd = (
                MaaWin32InputMethodEnum.Seize
                if ctype == "win32_fg"
                else MaaWin32InputMethodEnum.SendMessageWithCursorPos
            )
            return Win32Controller(
                hwnd,
                screencap_method=MaaWin32ScreencapMethodEnum.FramePool,
                mouse_method=MaaWin32InputMethodEnum.SendMessageWithCursorPos,
                keyboard_method=kbd,
            )

        if ctype == "adb":
            addr = str(config.hwnd_or_addr or "").strip()
            adb_path = str(config.adb_path or "").strip()
            selected: dict[str, Any] | None = None
            if not addr or not adb_path or addr.isdigit():
                devices = self.discover_adb_devices()
                selected = next((d for d in devices if addr and d["address"] == addr), None)
                if selected is None and (not addr or addr.isdigit()) and devices:
                    selected = devices[0]
                    addr = str(selected["address"])
                if selected is None:
                    raise RuntimeError(
                        "未检测到可用 ADB 模拟器设备。请确认模拟器已开启「Android 调试桥 (ADB)」后刷新设备。"
                    )
                adb_path = adb_path or str(selected["adb_path"])
                addr = addr or str(selected["address"])
            ctrl_kwargs: dict[str, Any] = {}
            if selected is not None:
                if selected.get("screencap_methods"):
                    ctrl_kwargs["screencap_methods"] = int(selected["screencap_methods"])
                if selected.get("input_methods"):
                    ctrl_kwargs["input_methods"] = int(selected["input_methods"])
                if selected.get("config"):
                    ctrl_kwargs["config"] = dict(selected["config"])
            return AdbController(adb_path=adb_path, address=addr, **ctrl_kwargs)

        if ctype == "playcover":
            addr = str(config.hwnd_or_addr or "").strip()
            uuid = str(config.playcover_uuid or "").strip()
            if not addr or not uuid:
                raise RuntimeError("PlayCover controller requires both address and playcover_uuid.")
            return PlayCoverController(address=addr, uuid=uuid)

        raise ValueError(f"Unsupported controller_type: {config.controller_type!r}")

    @property
    def status(self) -> dict[str, Any]:
        snap = self.state_bridge.get_live_snapshot(log_limit=0)
        with self._lock:
            worker_alive = bool(self._worker and self._worker.is_alive())
            tasker_running = bool(self._tasker and self._tasker.running)
        return {
            "running": snap["running"] or worker_alive or tasker_running,
            "stopping": snap["stopping"],
            "phase": snap["phase"],
            "current_node": snap["current_node"],
            "floor": snap["floor"],
            "last_error": snap["last_error"],
        }

    def start(self, config: RunConfig) -> bool:
        """Start an AutoTowerEX run asynchronously on a dedicated worker thread."""
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                raise RuntimeError("AutoTowerEX task is already running.")
            self.state_bridge.attach_logger()
            self.state_bridge.on_run_started(config.to_summary_dict())
            self._worker = threading.Thread(
                target=self._run_worker,
                args=(config,),
                name="AutoTowerEX-Worker",
                daemon=True,
            )
            self._worker.start()
            return True

    def _run_worker(self, config: RunConfig) -> None:
        succeeded = False
        error_msg = ""
        try:
            resource = self.build_resource(lang=config.normalized_lang(), platform=config.platform())
            controller = self.build_controller(config)

            conn_job = controller.post_connection().wait()
            if not conn_job.succeeded:
                raise RuntimeError(f"Failed to connect controller ({config.controller_type}).")

            # Stop early with a clear reason if a connected mobile/emulator screen is not 16:9
            if str(config.controller_type or "").strip().lower() in ("adb", "playcover"):
                rw, rh = 0, 0
                try:
                    rw, rh = controller.resolution
                    if rw <= 0 or rh <= 0:
                        controller.post_screencap().wait()
                        rw, rh = controller.resolution
                except Exception:
                    rw, rh = 0, 0
                if rw > 0 and rh > 0:
                    asp = inspect_game_aspect_ratio(rw, rh)
                    if not asp["ok"]:
                        raise RuntimeError(
                            f"检测到当前设备画面为 {asp['width']}×{asp['height']}（{asp['ratio_label']}），"
                            "非 16:9 比例无法正常运行，请在模拟器设置中调整为 16:9 分辨率（如 1920×1080 或 1280×720）后重试。"
                        )

            tasker = Tasker()
            tasker_sink = _BridgeTaskerSink(self.state_bridge)
            context_sink = _BridgeContextSink(self.state_bridge)
            tasker.add_sink(tasker_sink)
            tasker.add_context_sink(context_sink)

            if not tasker.bind(resource, controller):
                raise RuntimeError("Failed to bind MaaFw Resource and Controller to Tasker.")

            with self._lock:
                self._resource = resource
                self._controller = controller
                self._tasker = tasker
                self._tasker_sink = tasker_sink
                self._context_sink = context_sink

            override = build_pipeline_override(config, project_root=self.project_root)
            job = tasker.post_task(DEFAULT_ENTRY_NODE, override).wait()
            succeeded = bool(job.succeeded)
            if not succeeded and not self.state_bridge.get_live_snapshot(log_limit=0)["stopping"]:
                error_msg = "Tasker finished without success."
        except Exception as exc:
            error_msg = str(exc)
            succeeded = False
        finally:
            with self._lock:
                self._tasker = None
                self._resource = None
                self._controller = None
                self._tasker_sink = None
                self._context_sink = None
            self.state_bridge.on_run_finished(succeeded=succeeded, error=error_msg)

    def stop(self, *, wait_timeout: float = 10.0) -> bool:
        """Gracefully request MaaFw ``Tasker.post_stop()`` and wait for worker exit."""
        self.state_bridge.on_stop_requested()
        with self._lock:
            tasker = self._tasker
            worker = self._worker
        if tasker is not None:
            try:
                tasker.post_stop().wait()
            except Exception:
                pass
        if worker is not None and worker.is_alive() and threading.current_thread() is not worker:
            worker.join(timeout=wait_timeout)
        return True

    def run_self_check(self, *, lang: str = "cn", platform: str = "windows") -> dict[str, Any]:
        """Boot standalone paths, load real MaaFw resources, register nodes, and probe windows."""
        paths = setup_standalone_paths(self.project_root)
        resource = self.build_resource(lang=lang, platform=platform)
        isolation_offenders = verify_isolation()
        windows = self.discover_windows()

        action_list = sorted(resource.custom_action_list)
        reco_list = sorted(resource.custom_recognition_list)
        node_list = list(resource.node_list)

        return {
            "ok": (
                resource.loaded
                and not isolation_offenders
                and DEFAULT_ENTRY_NODE in node_list
                and len(action_list) >= 14
                and len(reco_list) >= 5
            ),
            "maafw_version": Library.version(),
            "lang": _normalize_lang(lang),
            "platform": platform,
            "isolated": len(isolation_offenders) == 0,
            "isolation_offenders": isolation_offenders,
            "resource_loaded": bool(resource.loaded),
            "resource_hash": str(resource.hash or ""),
            "pipeline_node_count": len(node_list),
            "entry_node_present": DEFAULT_ENTRY_NODE in node_list,
            "registered_action_count": len(action_list),
            "registered_recognition_count": len(reco_list),
            "registered_total_custom_nodes": len(action_list) + len(reco_list),
            "registered_actions": action_list,
            "registered_recognitions": reco_list,
            "discovered_windows_count": len(windows),
            "discovered_windows": windows,
            "catalog_exists": (paths["agent_config_dir"] / "tower8_trekker_catalog.json").is_file(),
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AutoTowerEX Standalone MaaFramework v6 Engine")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Run standalone bootstrap, resource load, custom node registration, and window discovery check.",
    )
    parser.add_argument(
        "--lang",
        default="cn",
        choices=SUPPORTED_LANGS,
        help="Resource language overlay to validate during --check.",
    )
    parser.add_argument(
        "--platform",
        default="windows",
        choices=("windows", "mobile"),
        help="Platform overlay to validate during --check.",
    )
    args = parser.parse_args(argv)

    engine = StandaloneMaaEngine()
    if args.check:
        summary = engine.run_self_check(lang=args.lang, platform=args.platform)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if summary["ok"] else 1

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
