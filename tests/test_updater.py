"""Unit and integration test suite for AutoTowerEX Delta Auto-Updater & Standalone Packager."""

from __future__ import annotations

import functools
import http.server
import json
import re
import shutil
import threading
import zipfile
from pathlib import Path
from typing import Any

import pytest

from tools.build_standalone import (
    PROJECT_ROOT,
    build_delta_pack,
    build_portable_stage,
    run_verify_drill,
    scan_delta_zip,
    scan_text_for_leaks,
)
from tools.version import (
    APP_NAME,
    APP_VERSION,
    DEFAULT_UPDATE_MIRRORS,
    ENV_UPDATE_MIRROR,
    MIN_RUNTIME_VERSION,
    format_mirror_url,
    get_update_mirrors,
)
from updater.client import UpdateManager
from updater.manifest import (
    build_manifest,
    compare_versions,
    parse_manifest,
    parse_version,
    sha256_bytes,
    sha256_file,
    validate_safe_relpath,
)


def _start_http_server(
    handler_factory: Any,
) -> tuple[http.server.ThreadingHTTPServer, threading.Thread, str]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_factory)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f"http://127.0.0.1:{port}/{{filename}}"


def _make_static_handler(directory: Path) -> Any:
    class _QuietStatic(http.server.SimpleHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    return functools.partial(_QuietStatic, directory=str(directory))


def _create_synthetic_delta(
    serve_dir: Path,
    *,
    version: str = "2.0.0",
    min_runtime_version: str = "1.9.0",
    files: dict[str, bytes],
    removed_files: list[str] | None = None,
    raw_zip_entries: dict[str, bytes] | None = None,
    manifest_file_hashes_override: dict[str, str] | None = None,
    corrupt_zip_tail: bool = False,
) -> tuple[Path, Path, dict[str, Any]]:
    """Build a synthetic delta zip + manifest.json inside ``serve_dir``."""
    serve_dir.mkdir(parents=True, exist_ok=True)
    delta_name = f"SuperVita-delta-v{version}.zip"
    zip_path = serve_dir / delta_name

    entries = raw_zip_entries if raw_zip_entries is not None else files
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for member_name, payload in entries.items():
            zf.writestr(member_name, payload)

    computed_hashes = (
        dict(manifest_file_hashes_override)
        if manifest_file_hashes_override is not None
        else {rel: sha256_bytes(content) for rel, content in files.items()}
    )

    manifest = build_manifest(
        version=version,
        delta_filename=delta_name,
        delta_zip_path=zip_path,
        files=computed_hashes,
        min_runtime_version=min_runtime_version,
        removed_files=removed_files or (),
        release_notes=f"Synthetic update to {version}",
    )

    if corrupt_zip_tail:
        raw = bytearray(zip_path.read_bytes())
        raw[-1] ^= 0x5A
        zip_path.write_bytes(bytes(raw))

    manifest_path = serve_dir / "manifest.json"
    manifest_path.write_text(manifest.to_json(indent=2), encoding="utf-8")
    return zip_path, manifest_path, manifest.to_dict()


# ---------------------------------------------------------------------------
# 1. Version & Mirror Configuration Tests
# ---------------------------------------------------------------------------


def test_version_constants_and_mirror_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    assert APP_NAME == "SuperVita"
    assert parse_version(APP_VERSION)[0][0] == 2
    assert compare_versions(APP_VERSION, MIN_RUNTIME_VERSION) >= 0
    assert MIN_RUNTIME_VERSION == "2.0.0"
    assert len(DEFAULT_UPDATE_MIRRORS) == 2
    assert "github.com/Yukikumo10/StellaSoraAutoTower/releases/latest/download/{filename}" in DEFAULT_UPDATE_MIRRORS[0]
    assert "ghfast.top" in DEFAULT_UPDATE_MIRRORS[1]
    assert all("yukikumo.top" not in m for m in DEFAULT_UPDATE_MIRRORS)

    monkeypatch.delenv(ENV_UPDATE_MIRROR, raising=False)
    assert get_update_mirrors() == DEFAULT_UPDATE_MIRRORS

    monkeypatch.setenv(ENV_UPDATE_MIRROR, "http://127.0.0.1:9999,http://127.0.0.1:8888/{filename}")
    assert get_update_mirrors() == [
        "http://127.0.0.1:9999/{filename}",
        "http://127.0.0.1:8888/{filename}",
    ]
    assert (
        format_mirror_url("http://127.0.0.1:9999", "manifest.json")
        == "http://127.0.0.1:9999/manifest.json"
    )


# ---------------------------------------------------------------------------
# 2. SemVer Comparison Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("1.9.9", "2.0.0", -1),
        ("2.0.0", "2.0.0", 0),
        ("v2.0.0", "2.0.0", 0),
        ("2.0.1", "2.0.0", 1),
        ("2.10.0", "2.2.0", 1),
        ("2.0.0-alpha", "2.0.0-beta", -1),
        ("2.0.0-alpha", "2.0.0-alpha.1", -1),
        ("2.0.0-beta.2", "2.0.0-rc.1", -1),
        ("2.0.0-rc.1", "2.0.0-rc.2", -1),
        ("2.0.0-rc.2", "2.0.0-rc.10", -1),
        ("2.0.0-rc2", "2.0.0-rc10", -1),
        ("2.0.0-rc.1", "2.0.0", -1),
        ("2.0.0", "2.0.0-rc.1", 1),
        ("2.0.0+build.1", "2.0.0+build.2", 0),
        ("2.0", "2.0.0", 0),
    ],
)
def test_compare_versions_semver(a: str, b: str, expected: int) -> None:
    assert compare_versions(a, b) == expected


