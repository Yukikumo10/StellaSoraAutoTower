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
from sim.adapter import bootstrap_auto_tower_ex
from sim.data_loader import BENCHMARK_PRESETS


DEFAULT_PRESET_CODE: str = str(BENCHMARK_PRESETS["light_721"]["code"])

_DISCS_OVERRIDE_HELPERS: tuple[Any, Any, Any] | None = None


def _get_discs_override_helpers() -> tuple[Any, Any, Any]:
    """Lazily bind the canonical harmony override parser/formatter from ``auto_tower_ex.discs``."""
    global _DISCS_OVERRIDE_HELPERS
    if _DISCS_OVERRIDE_HELPERS is None:
        bootstrap_auto_tower_ex()
        from custom.climb_tower.auto_tower_ex.discs import (
            format_harmony_overrides_text,
            normalize_harmony_key,
            parse_harmony_overrides,
        )

        _DISCS_OVERRIDE_HELPERS = (
            normalize_harmony_key,
            parse_harmony_overrides,
            format_harmony_overrides_text,
        )
    return _DISCS_OVERRIDE_HELPERS


def normalize_harmony_override_key(text: Any) -> str:
    """Normalize a concerto or disc name for case/punctuation-insensitive override lookup."""
    norm_fn, _, _ = _get_discs_override_helpers()
    return str(norm_fn(str(text or "")))


def sanitize_harmony_overrides(raw: Any) -> dict[str, str]:
    """Sanitize manual 3-tier concerto overrides into ``{name: "boost" | "suppress"}``."""
    _, parse_fn, _ = _get_discs_override_helpers()
    return dict(parse_fn(raw))


def format_harmony_overrides(overrides: Any) -> str:
    """Format sanitized concerto overrides as compact user-editable text (``+A, -B``)."""
    _, _, fmt_fn = _get_discs_override_helpers()
    return str(fmt_fn(overrides))


def build_default_saved_presets() -> list[dict[str, Any]]:
    """Return a fresh copy of the starter presets shown on first launch."""
    presets: list[dict[str, Any]] = []
    starter_order = (
        ("light_721", "光 7/2/1"),
        ("water_553", "水 5/5/3"),
        ("dark_5note", "暗 5 音符"),
        ("balanced_444", "火 4/4/4"),
    )
    for key, label in starter_order:
        entry = BENCHMARK_PRESETS.get(key)
        if not entry:
            continue
        forb = ", ".join(entry.get("forbidden") or ())
        presets.append(
            {
                "id": f"preset_{key}",
                "name": label,
                "code": str(entry["code"]),
                "forbidden": forb,
                "party_index": None,
                "harmony_overrides": {},
            }
        )
    return presets


