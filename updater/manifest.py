"""Update manifest schema, SemVer comparison, SHA-256 helpers, and path safety checks."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from tools.version import APP_NAME, MIN_RUNTIME_VERSION

MANIFEST_SCHEMA_VERSION = 1

PROTECTED_TOP_DIRS: frozenset[str] = frozenset(
    {
        "user_data",
        "logs",
        "python",
        ".venv",
        ".git",
        "dev",
        "dist",
    }
)

_WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SEMVER_RE = re.compile(
    r"^[vV]?(?P<core>\d+(?:\.\d+){1,3})"
    r"(?:-(?P<pre>[0-9A-Za-z][0-9A-Za-z.-]*))?"
    r"(?:\+(?P<build>[0-9A-Za-z.-]+))?$"
)
_PRE_TOKEN_SPLIT_RE = re.compile(r"(\d+)")


def sha256_bytes(data: bytes) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of ``data``."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path | str, chunk_size: int = 65536) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of a file using streaming reads."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _validate_sha256_hex(value: Any, label: str = "sha256") -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a hex string")
    norm = value.strip().lower()
    if not _SHA256_RE.match(norm):
        raise ValueError(f"Invalid {label} digest: {value!r}")
    return norm


def parse_version(version: str) -> tuple[tuple[int, ...], tuple[str, ...]]:
    """Parse a SemVer string into ``(core_tuple, prerelease_identifiers)``.

    Leading ``v``/``V`` and ``+build`` metadata are accepted and ignored for ordering.
    Raises ``ValueError`` for invalid version strings.
    """
    if not isinstance(version, str):
        raise ValueError(f"Version must be a string, got {type(version).__name__}")
    raw = version.strip()
    match = _SEMVER_RE.match(raw)
    if not match:
        raise ValueError(f"Invalid semantic version: {version!r}")

    core_parts = [int(p) for p in match.group("core").split(".")]
    while len(core_parts) < 3:
        core_parts.append(0)
    pre_str = match.group("pre")
    if pre_str is None:
        pre_parts: tuple[str, ...] = ()
    else:
        raw_ids = pre_str.split(".")
        if any(not ident for ident in raw_ids):
            raise ValueError(f"Empty prerelease identifier in version: {version!r}")
        pre_parts = tuple(raw_ids)
    return tuple(core_parts), pre_parts


def _compare_prerelease_id(left: str, right: str) -> int:
    left_is_num = left.isdigit()
    right_is_num = right.isdigit()
    if left_is_num and right_is_num:
        li, ri = int(left), int(right)
        return -1 if li < ri else (1 if li > ri else 0)
    if left_is_num != right_is_num:
        # Per SemVer 2.0.0 §11.4.3: numeric identifiers have lower precedence than non-numeric.
        return -1 if left_is_num else 1

    # Compare non-numeric identifiers with natural numeric sub-token ordering
    # (so "rc2" < "rc10" while keeping "alpha" < "beta" < "rc").
    left_tokens = [tok for tok in _PRE_TOKEN_SPLIT_RE.split(left.lower()) if tok]
    right_tokens = [tok for tok in _PRE_TOKEN_SPLIT_RE.split(right.lower()) if tok]
    for lt, rt in zip(left_tokens, right_tokens):
        if lt.isdigit() and rt.isdigit():
            li, ri = int(lt), int(rt)
            if li != ri:
                return -1 if li < ri else 1
        elif lt != rt:
            return -1 if lt < rt else 1
    if len(left_tokens) != len(right_tokens):
        return -1 if len(left_tokens) < len(right_tokens) else 1
    if left != right:
        return -1 if left < right else 1
    return 0


def compare_versions(a: str, b: str) -> int:
    """Compare two semantic versions ``a`` and ``b``.

    Returns:
      - ``-1`` if ``a < b``
      - ``0`` if ``a == b``
      - ``1`` if ``a > b``

    Handles ``-alpha``, ``-beta``, ``-rc.1`` prereleases per SemVer 2.0.0:
    prerelease versions always sort below the corresponding final release.
    """
    core_a, pre_a = parse_version(a)
    core_b, pre_b = parse_version(b)

    max_len = max(len(core_a), len(core_b))
    padded_a = core_a + (0,) * (max_len - len(core_a))
    padded_b = core_b + (0,) * (max_len - len(core_b))
    if padded_a != padded_b:
        return -1 if padded_a < padded_b else 1

    if not pre_a and not pre_b:
        return 0
    if not pre_a:
        return 1
    if not pre_b:
        return -1

    for ida, idb in zip(pre_a, pre_b):
        cmp_val = _compare_prerelease_id(ida, idb)
        if cmp_val != 0:
            return cmp_val
    if len(pre_a) != len(pre_b):
        return -1 if len(pre_a) < len(pre_b) else 1
    return 0


def validate_safe_relpath(rel_path: str) -> str:
    """Validate and normalize a relative archive/manifest file path.

    Rejects:
      - empty/non-string paths or control/NUL characters
      - absolute POSIX/Windows paths (leading ``/`` or ``\\``, UNC paths)
      - Windows drive letters or colon-bearing paths (e.g. ``C:``, NTFS ADS)
      - parent traversal (``..``) or ambiguous current-dir (``.``) segments
      - backslashes attempting root escape or traversal (e.g. ``\\foo``, ``..\\foo``)
      - Windows reserved device names (``CON``, ``NUL``, ``COM1``, ...)
      - any path targeting protected user/runtime directories (``user_data/``,
        ``logs/``, ``.venv/``, ``.git/``, ``dev/``, ``dist/``)

    Returns a clean normalized POSIX relative path using forward slashes.
    """
    if not isinstance(rel_path, str):
        raise ValueError(f"Path must be a string, got {type(rel_path).__name__}")
    if not rel_path or not rel_path.strip():
        raise ValueError("Path must not be empty")
    if any(ord(ch) < 32 for ch in rel_path):
        raise ValueError(f"Path contains control characters: {rel_path!r}")

    # Reject root-anchored paths, UNC prefixes, drive letters, and colon ADS streams immediately.
    if rel_path.startswith(("/", "\\")):
        raise ValueError(f"Absolute or root-escaped path is forbidden: {rel_path!r}")
    if ":" in rel_path:
        raise ValueError(f"Drive letter or colon path is forbidden: {rel_path!r}")
    if rel_path.endswith(("/", "\\")):
        raise ValueError(f"Directory-style trailing slash path is forbidden: {rel_path!r}")

    # Split on both '/' and '\' so backslash traversal like 'a\..\..\evil' is always caught.
    raw_segments = re.split(r"[/\\]", rel_path)
    clean_segments: list[str] = []
    for seg in raw_segments:
        if seg == "" or seg == "." or seg == "..":
            raise ValueError(f"Unsafe path segment {seg!r} in {rel_path!r}")
        if seg.strip() != seg or seg.endswith("."):
            raise ValueError(f"Ambiguous Windows filename segment {seg!r} in {rel_path!r}")
        base_upper = seg.split(".", 1)[0].upper()
        if base_upper in _WINDOWS_RESERVED_NAMES:
            raise ValueError(f"Reserved Windows device name in path: {rel_path!r}")
        clean_segments.append(seg)

    if not clean_segments:
        raise ValueError(f"Empty path after normalization: {rel_path!r}")

    top_dir = clean_segments[0].lower()
    if top_dir in PROTECTED_TOP_DIRS:
        raise ValueError(
            f"Path targets protected directory '{clean_segments[0]}/': {rel_path!r}"
        )

    return "/".join(clean_segments)


def _validate_asset_filename(filename: Any, label: str = "delta_filename") -> str:
    if not isinstance(filename, str) or not filename.strip():
        raise ValueError(f"{label} must be a non-empty filename")
    safe = validate_safe_relpath(filename.strip())
    if "/" in safe:
        raise ValueError(f"{label} must be a flat filename without subdirectories: {filename!r}")
    if not safe.lower().endswith(".zip"):
        raise ValueError(f"{label} must be a .zip archive: {filename!r}")
    return safe


@dataclass(frozen=True)
class UpdateManifest:
    """Verified delta update manifest describing a release archive and every member hash."""

    schema_version: int
    app_name: str
    version: str
    min_runtime_version: str
    published_at: str
    delta_filename: str
    delta_size: int
    delta_sha256: str
    files: dict[str, str] = field(default_factory=dict)
    removed_files: tuple[str, ...] = ()
    release_notes: str = ""
    portable_filename: str = ""
    portable_sha256: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": self.schema_version,
            "app_name": self.app_name,
            "version": self.version,
            "min_runtime_version": self.min_runtime_version,
            "published_at": self.published_at,
            "delta_filename": self.delta_filename,
            "delta_size": self.delta_size,
            "delta_sha256": self.delta_sha256,
            "file_count": len(self.files),
            "files": dict(sorted(self.files.items())),
            "removed_files": list(self.removed_files),
            "release_notes": self.release_notes,
        }
        if self.portable_filename:
            payload["portable_filename"] = self.portable_filename
        if self.portable_sha256:
            payload["portable_sha256"] = self.portable_sha256
        return payload

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent) + "\n"


def parse_manifest(data: dict[str, Any]) -> UpdateManifest:
    """Parse and strictly validate a raw manifest JSON dictionary."""
    if not isinstance(data, dict):
        raise ValueError("Manifest payload must be a JSON object")

    schema_version = int(data.get("schema_version", MANIFEST_SCHEMA_VERSION))
    if schema_version != MANIFEST_SCHEMA_VERSION:
        raise ValueError(f"Unsupported manifest schema_version: {schema_version}")

    app_name = str(data.get("app_name") or APP_NAME).strip() or APP_NAME

    version = str(data.get("version") or "").strip()
    parse_version(version)

    min_runtime_version = str(data.get("min_runtime_version") or MIN_RUNTIME_VERSION).strip()
    parse_version(min_runtime_version)

    published_at = str(data.get("published_at") or "").strip()
    delta_filename = _validate_asset_filename(data.get("delta_filename"), "delta_filename")

    delta_size_raw = data.get("delta_size", 0)
    if not isinstance(delta_size_raw, int) or isinstance(delta_size_raw, bool) or delta_size_raw < 0:
        raise ValueError(f"delta_size must be a non-negative integer, got {delta_size_raw!r}")

    delta_sha256 = _validate_sha256_hex(data.get("delta_sha256"), "delta_sha256")

    raw_files = data.get("files")
    if not isinstance(raw_files, dict) or not raw_files:
        raise ValueError("Manifest 'files' must be a non-empty mapping of relpath -> sha256")

    validated_files: dict[str, str] = {}
    for raw_rel, raw_hash in raw_files.items():
        safe_rel = validate_safe_relpath(raw_rel)
        if safe_rel in validated_files:
            raise ValueError(f"Duplicate normalized path in manifest files: {safe_rel!r}")
        validated_files[safe_rel] = _validate_sha256_hex(raw_hash, f"files[{safe_rel}]")

    raw_removed = data.get("removed_files") or []
    if not isinstance(raw_removed, list):
        raise ValueError("Manifest 'removed_files' must be a list")
    validated_removed: list[str] = []
    seen_removed: set[str] = set()
    for raw_rel in raw_removed:
        safe_rel = validate_safe_relpath(raw_rel)
        if safe_rel not in seen_removed:
            seen_removed.add(safe_rel)
            validated_removed.append(safe_rel)

    release_notes = str(data.get("release_notes") or "")

    portable_filename = ""
    if data.get("portable_filename"):
        portable_filename = _validate_asset_filename(data["portable_filename"], "portable_filename")
    portable_sha256 = ""
    if data.get("portable_sha256"):
        portable_sha256 = _validate_sha256_hex(data["portable_sha256"], "portable_sha256")

    return UpdateManifest(
        schema_version=schema_version,
        app_name=app_name,
        version=version,
        min_runtime_version=min_runtime_version,
        published_at=published_at,
        delta_filename=delta_filename,
        delta_size=delta_size_raw,
        delta_sha256=delta_sha256,
        files=validated_files,
        removed_files=tuple(validated_removed),
        release_notes=release_notes,
        portable_filename=portable_filename,
        portable_sha256=portable_sha256,
    )


def build_manifest(
    *,
    version: str,
    delta_filename: str,
    files: dict[str, str],
    delta_zip_path: Path | str | None = None,
    delta_size: int | None = None,
    delta_sha256: str | None = None,
    min_runtime_version: str = MIN_RUNTIME_VERSION,
    removed_files: Iterable[str] = (),
    release_notes: str = "",
    published_at: str | None = None,
    app_name: str = APP_NAME,
    portable_filename: str = "",
    portable_sha256: str = "",
) -> UpdateManifest:
    """Build and validate an ``UpdateManifest`` from a delta archive and file hash map."""
    if delta_zip_path is not None:
        zpath = Path(delta_zip_path)
        if not zpath.is_file():
            raise FileNotFoundError(f"Delta archive not found: {zpath}")
        computed_size = zpath.stat().st_size
        computed_sha = sha256_file(zpath)
        delta_size = computed_size if delta_size is None else delta_size
        delta_sha256 = computed_sha if delta_sha256 is None else delta_sha256

    if delta_size is None or delta_sha256 is None:
        raise ValueError("Provide either delta_zip_path or both delta_size and delta_sha256")

    timestamp = (
        published_at
        if published_at is not None
        else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )

    payload: dict[str, Any] = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "app_name": app_name,
        "version": version,
        "min_runtime_version": min_runtime_version,
        "published_at": timestamp,
        "delta_filename": delta_filename,
        "delta_size": int(delta_size),
        "delta_sha256": delta_sha256,
        "files": dict(files),
        "removed_files": list(removed_files),
        "release_notes": release_notes,
    }
    if portable_filename:
        payload["portable_filename"] = portable_filename
    if portable_sha256:
        payload["portable_sha256"] = portable_sha256
    return parse_manifest(payload)