@pytest.mark.parametrize("bad", ["", "not-a-version", "2.0.0-", "2.0.0-rc..1", "abc.1.2"])
def test_compare_versions_rejects_invalid(bad: str) -> None:
    with pytest.raises(ValueError):
        compare_versions(bad, "2.0.0")


# ---------------------------------------------------------------------------
# 3. Path Safety / Zip Slip / Protected Directory Rejection Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("app.py", "app.py"),
        ("gui/main_window.py", "gui/main_window.py"),
        ("tools/version.py", "tools/version.py"),
        ("resources/base/pipeline/base.json", "resources/base/pipeline/base.json"),
        (r"gui\pages\launch_page.py", "gui/pages/launch_page.py"),
    ],
)
def test_validate_safe_relpath_accepts_valid(raw: str, expected: str) -> None:
    assert validate_safe_relpath(raw) == expected


@pytest.mark.parametrize(
    "unsafe",
    [
        "",
        "   ",
        "/etc/passwd",
        r"\Windows\System32\cmd.exe",
        r"\\server\share\evil.py",
        "//server/share/evil.py",
        "C:\\Windows\\win.ini",
        "C:/Windows/win.ini",
        "D:relative_drive.py",
        "gui/app.py:stream",
        "../outside.py",
        "../../outside.py",
        "gui/../../outside.py",
        r"gui\..\..\outside.py",
        "./gui/app.py",
        "gui/./app.py",
        "gui//app.py",
        "gui/",
        "gui/bad\x00.py",
        "CON",
        "gui/NUL.txt",
        "user_data/settings.json",
        "USER_DATA/wallpaper/test.png",
        r"user_data\settings.json",
        "logs/run.log",
        "LOGS/app.log",
        "python/pythonw.exe",
        "PYTHON/python312.dll",
        ".venv/Scripts/python.exe",
        ".git/config",
        "dev/secret.py",
        "dist/foo.zip",
    ],
)
def test_validate_safe_relpath_rejects_unsafe_and_protected(unsafe: str) -> None:
    with pytest.raises(ValueError):
        validate_safe_relpath(unsafe)


def test_parse_manifest_rejects_unsafe_file_and_removed_paths() -> None:
    good_hash = sha256_bytes(b"ok")
    base = {
        "schema_version": 1,
        "version": "2.0.1",
        "min_runtime_version": "2.0.0",
        "delta_filename": "SuperVita-delta-v2.0.1.zip",
        "delta_size": 123,
        "delta_sha256": good_hash,
        "files": {"app.py": good_hash},
    }
    parsed = parse_manifest(base)
    assert parsed.version == "2.0.1"

    bad_user_data = dict(base, files={"user_data/settings.json": good_hash})
    with pytest.raises(ValueError, match="protected"):
        parse_manifest(bad_user_data)

    bad_removed = dict(base, removed_files=["logs/old.log"])
    with pytest.raises(ValueError, match="protected"):
        parse_manifest(bad_removed)

    bad_delta_name = dict(base, delta_filename="../evil.zip")
    with pytest.raises(ValueError):
        parse_manifest(bad_delta_name)


