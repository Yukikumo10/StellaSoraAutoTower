"""Independent, domestic-friendly delta auto-updater client with atomic rollback."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import stat
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from tools.version import (
    APP_NAME,
    APP_VERSION,
    GITHUB_API_LATEST_RELEASE_URL,
    VERSION_MARKER_RELPATH,
    format_mirror_url,
    get_update_mirrors,
)
from updater.manifest import (
    UpdateManifest,
    compare_versions,
    parse_manifest,
    sha256_file,
    validate_safe_relpath,
)

ProgressCallback = Callable[[int, int, str], None]

MANIFEST_FILENAME = "manifest.json"
MAX_MANIFEST_BYTES = 4 * 1024 * 1024  # 4 MiB
MAX_DELTA_UNCOMPRESSED_BYTES = 128 * 1024 * 1024  # 128 MiB zip-bomb guard
DOWNLOAD_CHUNK_BYTES = 32 * 1024

_GITHUB_AUTH_HOSTS: frozenset[str] = frozenset(
    {
        "github.com",
        "api.github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "uploads.github.com",
    }
)


def is_github_auth_host(url: str) -> bool:
    """Return True only for official GitHub hosts permitted to receive a Bearer token."""
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return host in _GITHUB_AUTH_HOSTS


@dataclass
class UpdateCheckResult:
    """Result returned by ``UpdateManager.check_for_updates``."""

    ok: bool
    current_version: str
    remote_version: str = ""
    update_available: bool = False
    compatible: bool = True
    requires_full_runtime: bool = False
    manifest: UpdateManifest | None = None
    active_mirror: str = ""
    delta_size: int = 0
    release_notes: str = ""
    error: str = ""
    tried_mirrors: list[str] = field(default_factory=list)


@dataclass
class UpdateApplyResult:
    """Result returned by ``UpdateManager.download_and_apply_delta``."""

    ok: bool
    previous_version: str
    new_version: str
    applied_files: list[str] = field(default_factory=list)
    removed_files: list[str] = field(default_factory=list)
    rolled_back: bool = False
    active_mirror: str = ""
    delta_sha256: str = ""
    error: str = ""
    needs_restart: bool = False


@dataclass
class CatalogUpdateResult:
    """Result returned by ``UpdateManager.update_catalog_only``."""

    ok: bool
    message: str = ""
    total_trekkers: int = 0
    total_discs: int = 0
    added_trekkers: list[str] = field(default_factory=list)
    added_discs: int = 0
    error: str = ""


def _build_url_opener(url: str) -> urllib.request.OpenerDirector:
    """Build a URL opener that respects system proxies externally but bypasses loopback."""
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if host in ("127.0.0.1", "localhost", "::1"):
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(urllib.request.ProxyHandler())


def _safe_emit_progress(
    progress_cb: ProgressCallback | None,
    done_bytes: int,
    total_bytes: int,
    status_msg: str,
) -> None:
    if progress_cb is None:
        return
    try:
        progress_cb(int(done_bytes), int(total_bytes), str(status_msg))
    except Exception:
        # Never allow UI callback exceptions to abort or corrupt update state.
        pass


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    return stat.S_ISLNK(mode)


def _remove_tree_quiet(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.upd_tmp")
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def _atomic_copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dst.with_name(f".{dst.name}.upd_tmp")
    try:
        shutil.copy2(src, tmp_path)
        os.replace(tmp_path, dst)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


class UpdateManager:
    """Independent delta auto-updater with SHA-256 verification and automatic rollback."""

    def __init__(
        self,
        app_root: Path | str,
        current_version: str = APP_VERSION,
        mirrors: list[str] | None = None,
        runtime_version: str | None = None,
        github_token: str = "",
        github_api_url: str | None = None,
    ) -> None:
        self.app_root = Path(app_root).resolve()
        self.current_version = str(current_version).strip() or APP_VERSION
        self.runtime_version = (
            str(runtime_version).strip() if runtime_version is not None else self.current_version
        )
        self._explicit_mirrors = mirrors is not None
        self.mirrors = get_update_mirrors(mirrors)
        self.github_token = str(github_token or "").strip()
        self.github_api_url = (
            str(github_api_url).strip() if github_api_url is not None else GITHUB_API_LATEST_RELEASE_URL
        )
        self._github_asset_urls: dict[str, str] = {}
        self._user_agent = f"SuperVita-Updater/{self.current_version}"

    def set_github_token(self, token: str) -> None:
        """Update the optional GitHub Personal Access Token used for GitHub hosts."""
        self.github_token = str(token or "").strip()

    def build_request_headers(
        self,
        url: str,
        *,
        accept: str = "application/json, application/octet-stream, */*",
    ) -> dict[str, str]:
        """Build HTTP headers, attaching Bearer auth ONLY to official GitHub hosts."""
        headers: dict[str, str] = {
            "User-Agent": self._user_agent,
            "Accept": accept,
        }
        token = self.github_token.strip()
        if token and is_github_auth_host(url):
            headers["Authorization"] = f"Bearer {token}"
            host = (urllib.parse.urlparse(url).hostname or "").lower()
            if host == "api.github.com":
                headers["X-GitHub-Api-Version"] = "2022-11-28"
        return headers

    def _should_use_github_api(self) -> bool:
        if not self.github_token.strip() or not self.github_api_url:
            return False
        if self._explicit_mirrors:
            return any(is_github_auth_host(m) for m in self.mirrors)
        return True

    def _fetch_github_release_assets(self, *, timeout: float) -> dict[str, str]:
        raw = self._download_bytes_from_url(
            self.github_api_url,
            timeout=timeout,
            max_bytes=MAX_MANIFEST_BYTES,
            accept="application/vnd.github+json",
        )
        payload = json.loads(raw.decode("utf-8"))
        assets: dict[str, str] = {}
        for item in payload.get("assets") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            api_url = str(item.get("url") or "").strip()
            browser_url = str(item.get("browser_download_url") or "").strip()
            if name and (api_url or browser_url):
                assets[name] = api_url or browser_url
        return assets

    @property
    def stage_dir(self) -> Path:
        return self.app_root / "user_data" / ".update_stage"

    @property
    def backup_dir(self) -> Path:
        return self.app_root / "user_data" / ".update_backup"

    @property
    def version_marker_path(self) -> Path:
        return self.app_root / VERSION_MARKER_RELPATH

    def get_mirrors(self) -> list[str]:
        """Return a copy of the configured mirror fallback chain."""
        return list(self.mirrors)

    def read_version_marker(self) -> dict[str, Any] | None:
        """Read the persisted version marker JSON if present and valid."""
        path = self.version_marker_path
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _download_bytes_from_url(
        self,
        url: str,
        *,
        timeout: float,
        max_bytes: int,
        accept: str = "application/json, application/octet-stream, */*",
    ) -> bytes:
        opener = _build_url_opener(url)
        req = urllib.request.Request(
            url,
            headers=self.build_request_headers(url, accept=accept),
        )
        chunks: list[bytes] = []
        total = 0
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if status and int(status) >= 400:
                raise RuntimeError(f"HTTP {status}")
            while True:
                buf = resp.read(DOWNLOAD_CHUNK_BYTES)
                if not buf:
                    break
                total += len(buf)
                if total > max_bytes:
                    raise RuntimeError(f"Response exceeds size limit ({max_bytes} bytes)")
                chunks.append(buf)
        return b"".join(chunks)

    def _download_file_from_url(
        self,
        url: str,
        dest_path: Path,
        *,
        timeout: float,
        expected_size: int = 0,
        progress_cb: ProgressCallback | None = None,
        status_prefix: str = "正在下载增量更新包",
        accept: str = "application/zip, application/octet-stream, */*",
    ) -> int:
        opener = _build_url_opener(url)
        req = urllib.request.Request(
            url,
            headers=self.build_request_headers(url, accept=accept),
        )
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        done = 0
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if status and int(status) >= 400:
                raise RuntimeError(f"HTTP {status}")
            header_len = resp.headers.get("Content-Length")
            total = int(header_len) if header_len and header_len.isdigit() else int(expected_size)
            _safe_emit_progress(progress_cb, 0, total, f"{status_prefix}...")
            with dest_path.open("wb") as out_fh:
                while True:
                    chunk = resp.read(DOWNLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    out_fh.write(chunk)
                    done += len(chunk)
                    _safe_emit_progress(
                        progress_cb,
                        done,
                        max(total, done),
                        f"{status_prefix} ({done / 1024:.1f} KB)",
                    )
        return done

    def check_for_updates(self, timeout: float = 8.0) -> UpdateCheckResult:
        """Fetch ``manifest.json`` from GitHub (with optional Token API) and fallback mirrors."""
        tried: list[str] = []
        errors: list[str] = []

        if not self.mirrors and not self._should_use_github_api():
            return UpdateCheckResult(
                ok=False,
                current_version=self.current_version,
                error="未配置任何更新源地址",
            )

        self._github_asset_urls = {}

        # Optional authenticated GitHub Releases API lookup (MFAA-style Token support)
        if self._should_use_github_api():
            tried.append(self.github_api_url)
            try:
                assets = self._fetch_github_release_assets(timeout=timeout)
                self._github_asset_urls = assets
                manifest_asset_url = assets.get(MANIFEST_FILENAME)
                if not manifest_asset_url:
                    raise RuntimeError(f"Latest GitHub Release missing asset {MANIFEST_FILENAME!r}")
                raw_bytes = self._download_bytes_from_url(
                    manifest_asset_url,
                    timeout=timeout,
                    max_bytes=MAX_MANIFEST_BYTES,
                    accept="application/octet-stream",
                )
                raw_json = json.loads(raw_bytes.decode("utf-8"))
                manifest = parse_manifest(raw_json)
                is_newer = compare_versions(manifest.version, self.current_version) > 0
                compatible = compare_versions(self.runtime_version, manifest.min_runtime_version) >= 0
                return UpdateCheckResult(
                    ok=True,
                    current_version=self.current_version,
                    remote_version=manifest.version,
                    update_available=is_newer,
                    compatible=compatible,
                    requires_full_runtime=is_newer and not compatible,
                    manifest=manifest,
                    active_mirror=manifest_asset_url,
                    delta_size=manifest.delta_size,
                    release_notes=manifest.release_notes,
                    tried_mirrors=tried,
                )
            except Exception as exc:
                errors.append(f"{self.github_api_url}: {exc}")

        for template in self.mirrors:
            url = format_mirror_url(template, MANIFEST_FILENAME)
            tried.append(url)
            try:
                raw_bytes = self._download_bytes_from_url(
                    url,
                    timeout=timeout,
                    max_bytes=MAX_MANIFEST_BYTES,
                )
                raw_json = json.loads(raw_bytes.decode("utf-8"))
                manifest = parse_manifest(raw_json)
            except Exception as exc:
                errors.append(f"{url}: {exc}")
                continue

            is_newer = compare_versions(manifest.version, self.current_version) > 0
            compatible = compare_versions(self.runtime_version, manifest.min_runtime_version) >= 0
            requires_full = is_newer and not compatible

            return UpdateCheckResult(
                ok=True,
                current_version=self.current_version,
                remote_version=manifest.version,
                update_available=is_newer,
                compatible=compatible,
                requires_full_runtime=requires_full,
                manifest=manifest,
                active_mirror=url,
                delta_size=manifest.delta_size,
                release_notes=manifest.release_notes,
                tried_mirrors=tried,
            )

        return UpdateCheckResult(
            ok=False,
            current_version=self.current_version,
            error="所有镜像均拉取失败: " + " | ".join(errors),
            tried_mirrors=tried,
        )

    def _ensure_within_root(self, candidate: Path, root: Path) -> Path:
        resolved_root = root.resolve()
        resolved_candidate = candidate.resolve()
        if not resolved_candidate.is_relative_to(resolved_root):
            raise ValueError(f"Path escapes target root: {candidate}")
        return resolved_candidate

    def _validate_and_extract_zip(
        self,
        zip_path: Path,
        extract_root: Path,
        manifest: UpdateManifest,
        progress_cb: ProgressCallback | None = None,
    ) -> dict[str, Path]:
        """Validate every ZIP member for Zip Slip/protected dirs, extract to staging, and verify SHA-256."""
        staged_files: dict[str, Path] = {}
        seen_members: set[str] = set()
        total_uncompressed = 0

        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()
            # Pass 1: validate EVERY archive entry before extracting a single file.
            file_entries: list[tuple[zipfile.ZipInfo, str]] = []
            for info in infos:
                if _is_zip_symlink(info):
                    raise ValueError(f"Refusing symlink entry in update archive: {info.filename!r}")
                if info.is_dir():
                    stripped_dir = info.filename.rstrip("/\\")
                    if stripped_dir:
                        validate_safe_relpath(stripped_dir)
                    continue

                safe_rel = validate_safe_relpath(info.filename)
                if safe_rel in seen_members:
                    raise ValueError(f"Duplicate archive entry detected: {safe_rel!r}")
                if safe_rel not in manifest.files:
                    raise ValueError(
                        f"Archive contains undeclared file not listed in manifest: {safe_rel!r}"
                    )
                total_uncompressed += max(0, int(info.file_size))
                if total_uncompressed > MAX_DELTA_UNCOMPRESSED_BYTES:
                    raise ValueError("Update archive exceeds maximum safe uncompressed size limit")
                seen_members.add(safe_rel)
                file_entries.append((info, safe_rel))

            missing = sorted(set(manifest.files.keys()) - seen_members)
            if missing:
                raise ValueError(f"Archive is missing manifest files: {', '.join(missing[:5])}")

            # Pass 2: stream-extract validated members into stage dir & verify per-file SHA-256.
            extract_root.mkdir(parents=True, exist_ok=True)
            total_files = len(file_entries)
            for idx, (info, safe_rel) in enumerate(file_entries, start=1):
                dst_path = extract_root / Path(*safe_rel.split("/"))
                self._ensure_within_root(dst_path, extract_root)
                dst_path.parent.mkdir(parents=True, exist_ok=True)

                with zf.open(info, "r") as src_fh, dst_path.open("wb") as dst_fh:
                    shutil.copyfileobj(src_fh, dst_fh, length=DOWNLOAD_CHUNK_BYTES)

                actual_sha = sha256_file(dst_path)
                expected_sha = manifest.files[safe_rel]
                if actual_sha != expected_sha:
                    raise ValueError(
                        f"SHA-256 mismatch for extracted file {safe_rel!r}: "
                        f"expected {expected_sha}, got {actual_sha}"
                    )
                staged_files[safe_rel] = dst_path
                if idx == total_files or idx % 10 == 0:
                    _safe_emit_progress(
                        progress_cb,
                        idx,
                        total_files,
                        f"校验更新文件 ({idx}/{total_files})",
                    )

        return staged_files

    def _install_staged_file(self, staged_path: Path, target_path: Path, rel_path: str) -> None:
        """Atomically copy one verified staged file into ``app_root``."""
        _atomic_copy_file(staged_path, target_path)

    def _write_version_marker(self, manifest: UpdateManifest, active_mirror: str) -> None:
        payload = {
            "app_name": manifest.app_name or APP_NAME,
            "version": manifest.version,
            "min_runtime_version": manifest.min_runtime_version,
            "applied_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "delta_filename": manifest.delta_filename,
            "delta_sha256": manifest.delta_sha256,
            "active_mirror": active_mirror,
            "file_count": len(manifest.files),
        }
        raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        _atomic_write_bytes(self.version_marker_path, raw)

    def download_and_apply_delta(
        self,
        manifest: UpdateManifest,
        progress_cb: ProgressCallback | None = None,
        timeout: float = 25.0,
    ) -> UpdateApplyResult:
        """Download, verify, stage, backup, and atomically apply a delta update with rollback."""
        prev_version = self.current_version

        if compare_versions(self.runtime_version, manifest.min_runtime_version) < 0:
            return UpdateApplyResult(
                ok=False,
                previous_version=prev_version,
                new_version=prev_version,
                error=(
                    f"当前运行环境版本 {self.runtime_version} 低于此增量包要求的最低版本 "
                    f"{manifest.min_runtime_version}，请重新下载完整便携版。"
                ),
            )

        # Re-validate manifest paths defensively in case caller constructed UpdateManifest directly.
        try:
            validated_manifest = parse_manifest(manifest.to_dict())
        except Exception as exc:
            return UpdateApplyResult(
                ok=False,
                previous_version=prev_version,
                new_version=prev_version,
                error=f"更新清单校验失败: {exc}",
            )

        if not self.mirrors:
            return UpdateApplyResult(
                ok=False,
                previous_version=prev_version,
                new_version=prev_version,
                error="未配置任何更新镜像地址",
            )

        stage_dir = self.stage_dir
        backup_dir = self.backup_dir
        _remove_tree_quiet(stage_dir)
        _remove_tree_quiet(backup_dir)
        stage_dir.mkdir(parents=True, exist_ok=True)

        zip_path = stage_dir / validated_manifest.delta_filename
        active_mirror = ""
        download_errors: list[str] = []

        # Step 1 & 2: Download via GitHub API asset (if authenticated) or mirror chain,
        # then verify full ZIP SHA-256 BEFORE extracting a single byte!
        download_candidates: list[tuple[str, str]] = []
        api_asset_url = self._github_asset_urls.get(validated_manifest.delta_filename)
        if api_asset_url and self.github_token.strip():
            download_candidates.append((api_asset_url, "application/octet-stream"))
        for template in self.mirrors:
            download_candidates.append(
                (
                    format_mirror_url(template, validated_manifest.delta_filename),
                    "application/zip, application/octet-stream, */*",
                )
            )

        try:
            for url, accept_hdr in download_candidates:
                try:
                    if zip_path.exists():
                        zip_path.unlink()
                    self._download_file_from_url(
                        url,
                        zip_path,
                        timeout=timeout,
                        expected_size=validated_manifest.delta_size,
                        progress_cb=progress_cb,
                        accept=accept_hdr,
                    )
                    _safe_emit_progress(progress_cb, 1, 1, "正在校验压缩包 SHA-256...")
                    actual_zip_sha = sha256_file(zip_path)
                    if actual_zip_sha != validated_manifest.delta_sha256:
                        raise ValueError(
                            f"压缩包 SHA-256 校验失败: 预期 {validated_manifest.delta_sha256}, "
                            f"实际 {actual_zip_sha}"
                        )
                    active_mirror = url
                    break
                except Exception as exc:
                    download_errors.append(f"{url}: {exc}")
                    if zip_path.exists():
                        try:
                            zip_path.unlink()
                        except OSError:
                            pass
                    continue

            if not active_mirror:
                _remove_tree_quiet(stage_dir)
                _remove_tree_quiet(backup_dir)
                return UpdateApplyResult(
                    ok=False,
                    previous_version=prev_version,
                    new_version=prev_version,
                    error="增量包下载或 SHA-256 校验失败: " + " | ".join(download_errors),
                )

            # Step 3 & 4: Validate EVERY member (Zip Slip + protected dirs) and extract to staging + verify SHA-256.
            extract_root = stage_dir / "extracted"
            staged_files = self._validate_and_extract_zip(
                zip_path,
                extract_root,
                validated_manifest,
                progress_cb=progress_cb,
            )
        except Exception as exc:
            _remove_tree_quiet(stage_dir)
            _remove_tree_quiet(backup_dir)
            return UpdateApplyResult(
                ok=False,
                previous_version=prev_version,
                new_version=prev_version,
                active_mirror=active_mirror,
                error=str(exc),
            )

        # Step 5: Backup existing targets, apply atomically, remove deprecated files, verify post-copy, write marker.
        backed_up: list[tuple[str, Path]] = []
        newly_created: list[str] = []
        applied_files: list[str] = []
        removed_files: list[str] = []

        prev_marker_existed = self.version_marker_path.is_file()
        prev_marker_bytes = self.version_marker_path.read_bytes() if prev_marker_existed else None

        try:
            backup_dir.mkdir(parents=True, exist_ok=True)

            target_map: dict[str, Path] = {}
            for safe_rel in sorted(staged_files.keys()):
                target_path = self.app_root / Path(*safe_rel.split("/"))
                self._ensure_within_root(target_path, self.app_root)
                target_map[safe_rel] = target_path

            delete_map: dict[str, Path] = {}
            for safe_rel in validated_manifest.removed_files:
                if safe_rel in target_map:
                    continue
                target_path = self.app_root / Path(*safe_rel.split("/"))
                self._ensure_within_root(target_path, self.app_root)
                delete_map[safe_rel] = target_path

            # Backup all existing files that will be overwritten or removed.
            _safe_emit_progress(progress_cb, 0, len(target_map), "正在备份现有程序文件...")
            all_touched = list(target_map.items()) + list(delete_map.items())
            for safe_rel, target_path in all_touched:
                if target_path.exists():
                    if target_path.is_dir():
                        raise IsADirectoryError(f"Target path is a directory, not a file: {safe_rel}")
                    bkp_path = backup_dir / Path(*safe_rel.split("/"))
                    self._ensure_within_root(bkp_path, backup_dir)
                    bkp_path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(target_path, bkp_path)
                    backed_up.append((safe_rel, bkp_path))
                elif safe_rel in target_map:
                    newly_created.append(safe_rel)

            # Apply all staged files atomically.
            total_apply = len(target_map)
            for idx, (safe_rel, target_path) in enumerate(target_map.items(), start=1):
                self._install_staged_file(staged_files[safe_rel], target_path, safe_rel)
                applied_files.append(safe_rel)
                if idx == total_apply or idx % 10 == 0:
                    _safe_emit_progress(
                        progress_cb,
                        idx,
                        total_apply,
                        f"正在应用更新 ({idx}/{total_apply})",
                    )

            # Delete safe removed_files.
            for safe_rel, target_path in delete_map.items():
                if target_path.exists():
                    target_path.unlink()
                    removed_files.append(safe_rel)

            # Post-copy verification of every applied file.
            _safe_emit_progress(progress_cb, 0, total_apply, "正在复核已写入文件的完整性...")
            for safe_rel, target_path in target_map.items():
                if not target_path.is_file():
                    raise RuntimeError(f"Post-copy verification failed: missing {safe_rel}")
                post_sha = sha256_file(target_path)
                expected_sha = validated_manifest.files[safe_rel]
                if post_sha != expected_sha:
                    raise RuntimeError(
                        f"Post-copy SHA-256 mismatch for {safe_rel}: "
                        f"expected {expected_sha}, got {post_sha}"
                    )

            self._write_version_marker(validated_manifest, active_mirror)
            self.current_version = validated_manifest.version
            _safe_emit_progress(
                progress_cb,
                total_apply,
                total_apply,
                f"热更新完成：v{prev_version} -> v{validated_manifest.version}",
            )
            return UpdateApplyResult(
                ok=True,
                previous_version=prev_version,
                new_version=validated_manifest.version,
                applied_files=applied_files,
                removed_files=removed_files,
                rolled_back=False,
                active_mirror=active_mirror,
                delta_sha256=validated_manifest.delta_sha256,
                needs_restart=True,
            )

        except Exception as exc:
            # Step 6: Automatic rollback from backup_dir + cleanup of newly created files.
            rollback_errors: list[str] = []
            for safe_rel, bkp_path in backed_up:
                try:
                    restore_dst = self.app_root / Path(*safe_rel.split("/"))
                    self._ensure_within_root(restore_dst, self.app_root)
                    _atomic_copy_file(bkp_path, restore_dst)
                except Exception as rb_exc:
                    rollback_errors.append(f"restore {safe_rel}: {rb_exc}")

            for safe_rel in newly_created:
                try:
                    created_path = self.app_root / Path(*safe_rel.split("/"))
                    self._ensure_within_root(created_path, self.app_root)
                    if created_path.is_file():
                        created_path.unlink()
                    # Prune empty parent directories up to app_root (never touching protected dirs).
                    parent = created_path.parent
                    while parent != self.app_root and parent.is_relative_to(self.app_root):
                        try:
                            parent.rmdir()
                        except OSError:
                            break
                        parent = parent.parent
                except Exception as rb_exc:
                    rollback_errors.append(f"cleanup {safe_rel}: {rb_exc}")

            try:
                if prev_marker_existed and prev_marker_bytes is not None:
                    _atomic_write_bytes(self.version_marker_path, prev_marker_bytes)
                elif self.version_marker_path.is_file():
                    self.version_marker_path.unlink()
            except Exception as rb_exc:
                rollback_errors.append(f"restore version marker: {rb_exc}")

            self.current_version = prev_version
            err_msg = f"应用更新失败并已自动回滚: {exc}"
            if rollback_errors:
                err_msg += " | 回滚警告: " + "; ".join(rollback_errors)

            _safe_emit_progress(progress_cb, 0, 1, err_msg)
            return UpdateApplyResult(
                ok=False,
                previous_version=prev_version,
                new_version=prev_version,
                rolled_back=True,
                active_mirror=active_mirror,
                delta_sha256=validated_manifest.delta_sha256,
                error=err_msg,
                needs_restart=False,
            )

        finally:
            _remove_tree_quiet(stage_dir)
            _remove_tree_quiet(backup_dir)

    def update_catalog_only(
        self,
        progress_cb: ProgressCallback | None = None,
        *,
        local_cn: Path | str | None = None,
        local_i18n: Path | str | None = None,
        base_url: str | None = None,
        skip_i18n: bool = False,
    ) -> CatalogUpdateResult:
        """Safely invoke ``update_catalog.py`` helpers to refresh trekker & disc tables only.

        Works seamlessly in both standalone layout (``files/agent/agent_config/`` +
        ``vendor/maastellasora_ct/.../note_rules.json``) and legacy plugin layout
        (``agent/agent_config/`` + ``agent/custom/.../note_rules.json``).
        """
        script_path = self.app_root / "update_catalog.py"
        if not script_path.is_file():
            return CatalogUpdateResult(
                ok=False,
                error=f"未找到底表更新脚本: {script_path.name}",
            )

        try:
            _safe_emit_progress(progress_cb, 1, 5, "正在加载底表更新模块...")
            spec = importlib.util.spec_from_file_location("_autotower_update_catalog", script_path)
            if spec is None or spec.loader is None:
                raise RuntimeError("无法加载 update_catalog.py 模块规范")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)

            local_cn_path = Path(local_cn).resolve() if local_cn else None
            local_i18n_path = Path(local_i18n).resolve() if local_i18n else None

            _safe_emit_progress(progress_cb, 2, 5, "正在拉取最新国服角色与秘纹底表...")
            tables = mod._load_cn_tables(local_cn_path, base_url)

            _safe_emit_progress(progress_cb, 3, 5, "正在处理多区服名称映射...")
            i18n_tables = (
                {}
                if skip_i18n
                else mod._load_i18n_tables(
                    local_i18n_path,
                    base_url,
                    include_remote=(local_cn_path is None),
                )
            )

            all_discs, concerto_groups, concerto_names = mod._build_disc_data(
                tables["bin/Disc.json"],
                tables["bin/SecondarySkill.json"],
                tables["language/zh_CN/Item.json"],
                tables["language/zh_CN/SecondarySkill.json"],
                attr_bin=tables.get("bin/Attribute.json"),
                sp_bin=tables.get("bin/SubNoteSkillPromoteGroup.json"),
                i18n_tables=i18n_tables,
            )

            # Resolve target paths for standalone layout first, then legacy layout.
            standalone_tcat = (
                self.app_root / "files" / "agent" / "agent_config" / "tower8_trekker_catalog.json"
            )
            legacy_tcat = (
                self.app_root / "agent" / "agent_config" / "tower8_trekker_catalog.json"
            )
            if standalone_tcat.parent.exists():
                tcat_path = standalone_tcat
                nr_path = (
                    self.app_root
                    / "vendor"
                    / "maastellasora_ct"
                    / "custom"
                    / "climb_tower_neural"
                    / "data"
                    / "note_rules.json"
                )
            else:
                tcat_path = legacy_tcat
                nr_path = (
                    self.app_root
                    / "agent"
                    / "custom"
                    / "climb_tower_neural"
                    / "data"
                    / "note_rules.json"
                )

            _safe_emit_progress(progress_cb, 4, 5, "正在写入角色与秘纹底表...")
            added_chars, total_chars, total_sec_discs = mod._update_trekker_catalog(
                tcat_path,
                tables["bin/Character.json"],
                tables["language/zh_CN/Character.json"],
                tables["bin/CharPotential.json"],
                tables["language/zh_CN/Item.json"],
                all_discs,
                concerto_groups,
                concerto_names,
                item_bin=tables.get("bin/Item.json"),
                i18n_tables=i18n_tables,
            )

            added_discs_count = 0
            if nr_path.is_file():
                added_discs = mod._update_note_rules(
                    nr_path,
                    all_discs,
                    concerto_groups,
                    concerto_names,
                )
                added_discs_count = len(added_discs)

            added_labels = [f"{nm}({elem})" for _cid, nm, elem in added_chars]
            msg = (
                f"底表同步完成：共 {total_chars} 位旅人、{total_sec_discs} 张协奏秘纹"
                + (f"，新增旅人 {', '.join(added_labels)}" if added_labels else "（无新增旅人）")
            )
            _safe_emit_progress(progress_cb, 5, 5, msg)
            return CatalogUpdateResult(
                ok=True,
                message=msg,
                total_trekkers=int(total_chars),
                total_discs=int(total_sec_discs),
                added_trekkers=added_labels,
                added_discs=added_discs_count,
            )
        except BaseException as exc:
            if isinstance(exc, KeyboardInterrupt):
                raise
            err_msg = f"卡池底表更新失败: {exc}"
            _safe_emit_progress(progress_cb, 0, 1, err_msg)
            return CatalogUpdateResult(ok=False, error=err_msg)
