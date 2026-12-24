"""Persistent local JSON settings store for AutoTowerEX Studio.

Stores user preferences under ``<project_root>/user_data/settings.json`` using
relative project-root resolution (never hardcoded personal absolute paths) and
atomic temp-file replacement.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from runtime.maa_engine import RunConfig
from sim.data_loader import BENCHMARK_PRESETS


DEFAULT_PRESET_CODE: str = str(BENCHMARK_PRESETS["light_721"]["code"])

DEFAULT_SETTINGS: dict[str, Any] = {
    "theme": "light",
    "preset_code": DEFAULT_PRESET_CODE,
    "forbidden_list": "",
    "lang": "cn",
    "party_index": 4,
    "controller_type": "win32_bg",
    "hwnd_or_addr": "",
    "adb_path": "",
    "playcover_uuid": "",
    "enable_650_abort": True,
    "enable_12f_abort": True,
    "enable_telemetry": False,
    "god_roll_mode": True,
    "loop_count": 5,
    "optional_wallpaper_path": "",
}


def find_app_root(project_root: Path | str | None = None) -> Path:
    """Resolve the AutoTowerEX standalone project root dynamically."""
    if project_root is not None:
        return Path(project_root).resolve()
    return Path(__file__).resolve().parents[1]


class SettingsStore:
    """Typed, atomic JSON settings persistence under ``user_data/settings.json``."""

    def __init__(self, project_root: Path | str | None = None) -> None:
        self.project_root: Path = find_app_root(project_root)
        self.user_data_dir: Path = self.project_root / "user_data"
        self.path: Path = self.user_data_dir / "settings.json"
        self._data: dict[str, Any] = dict(DEFAULT_SETTINGS)
        self.load()

    def load(self) -> dict[str, Any]:
        """Load persisted JSON settings, merging cleanly over ``DEFAULT_SETTINGS``."""
        merged = dict(DEFAULT_SETTINGS)
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    merged.update(raw)
            except Exception:
                pass
        self._data = self._sanitize(merged)
        return dict(self._data)

    @staticmethod
    def _sanitize(raw: dict[str, Any]) -> dict[str, Any]:
        data = dict(DEFAULT_SETTINGS)
        data.update(raw)

        theme = str(data.get("theme") or "light").strip().lower()
        data["theme"] = theme if theme in ("light", "dark") else "light"

        lang = str(data.get("lang") or "cn").strip().lower()
        data["lang"] = lang if lang in ("cn", "tw", "en", "jp", "kr") else "cn"

        try:
            party = int(data.get("party_index", 4))
        except (TypeError, ValueError):
            party = 4
        data["party_index"] = max(1, min(6, party))

        ctype = str(data.get("controller_type") or "win32_bg").strip().lower()
        data["controller_type"] = ctype if ctype in ("win32_bg", "win32_fg", "adb", "playcover") else "win32_bg"

        try:
            loops = int(data.get("loop_count", 5))
        except (TypeError, ValueError):
            loops = 5
        data["loop_count"] = max(1, min(999, loops))

        data["preset_code"] = str(data.get("preset_code") or DEFAULT_PRESET_CODE).strip()
        data["forbidden_list"] = str(data.get("forbidden_list") or "").strip()
        data["hwnd_or_addr"] = str(data.get("hwnd_or_addr") or "").strip()
        data["adb_path"] = str(data.get("adb_path") or "").strip()
        data["playcover_uuid"] = str(data.get("playcover_uuid") or "").strip()
        data["optional_wallpaper_path"] = str(data.get("optional_wallpaper_path") or "").strip()
        data["enable_650_abort"] = bool(data.get("enable_650_abort", True))
        data["enable_12f_abort"] = bool(data.get("enable_12f_abort", True))
        data["enable_telemetry"] = bool(data.get("enable_telemetry", False))
        data["god_roll_mode"] = bool(data.get("god_roll_mode", True))
        return data

    def save(self) -> bool:
        """Persist settings atomically to ``user_data/settings.json``."""
        try:
            self.user_data_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = self.path.with_suffix(".json.tmp")
            payload = json.dumps(self._data, ensure_ascii=False, indent=2)
            tmp_path.write_text(payload, encoding="utf-8")
            os.replace(tmp_path, self.path)
            return True
        except Exception:
            return False

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def set(self, key: str, value: Any, *, auto_save: bool = True) -> None:
        self._data[key] = value
        self._data = self._sanitize(self._data)
        if auto_save:
            self.save()

    def update(self, values: dict[str, Any], *, auto_save: bool = True) -> None:
        self._data.update(values)
        self._data = self._sanitize(self._data)
        if auto_save:
            self.save()

    def to_dict(self) -> dict[str, Any]:
        return dict(self._data)

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.set(key, value, auto_save=True)

    # Convenience typed properties for sibling pages (SimPage, RecordsPage, LaunchPage)
    @property
    def theme(self) -> str:
        return str(self._data["theme"])

    @theme.setter
    def theme(self, value: str) -> None:
        self.set("theme", value)

    @property
    def preset_code(self) -> str:
        return str(self._data["preset_code"])

    @preset_code.setter
    def preset_code(self, value: str) -> None:
        self.set("preset_code", value)

    @property
    def forbidden_list(self) -> str:
        return str(self._data["forbidden_list"])

    @forbidden_list.setter
    def forbidden_list(self, value: str) -> None:
        self.set("forbidden_list", value)

    @property
    def lang(self) -> str:
        return str(self._data["lang"])

    @lang.setter
    def lang(self, value: str) -> None:
        self.set("lang", value)

    @property
    def party_index(self) -> int:
        return int(self._data["party_index"])

    @party_index.setter
    def party_index(self, value: int) -> None:
        self.set("party_index", value)

    @property
    def enable_telemetry(self) -> bool:
        return bool(self._data["enable_telemetry"])

    @enable_telemetry.setter
    def enable_telemetry(self, value: bool) -> None:
        self.set("enable_telemetry", bool(value))

    @property
    def optional_wallpaper_path(self) -> str:
        return str(self._data["optional_wallpaper_path"])

    @optional_wallpaper_path.setter
    def optional_wallpaper_path(self, value: str) -> None:
        self.set("optional_wallpaper_path", value)

    def forbidden_tuple(self) -> tuple[str, ...]:
        raw = str(self._data.get("forbidden_list") or "")
        parts = [p.strip() for p in raw.replace("，", ",").replace("、", ",").split(",")]
        return tuple(p for p in parts if p)

    def resolved_wallpaper_path(self) -> Path | None:
        """Resolve optional wallpaper path (supports relative paths under ``project_root``)."""
        raw = str(self._data.get("optional_wallpaper_path") or "").strip()
        if not raw:
            return None
        p = Path(raw)
        if not p.is_absolute():
            p = (self.project_root / p).resolve()
        return p if p.is_file() else None

    def to_run_config(
        self,
        *,
        resume_checkpoint: bool = False,
        start_inside_tower: bool = False,
    ) -> RunConfig:
        """Build a live :class:`RunConfig` from current persisted user settings."""
        return RunConfig(
            preset_code=str(self._data["preset_code"]),
            lang=str(self._data["lang"]),
            party_index=int(self._data["party_index"]),
            enable_650_abort=bool(self._data["enable_650_abort"]),
            enable_12f_abort=bool(self._data["enable_12f_abort"]),
            enable_telemetry=bool(self._data["enable_telemetry"]),
            controller_type=str(self._data["controller_type"]),
            hwnd_or_addr=str(self._data["hwnd_or_addr"]) or None,
            adb_path=str(self._data["adb_path"]),
            playcover_uuid=str(self._data["playcover_uuid"]),
            resume_checkpoint=bool(resume_checkpoint),
            start_inside_tower=bool(start_inside_tower),
            loop_count=int(self._data["loop_count"]),
            god_roll_mode=bool(self._data["god_roll_mode"]),
            forbidden_list=str(self._data["forbidden_list"]),
        )