# ---------------------------------------------------------------------------
# 4. Packager (--delta-only, --portable, Leak Scanner, --verify) Tests
# ---------------------------------------------------------------------------


def test_leak_scanner_catches_synthetic_leaks() -> None:
    sample_user_path = "C:" + "\\Users\\sample_user\\Desktop\\secret.txt"
    sample_uid = "player UID: 987654321 logged"
    sample_water = "import water_" + "650_script"

    assert scan_text_for_leaks("a.py", sample_user_path)
    assert scan_text_for_leaks("b.py", sample_uid)
    assert scan_text_for_leaks("c.py", sample_water)
    assert not scan_text_for_leaks("clean.py", 'APP_NAME = "SuperVita"\n')


def test_build_standalone_delta_pack_size_integrity_and_zero_leaks(tmp_path: Path) -> None:
    out_dir = tmp_path / "dist"
    zip_path, manifest_path, manifest = build_delta_pack(
        project_root=PROJECT_ROOT,
        out_dir=out_dir,
        version=APP_VERSION,
    )

    assert zip_path.is_file()
    assert manifest_path.is_file()
    assert zip_path.name == f"SuperVita-delta-v{APP_VERSION}.zip"

    # Size budget check (< 1.5 MB hard cap, ideally < 1 MB)
    zip_size = zip_path.stat().st_size
    assert zip_size < int(1.5 * 1024 * 1024), f"Delta zip too large: {zip_size} bytes"
    assert manifest.delta_size == zip_size
    assert manifest.delta_sha256 == sha256_file(zip_path)

    # Zero privacy / water / forbidden member audit directly on the ZIP
    scanned_text_files, leaks = scan_delta_zip(zip_path)
    assert scanned_text_files >= 50
    assert leaks == []

    # Verify every ZIP member matches manifest.files SHA-256 and excludes heavy/protected artifacts
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = [i.filename for i in zf.infolist() if not i.is_dir()]
        assert set(names) == set(manifest.files.keys())
        for name in names:
            assert not name.endswith(".onnx")
            assert not name.endswith(".pyc")
            assert "__pycache__" not in name
            assert not name.startswith(("user_data/", "logs/", ".venv/", "dev/", "dist/", ".git/"))
            assert sha256_bytes(zf.read(name)) == manifest.files[name]

    assert "tools/version.py" in manifest.files
    assert "updater/client.py" in manifest.files
    assert "updater/manifest.py" in manifest.files

    # Run built-in --verify self-test against the freshly built pack
    run_verify_drill(delta_zip_path=zip_path, manifest_path=manifest_path)


def test_build_standalone_portable_stage(tmp_path: Path) -> None:
    from tools.build_standalone import find_csc_compiler

    out_dir = tmp_path / "dist"
    stage_dir = build_portable_stage(
        project_root=PROJECT_ROOT,
        out_dir=out_dir,
        version=APP_VERSION,
    )
    assert stage_dir.is_dir()
    if find_csc_compiler() is not None:
        exe = stage_dir / "SuperVita.exe"
        assert exe.is_file()
        assert exe.read_bytes()[:2] == b"MZ"
    else:
        assert (stage_dir / "SuperVita.bat").is_file()
        assert (stage_dir / "SuperVita.vbs").is_file()
    assert (stage_dir / "requirements.txt").is_file()
    assert (stage_dir / "LICENSE").is_file()
    assert (stage_dir / "vendor" / "maastellasora_ct" / "LICENSE_MaaStellaSora.txt").is_file()
    assert (stage_dir / "tools" / "version.py").is_file()
    assert (stage_dir / "updater" / "client.py").is_file()

    # If local repo has .onnx models, verify they were staged into portable folder
    local_onnx = list((PROJECT_ROOT / "resources").rglob("*.onnx"))
    staged_onnx = list((stage_dir / "resources").rglob("*.onnx"))
    assert len(staged_onnx) == len(local_onnx)