DEFAULT_SETTINGS: dict[str, Any] = {
    "theme": "light",
    "preset_code": DEFAULT_PRESET_CODE,
    "forbidden_list": "",
    "harmony_overrides": {},
    "lang": "cn",
    "party_index": 4,
    "controller_type": "win32_bg",
    "hwnd_or_addr": "",
    "adb_path": "",
    "playcover_uuid": "",
    "enable_650_abort": True,
    "enable_12f_abort": True,
    "enable_auto_decompose": False,
    "keep_top_k": 5,
    "enable_auto_favorite": False,
    "enable_auto_unlock_ordinary": False,
    "enable_telemetry": False,
    "auto_check_update": True,
    "auto_install_update": False,
    "github_token": "",
    "god_roll_mode": True,
    "loop_count": 1,
    "optional_wallpaper_path": "",
    "records_cleared_before": 0.0,
    "saved_presets": build_default_saved_presets(),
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
        merged["saved_presets"] = build_default_saved_presets()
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
    def _sanitize_saved_presets(raw_list: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_list, list):
            return build_default_saved_presets()
        cleaned: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for idx, item in enumerate(raw_list):
            if not isinstance(item, dict):
                continue
            code = str(item.get("code") or "").strip()
            if not code:
                continue
            name = str(item.get("name") or "").strip() or f"预设 {len(cleaned) + 1}"
            pid = str(item.get("id") or f"preset_{idx + 1}").strip()
            if not pid or pid in seen_ids:
                base = pid or "preset"
                n = len(cleaned) + 1
                while f"{base}_{n}" in seen_ids:
                    n += 1
                pid = f"{base}_{n}"
            seen_ids.add(pid)
            forb = str(item.get("forbidden") or "").strip()
            raw_party = item.get("party_index")
            party_val: int | None = None
            if raw_party is not None and str(raw_party).strip() != "":
                try:
                    pv = int(raw_party)
                    if 1 <= pv <= 6:
                        party_val = pv
                except (TypeError, ValueError):
                    party_val = None
            cleaned.append(
                {
                    "id": pid,
                    "name": name[:32],
                    "code": code,
                    "forbidden": forb,
                    "party_index": party_val,
                    "harmony_overrides": sanitize_harmony_overrides(item.get("harmony_overrides")),
                }
            )
        return cleaned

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
            loops = int(data.get("loop_count", 1))
        except (TypeError, ValueError):
            loops = 1
        data["loop_count"] = max(1, min(999, loops))

        data["preset_code"] = str(data.get("preset_code") or DEFAULT_PRESET_CODE).strip()
        data["forbidden_list"] = str(data.get("forbidden_list") or "").strip()
        data["harmony_overrides"] = sanitize_harmony_overrides(data.get("harmony_overrides"))
        data["hwnd_or_addr"] = str(data.get("hwnd_or_addr") or "").strip()
        data["adb_path"] = str(data.get("adb_path") or "").strip()
        data["playcover_uuid"] = str(data.get("playcover_uuid") or "").strip()
        data["optional_wallpaper_path"] = str(data.get("optional_wallpaper_path") or "").strip()
        data["enable_650_abort"] = bool(data.get("enable_650_abort", True))
        data["enable_12f_abort"] = bool(data.get("enable_12f_abort", True))
        data["enable_auto_decompose"] = bool(data.get("enable_auto_decompose", False))
        try:
            top_k = int(data.get("keep_top_k", 5))
        except (TypeError, ValueError):
            top_k = 5
        data["keep_top_k"] = max(2, min(15, top_k))
        data["enable_auto_favorite"] = bool(data.get("enable_auto_favorite", False))
        data["enable_auto_unlock_ordinary"] = bool(data.get("enable_auto_unlock_ordinary", False))
        data["enable_telemetry"] = bool(data.get("enable_telemetry", False))
        data["auto_check_update"] = bool(data.get("auto_check_update", True))
        data["auto_install_update"] = bool(data.get("auto_install_update", False))
        if data["auto_install_update"]:
            data["auto_check_update"] = True
        data["github_token"] = str(data.get("github_token") or "").strip()
        data["god_roll_mode"] = bool(data.get("god_roll_mode", True))
        try:
            cb_val = float(data.get("records_cleared_before", 0.0) or 0.0)
        except (TypeError, ValueError):
            cb_val = 0.0
        data["records_cleared_before"] = max(0.0, cb_val)
        data["saved_presets"] = SettingsStore._sanitize_saved_presets(data.get("saved_presets"))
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
    def harmony_overrides(self) -> dict[str, str]:
        return dict(self._data.get("harmony_overrides") or {})

    @harmony_overrides.setter
    def harmony_overrides(self, value: Any) -> None:
        self.set("harmony_overrides", sanitize_harmony_overrides(value))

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
    def enable_auto_decompose(self) -> bool:
        return bool(self._data.get("enable_auto_decompose", False))

    @enable_auto_decompose.setter
    def enable_auto_decompose(self, value: bool) -> None:
        self.set("enable_auto_decompose", bool(value))

    @property
    def keep_top_k(self) -> int:
        return int(self._data.get("keep_top_k", 5))

    @keep_top_k.setter
    def keep_top_k(self, value: int) -> None:
        self.set("keep_top_k", int(value))

    @property
    def enable_auto_favorite(self) -> bool:
        return bool(self._data.get("enable_auto_favorite", False))

    @enable_auto_favorite.setter
    def enable_auto_favorite(self, value: bool) -> None:
        self.set("enable_auto_favorite", bool(value))

    @property
    def enable_auto_unlock_ordinary(self) -> bool:
        return bool(self._data.get("enable_auto_unlock_ordinary", False))

    @enable_auto_unlock_ordinary.setter
    def enable_auto_unlock_ordinary(self, value: bool) -> None:
        self.set("enable_auto_unlock_ordinary", bool(value))

    @property
    def auto_check_update(self) -> bool:
        return bool(self._data["auto_check_update"])

    @auto_check_update.setter
    def auto_check_update(self, value: bool) -> None:
        if not bool(value):
            self.update({"auto_check_update": False, "auto_install_update": False})
        else:
            self.set("auto_check_update", True)

    @property
    def auto_install_update(self) -> bool:
        return bool(self._data["auto_install_update"])

    @auto_install_update.setter
    def auto_install_update(self, value: bool) -> None:
        if bool(value):
            self.update({"auto_check_update": True, "auto_install_update": True})
        else:
            self.set("auto_install_update", False)

    @property
    def github_token(self) -> str:
        return str(self._data["github_token"])

    @github_token.setter
    def github_token(self, value: str) -> None:
        self.set("github_token", str(value or "").strip())

    @property
    def optional_wallpaper_path(self) -> str:
        return str(self._data["optional_wallpaper_path"])

    @optional_wallpaper_path.setter
    def optional_wallpaper_path(self, value: str) -> None:
        self.set("optional_wallpaper_path", value)

    @property
    def records_cleared_before(self) -> float:
        return float(self._data.get("records_cleared_before", 0.0) or 0.0)

    @records_cleared_before.setter
    def records_cleared_before(self, value: float) -> None:
        self.set("records_cleared_before", max(0.0, float(value or 0.0)))

    @property
    def saved_presets(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._data.get("saved_presets", [])]

    def set_saved_presets(self, items: list[dict[str, Any]], *, auto_save: bool = True) -> list[dict[str, Any]]:
        self.set("saved_presets", list(items), auto_save=auto_save)
        return self.saved_presets

    def add_saved_preset(
        self,
        name: str,
        code: str,
        forbidden: str = "",
        party_index: int | None = None,
        *,
        harmony_overrides: Any = None,
        auto_save: bool = True,
    ) -> dict[str, Any]:
        items = self.saved_presets
        existing_ids = {str(p.get("id") or "") for p in items}
        idx = len(items) + 1
        while f"user_{idx}" in existing_ids:
            idx += 1
        entry: dict[str, Any] = {
            "id": f"user_{idx}",
            "name": str(name or "").strip() or f"预设 {idx}",
            "code": str(code or "").strip(),
            "forbidden": str(forbidden or "").strip(),
            "party_index": party_index,
            "harmony_overrides": sanitize_harmony_overrides(harmony_overrides),
        }
        items.append(entry)
        self.set("saved_presets", items, auto_save=auto_save)
        for saved in self.saved_presets:
            if saved["id"] == entry["id"]:
                return saved
        return entry

    def update_saved_preset(
        self,
        preset_id: str,
        *,
        name: str | None = None,
        code: str | None = None,
        forbidden: str | None = None,
        party_index: Any = ...,
        harmony_overrides: Any = ...,
        auto_save: bool = True,
    ) -> dict[str, Any] | None:
        items = self.saved_presets
        updated_id: str | None = None
        for item in items:
            if item.get("id") == preset_id:
                if name is not None:
                    item["name"] = str(name).strip() or item["name"]
                if code is not None and str(code).strip():
                    item["code"] = str(code).strip()
                if forbidden is not None:
                    item["forbidden"] = str(forbidden).strip()
                if party_index is not ...:
                    item["party_index"] = party_index
                if harmony_overrides is not ...:
                    item["harmony_overrides"] = sanitize_harmony_overrides(harmony_overrides)
                updated_id = str(item["id"])
                break
        if updated_id is None:
            return None
        self.set("saved_presets", items, auto_save=auto_save)
        for saved in self.saved_presets:
            if saved["id"] == updated_id:
                return saved
        return None

    def delete_saved_preset(self, preset_id: str, *, auto_save: bool = True) -> bool:
        items = self.saved_presets
        filtered = [item for item in items if item.get("id") != preset_id]
        if len(filtered) == len(items):
            return False
        self.set("saved_presets", filtered, auto_save=auto_save)
        return True

    def move_saved_preset(self, preset_id: str, delta: int, *, auto_save: bool = True) -> bool:
        items = self.saved_presets
        pos = next((i for i, item in enumerate(items) if item.get("id") == preset_id), -1)
        if pos < 0:
            return False
        new_pos = max(0, min(len(items) - 1, pos + int(delta)))
        if new_pos == pos:
            return False
        entry = items.pop(pos)
        items.insert(new_pos, entry)
        self.set("saved_presets", items, auto_save=auto_save)
        return True

    def reset_saved_presets_to_defaults(self, *, auto_save: bool = True) -> list[dict[str, Any]]:
        defaults = build_default_saved_presets()
        self.set("saved_presets", defaults, auto_save=auto_save)
        return self.saved_presets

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
            harmony_overrides=dict(self._data.get("harmony_overrides") or {}),
            enable_auto_decompose=bool(self._data.get("enable_auto_decompose", False)),
            keep_top_k=int(self._data.get("keep_top_k", 5)),
            enable_auto_favorite=bool(self._data.get("enable_auto_favorite", False)),
            enable_auto_unlock_ordinary=bool(self._data.get("enable_auto_unlock_ordinary", False)),
        )
