"""Canonical version metadata and update mirror configuration for AutoTowerEX Studio."""

from __future__ import annotations

import os
from typing import Iterable

APP_NAME = "AutoTowerEX Studio"
APP_VERSION = "2.0.0"
MIN_RUNTIME_VERSION = "2.0.0"
GITHUB_REPO = "Yukikumo10/StellaSoraAutoTower"
GITHUB_API_LATEST_RELEASE_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"

ENV_UPDATE_MIRROR = "AUTOTOWER_UPDATE_MIRROR"

DEFAULT_UPDATE_MIRRORS: list[str] = [
    f"https://github.com/{GITHUB_REPO}/releases/latest/download/{{filename}}",
    f"https://ghfast.top/https://github.com/{GITHUB_REPO}/releases/latest/download/{{filename}}",
]

VERSION_MARKER_RELPATH = "user_data/.installed_version.json"


def _normalize_mirror_template(raw: str) -> str:
    url = raw.strip()
    if not url:
        return ""
    if "{filename}" in url:
        return url
    return f"{url.rstrip('/')}/{{filename}}"


def get_update_mirrors(override_mirrors: Iterable[str] | None = None) -> list[str]:
    """Resolve the ordered mirror template list.

    Priority:
      1. Explicit ``override_mirrors`` passed by caller (if not ``None``).
      2. ``AUTOTOWER_UPDATE_MIRROR`` environment variable (supports comma- or
         semicolon-separated templates/base URLs for local or custom testing).
      3. Built-in ``DEFAULT_UPDATE_MIRRORS`` fallback chain.
    """
    if override_mirrors is not None:
        resolved = [_normalize_mirror_template(item) for item in override_mirrors]
        return [m for m in resolved if m]

    env_raw = os.environ.get(ENV_UPDATE_MIRROR, "").strip()
    if env_raw:
        parts = [p for chunk in env_raw.split(";") for p in chunk.split(",")]
        resolved = [_normalize_mirror_template(p) for p in parts]
        filtered = [m for m in resolved if m]
        if filtered:
            return filtered

    return list(DEFAULT_UPDATE_MIRRORS)


def format_mirror_url(template: str, filename: str) -> str:
    """Format a mirror template with a release asset filename."""
    clean_name = filename.strip().lstrip("/")
    if not clean_name or "/" in clean_name or "\\" in clean_name or ".." in clean_name:
        raise ValueError(f"Unsafe release asset filename: {filename!r}")
    normalized = _normalize_mirror_template(template)
    if not normalized:
        raise ValueError("Mirror URL template must not be empty")
    return normalized.replace("{filename}", clean_name)