# ---------------------------------------------------------------------------
# 5. End-to-End Local HTTP Upgrade, Mirror Fallback & Protected Preservation
# ---------------------------------------------------------------------------


def test_e2e_local_http_upgrade_with_mirror_fallback_preserves_user_data(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Prepare mock app at v1.9.9 with protected user_data/, logs/, and a deprecated file
    app_root = tmp_path / "app"
    (app_root / "tools").mkdir(parents=True)
    (app_root / "tools" / "version.py").write_text('APP_VERSION = "1.9.9"\n', encoding="utf-8")
    (app_root / "gui").mkdir(parents=True)
    (app_root / "gui" / "old_panel.py").write_text("# deprecated\n", encoding="utf-8")

    settings_path = app_root / "user_data" / "settings.json"
    wallpaper_path = app_root / "user_data" / "wallpaper" / "test.png"
    log_path = app_root / "logs" / "history.log"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    wallpaper_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    settings_raw = b'{"theme": "light", "party_index": 2}\n'
    wallpaper_raw = b"\x89PNG\r\n\x1a\nUSER_CUSTOM_WALLPAPER"
    log_raw = b"[run-001] score=9450\n"
    settings_path.write_bytes(settings_raw)
    wallpaper_path.write_bytes(wallpaper_raw)
    log_path.write_bytes(log_raw)

    serve_dir = tmp_path / "serve"
    new_files = {
        "tools/version.py": b'APP_VERSION = "2.0.0"\n',
        "gui/new_panel.py": b"PANEL_VERSION = 2\n",
    }
    _create_synthetic_delta(
        serve_dir,
        version="2.0.0",
        min_runtime_version="1.9.0",
        files=new_files,
        removed_files=["gui/old_panel.py"],
    )

    # Mirror 1 always returns 503 to verify fallback chain
    class _Always503(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(503)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    srv_fail, th_fail, mirror_fail = _start_http_server(_Always503)
    srv_ok, th_ok, mirror_ok = _start_http_server(_make_static_handler(serve_dir))
    try:
        monkeypatch.setenv(ENV_UPDATE_MIRROR, f"{mirror_fail},{mirror_ok}")
        mgr = UpdateManager(app_root=app_root, current_version="1.9.9")

        check = mgr.check_for_updates(timeout=5.0)
        assert check.ok is True
        assert check.update_available is True
        assert check.compatible is True
        assert check.requires_full_runtime is False
        assert check.remote_version == "2.0.0"
        assert len(check.tried_mirrors) == 2
        assert check.active_mirror == mirror_ok.replace("{filename}", "manifest.json")
        assert check.manifest is not None

        events: list[tuple[int, int, str]] = []
        result = mgr.download_and_apply_delta(
            check.manifest,
            progress_cb=lambda d, t, s: events.append((d, t, s)),
            timeout=10.0,
        )
        assert result.ok is True
        assert result.rolled_back is False
        assert result.previous_version == "1.9.9"
        assert result.new_version == "2.0.0"
        assert result.needs_restart is True
        assert sorted(result.applied_files) == ["gui/new_panel.py", "tools/version.py"]
        assert result.removed_files == ["gui/old_panel.py"]
        assert len(events) >= 2

        # Verify updated & removed files
        assert (app_root / "tools" / "version.py").read_bytes() == new_files["tools/version.py"]
        assert (app_root / "gui" / "new_panel.py").read_bytes() == new_files["gui/new_panel.py"]
        assert not (app_root / "gui" / "old_panel.py").exists()

        # Verify version marker & clean staging/backup
        marker = mgr.read_version_marker()
        assert marker is not None and marker["version"] == "2.0.0"
        assert not mgr.stage_dir.exists()
        assert not mgr.backup_dir.exists()

        # Verify protected user_data/ and logs/ are untouched byte-for-byte
        assert settings_path.read_bytes() == settings_raw
        assert wallpaper_path.read_bytes() == wallpaper_raw
        assert log_path.read_bytes() == log_raw
    finally:
        srv_fail.shutdown()
        srv_fail.server_close()
        th_fail.join(timeout=2.0)
        srv_ok.shutdown()
        srv_ok.server_close()
        th_ok.join(timeout=2.0)


def test_min_runtime_version_incompatibility_blocks_delta(tmp_path: Path) -> None:
    app_root = tmp_path / "app"
    app_root.mkdir()
    serve_dir = tmp_path / "serve"
    _create_synthetic_delta(
        serve_dir,
        version="3.0.0",
        min_runtime_version="3.0.0",
        files={"tools/version.py": b'APP_VERSION = "3.0.0"\n'},
    )
    srv, th, mirror = _start_http_server(_make_static_handler(serve_dir))
    try:
        mgr = UpdateManager(app_root=app_root, current_version="2.0.0", mirrors=[mirror])
        check = mgr.check_for_updates(timeout=5.0)
        assert check.ok is True
        assert check.update_available is True
        assert check.compatible is False
        assert check.requires_full_runtime is True
        assert check.manifest is not None

        apply_res = mgr.download_and_apply_delta(check.manifest, timeout=10.0)
        assert apply_res.ok is False
        assert not (app_root / "tools" / "version.py").exists()
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=2.0)


# ---------------------------------------------------------------------------
# 6. Tampered ZIP, Tampered Inner File, Zip Slip & Automatic Rollback Tests
# ---------------------------------------------------------------------------


def test_tampered_zip_outer_sha256_rejected_before_extraction(tmp_path: Path) -> None:
    app_root = tmp_path / "app"
    (app_root / "tools").mkdir(parents=True)
    orig = b'APP_VERSION = "1.9.9"\n'
    (app_root / "tools" / "version.py").write_bytes(orig)

    serve_dir = tmp_path / "serve"
    _create_synthetic_delta(
        serve_dir,
        version="2.0.0",
        files={"tools/version.py": b'APP_VERSION = "2.0.0"\n'},
        corrupt_zip_tail=True,
    )

    srv, th, mirror = _start_http_server(_make_static_handler(serve_dir))
    try:
        mgr = UpdateManager(app_root=app_root, current_version="1.9.9", mirrors=[mirror])
        check = mgr.check_for_updates(timeout=5.0)
        assert check.ok and check.manifest is not None

        res = mgr.download_and_apply_delta(check.manifest, timeout=10.0)
        assert res.ok is False
        assert "SHA-256" in res.error
        assert (app_root / "tools" / "version.py").read_bytes() == orig
        assert not mgr.stage_dir.exists()
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=2.0)


def test_tampered_inner_file_sha256_rejected_in_staging(tmp_path: Path) -> None:
    app_root = tmp_path / "app"
    (app_root / "tools").mkdir(parents=True)
    orig = b'APP_VERSION = "1.9.9"\n'
    (app_root / "tools" / "version.py").write_bytes(orig)

    serve_dir = tmp_path / "serve"
    # Outer ZIP SHA-256 matches the ZIP, but manifest.files expects hash of different content!
    _create_synthetic_delta(
        serve_dir,
        version="2.0.0",
        files={"tools/version.py": b'APP_VERSION = "2.0.0"\n# tampered\n'},
        manifest_file_hashes_override={"tools/version.py": sha256_bytes(b'APP_VERSION = "2.0.0"\n')},
    )

    srv, th, mirror = _start_http_server(_make_static_handler(serve_dir))
    try:
        mgr = UpdateManager(app_root=app_root, current_version="1.9.9", mirrors=[mirror])
        check = mgr.check_for_updates(timeout=5.0)
        assert check.ok and check.manifest is not None

        res = mgr.download_and_apply_delta(check.manifest, timeout=10.0)
        assert res.ok is False
        assert "SHA-256 mismatch" in res.error
        assert (app_root / "tools" / "version.py").read_bytes() == orig
        assert not mgr.stage_dir.exists()
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=2.0)


@pytest.mark.parametrize("malicious_member", ["../escaped.py", "user_data/settings.json", "logs/hijack.log"])
def test_malicious_zip_member_blocked_before_extraction(
    tmp_path: Path,
    malicious_member: str,
) -> None:
    app_root = tmp_path / "app"
    (app_root / "user_data").mkdir(parents=True)
    (app_root / "user_data" / "settings.json").write_text('{"safe": true}\n', encoding="utf-8")

    serve_dir = tmp_path / "serve"
    good_files = {"tools/version.py": b'APP_VERSION = "2.0.0"\n'}
    raw_entries = {
        "tools/version.py": b'APP_VERSION = "2.0.0"\n',
        malicious_member: b"EVIL_PAYLOAD",
    }
    _create_synthetic_delta(
        serve_dir,
        version="2.0.0",
        files=good_files,
        raw_zip_entries=raw_entries,
    )

    srv, th, mirror = _start_http_server(_make_static_handler(serve_dir))
    try:
        mgr = UpdateManager(app_root=app_root, current_version="1.9.9", mirrors=[mirror])
        check = mgr.check_for_updates(timeout=5.0)
        assert check.ok and check.manifest is not None

        res = mgr.download_and_apply_delta(check.manifest, timeout=10.0)
        assert res.ok is False
        assert not (tmp_path / "escaped.py").exists()
        assert not (app_root / "tools" / "version.py").exists()
        assert (app_root / "user_data" / "settings.json").read_text(encoding="utf-8") == '{"safe": true}\n'
        assert not mgr.stage_dir.exists()
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=2.0)


def test_automatic_rollback_restores_overwritten_and_deletes_new_files(tmp_path: Path) -> None:
    app_root = tmp_path / "app"
    (app_root / "a").mkdir(parents=True)
    (app_root / "b").mkdir(parents=True)
    orig_a = b"ORIGINAL_A_v199\n"
    orig_b = b"ORIGINAL_B_v199\n"
    (app_root / "a" / "first.py").write_bytes(orig_a)
    (app_root / "b" / "second.py").write_bytes(orig_b)
    (app_root / "user_data").mkdir(parents=True)
    (app_root / "user_data" / "settings.json").write_text('{"keep": 1}\n', encoding="utf-8")

    serve_dir = tmp_path / "serve"
    _create_synthetic_delta(
        serve_dir,
        version="2.0.0",
        files={
            "a/first.py": b"UPDATED_A_v200\n",
            "a/brand_new.py": b"BRAND_NEW_v200\n",
            "b/second.py": b"UPDATED_B_v200\n",
        },
    )

    class _FailOnThirdFile(UpdateManager):
        def _install_staged_file(self, staged_path: Path, target_path: Path, rel_path: str) -> None:
            if rel_path == "b/second.py":
                raise PermissionError("Simulated locked file on b/second.py")
            super()._install_staged_file(staged_path, target_path, rel_path)

    srv, th, mirror = _start_http_server(_make_static_handler(serve_dir))
    try:
        mgr = _FailOnThirdFile(app_root=app_root, current_version="1.9.9", mirrors=[mirror])
        check = mgr.check_for_updates(timeout=5.0)
        assert check.ok and check.manifest is not None

        res = mgr.download_and_apply_delta(check.manifest, timeout=10.0)
        assert res.ok is False
        assert res.rolled_back is True
        assert res.new_version == "1.9.9"
        assert mgr.current_version == "1.9.9"
        assert (app_root / "a" / "first.py").read_bytes() == orig_a
        assert (app_root / "b" / "second.py").read_bytes() == orig_b
        assert not (app_root / "a" / "brand_new.py").exists()
        assert (app_root / "user_data" / "settings.json").read_text(encoding="utf-8") == '{"keep": 1}\n'
        assert mgr.read_version_marker() is None
        assert not mgr.stage_dir.exists()
        assert not mgr.backup_dir.exists()
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=2.0)


def test_post_copy_verification_failure_triggers_rollback(tmp_path: Path) -> None:
    app_root = tmp_path / "app"
    (app_root / "tools").mkdir(parents=True)
    orig = b'APP_VERSION = "1.9.9"\n'
    (app_root / "tools" / "version.py").write_bytes(orig)

    serve_dir = tmp_path / "serve"
    _create_synthetic_delta(
        serve_dir,
        version="2.0.0",
        files={"tools/version.py": b'APP_VERSION = "2.0.0"\n'},
    )

    class _CorruptDuringCopy(UpdateManager):
        def _install_staged_file(self, staged_path: Path, target_path: Path, rel_path: str) -> None:
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_bytes(b"CORRUPTED_WRITE_ON_DISK\n")

    srv, th, mirror = _start_http_server(_make_static_handler(serve_dir))
    try:
        mgr = _CorruptDuringCopy(app_root=app_root, current_version="1.9.9", mirrors=[mirror])
        check = mgr.check_for_updates(timeout=5.0)
        assert check.ok and check.manifest is not None

        res = mgr.download_and_apply_delta(check.manifest, timeout=10.0)
        assert res.ok is False
        assert res.rolled_back is True
        assert "Post-copy SHA-256 mismatch" in res.error
        assert (app_root / "tools" / "version.py").read_bytes() == orig
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=2.0)


# ---------------------------------------------------------------------------
# 7. Catalog Hook & Cloudflare Release Proxy Snippet Sanity Tests
# ---------------------------------------------------------------------------


def test_update_catalog_only_handles_missing_script_cleanly(tmp_path: Path) -> None:
    mgr = UpdateManager(app_root=tmp_path, current_version="2.0.0")
    res = mgr.update_catalog_only()
    assert res.ok is False
    assert "update_catalog.py" in res.error


def test_github_token_attached_only_to_github_hosts(tmp_path: Path) -> None:
    from updater.client import is_github_auth_host

    mgr = UpdateManager(app_root=tmp_path, current_version="2.0.0", github_token="demo_pat_token_1234567890")
    gh_hdrs = mgr.build_request_headers("https://api.github.com/repos/Yukikumo10/StellaSoraAutoTower/releases/latest")
    assert gh_hdrs.get("Authorization") == "Bearer demo_pat_token_1234567890"
    assert gh_hdrs.get("X-GitHub-Api-Version") == "2022-11-28"

    dl_hdrs = mgr.build_request_headers("https://github.com/Yukikumo10/StellaSoraAutoTower/releases/latest/download/manifest.json")
    assert dl_hdrs.get("Authorization") == "Bearer demo_pat_token_1234567890"

    # Must NEVER leak token to third-party proxy mirrors or custom hosts
    mirror_hdrs = mgr.build_request_headers("https://ghfast.top/https://github.com/Yukikumo10/StellaSoraAutoTower/releases/latest/download/manifest.json")
    assert "Authorization" not in mirror_hdrs
    assert is_github_auth_host("https://logs.yukikumo.top/releases/latest/download/manifest.json") is False
    assert is_github_auth_host("https://github.com/foo") is True

    mgr.set_github_token("")
    no_tok_hdrs = mgr.build_request_headers("https://api.github.com/repos/Yukikumo10/StellaSoraAutoTower/releases/latest")
    assert "Authorization" not in no_tok_hdrs


def test_release_proxy_snippet_allowlist_rules() -> None:
    snippet = (PROJECT_ROOT / "telemetry-worker" / "release-proxy-snippet.js").read_text(encoding="utf-8")
    assert "Yukikumo10/StellaSoraAutoTower" in snippet
    assert "manifest\\.json" in snippet
    assert "SuperVita" in snippet
    assert "Method not allowed" in snippet

    latest_re = re.compile(
        r"^/releases/latest/download/(manifest\.json|(?:SuperVita|AutoTowerEX)-[A-Za-z0-9._-]+\.zip)$"
    )
    assert latest_re.match("/releases/latest/download/manifest.json")
    assert latest_re.match("/releases/latest/download/SuperVita-delta-v2.0.0.zip")
    assert latest_re.match("/releases/latest/download/SuperVita-win-x64-v2.0.0.zip")
    assert latest_re.match("/releases/latest/download/AutoTowerEX-delta-v2.0.0.zip")
    assert not latest_re.match("/releases/latest/download/evil.exe")
    assert not latest_re.match("/releases/latest/download/../../secrets")
    assert not latest_re.match("/other/repo/releases/latest/download/manifest.json")


def test_release_packager_excludes_offline_simulator_files() -> None:
    """User-facing release packs omit offline simulator UI/engine files while keeping ShareCode loader."""
    from tools.build_standalone import DEFAULT_REMOVED_FILES, collect_delta_files

    rels = {rel for rel, _ in collect_delta_files(PROJECT_ROOT)}
    assert "sim/data_loader.py" in rels
    assert "sim/adapter.py" in rels
    for excluded in (
        "gui/pages/sim_page.py",
        "gui/widgets/sim_worker.py",
        "sim/world_model.py",
        "sim/benchmark.py",
        "sim/calibration_profile.json",
    ):
        assert excluded not in rels
        assert excluded in DEFAULT_REMOVED_FILES
