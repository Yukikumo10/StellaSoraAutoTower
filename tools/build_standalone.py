"""Standalone portable & < 1 MB delta release packager for SuperVita.

Usage:
  python tools/build_standalone.py --delta-only
  python tools/build_standalone.py --portable
  python tools/build_standalone.py --delta-only --verify
  python tools/build_standalone.py --delta-only --portable --verify
"""

from __future__ import annotations

import argparse
import functools
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tools.version import APP_NAME, APP_VERSION, MIN_RUNTIME_VERSION
from updater.client import UpdateManager
from updater.manifest import (
    UpdateManifest,
    build_manifest,
    parse_manifest,
    sha256_file,
    validate_safe_relpath,
)

# Root files included in the pure-Python delta pack if present.
DELTA_ROOT_FILES: tuple[str, ...] = (
    "app.py",
    "update_catalog.py",
    "requirements.txt",
    "LICENSE",
    "tools/version.py",
)

# Directories recursively included in the delta pack (subject to exclusion filters).
DELTA_INCLUDE_DIRS: tuple[str, ...] = (
    "files",
    "gui",
    "runtime",
    "updater",
    "vendor/maastellasora_ct",
    "resources",
)

# Runtime ShareCode decoding & bootstrap files needed by LaunchPage / LivePage.
# Offline Monte Carlo simulator modules remain in the repository for CLI dev
# benchmarking, but are excluded from user-facing release packs.
DELTA_SIM_FILES: tuple[str, ...] = (
    "sim/__init__.py",
    "sim/data_loader.py",
    "sim/adapter.py",
)

# Relative POSIX paths excluded from release packages (removed from desktop UI).
EXCLUDED_RELPATHS: frozenset[str] = frozenset(
    {
        "gui/pages/sim_page.py",
        "gui/widgets/sim_worker.py",
    }
)

# Legacy desktop simulator files cleaned up automatically on delta update from v2.0.x.
DEFAULT_REMOVED_FILES: tuple[str, ...] = (
    "gui/pages/sim_page.py",
    "gui/widgets/sim_worker.py",
    "sim/world_model.py",
    "sim/benchmark.py",
    "sim/calibration_profile.json",
)

EXCLUDED_PATH_PARTS: frozenset[str] = frozenset(
    {
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".git",
        ".venv",
        "python",
        "user_data",
        "logs",
        "dev",
        "dist",
        "build",
    }
)

EXCLUDED_DELTA_SUFFIXES: frozenset[str] = frozenset(
    {
        ".onnx",
        ".exe",
        ".dll",
        ".pyc",
        ".pyo",
        ".pyd",
        ".log",
        ".zip",
        ".7z",
        ".tmp",
        ".bak",
    }
)

EXCLUDED_FILENAMES: frozenset[str] = frozenset(
    {
        ".DS_Store",
        "Thumbs.db",
        "AGENTS.md",
        "CLAUDE.md",
    }
)

FORBIDDEN_NAME_SUBSTRINGS: tuple[str, ...] = (
    "water_650",
    "water650",
    "climb_tower_water",
    "ailei_duona_weiluo",
    "climb_tower_vita",
)

TEXT_SCAN_SUFFIXES: frozenset[str] = frozenset(
    {
        ".py",
        ".json",
        ".jsonc",
        ".txt",
        ".md",
        ".bat",
        ".vbs",
        ".qss",
        ".js",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
    }
)

# Zero-privacy, zero-UID, zero-water-team content leak regex rules.
LEAK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("windows_user_path", re.compile(r"[A-Za-z]:[/\\]Users[/\\][^/\\\s\"'<>|]+")),
    ("local_client_dir", re.compile(r"MaaStellaSora-win-[A-Za-z0-9._-]+", re.IGNORECASE)),
    ("local_dev_repo_path", re.compile(r"[A-Za-z]:[/\\]SuperVita\b", re.IGNORECASE)),
    (
        "local_harness_path",
        re.compile(
            r"[/\\]\.gemini[/\\]|[/\\]AppData[/\\](?:Local|Roaming)|[/\\]antigravity[/\\]brain[/\\]",
            re.IGNORECASE,
        ),
    ),
    ("raw_game_uid", re.compile(r"\bUID\s*[:=：]\s*\d{6,}\b", re.IGNORECASE)),
    ("qq_email", re.compile(r"\b[1-9]\d{4,11}@qq\.com\b", re.IGNORECASE)),
    ("github_pat", re.compile(r"\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    (
        "water_legacy_ref",
        re.compile(r"water_?650_script|climb_tower_water|ailei_duona_weiluo", re.IGNORECASE),
    ),
)

DEFAULT_MAX_DELTA_MB = 1.5
IDEAL_DELTA_MB = 1.0

PORTABLE_PYTHON_VERSION = "3.12.10"
PORTABLE_EMBED_MIRRORS: tuple[str, ...] = (
    "https://mirrors.huaweicloud.com/python/{version}/python-{version}-embed-amd64.zip",
    "https://npmmirror.com/mirrors/python/{version}/python-{version}-embed-amd64.zip",
    "https://www.python.org/ftp/python/{version}/python-{version}-embed-amd64.zip",
)
PORTABLE_RUNTIME_PACKAGES: tuple[str, ...] = (
    "PySide6-Essentials==6.9.2",
    "MaaFw==6.1.0rc1",
    "numpy>=2.0.0,<2.6.0",
    "json-with-comments>=1.3.0",
    "StrEnum>=0.5.0",
)
LAUNCHER_CS_RELPATH = Path("tools") / "launcher" / "SuperVitaLauncher.cs"

LAUNCHER_BAT_CONTENT = """@echo off
chcp 65001 >nul
setlocal
set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\\" set "APP_DIR=%APP_DIR:~0,-1%"
set "PYTHONPATH=%APP_DIR%"

set "PY_EXE="
if exist "%APP_DIR%\\python\\python.exe" set "PY_EXE=%APP_DIR%\\python\\python.exe"
if not defined PY_EXE if exist "%APP_DIR%\\.venv\\Scripts\\python.exe" set "PY_EXE=%APP_DIR%\\.venv\\Scripts\\python.exe"
if not defined PY_EXE set "PY_EXE=python"

if not exist "%APP_DIR%\\app.py" (
    echo [Error] app.py not found in %APP_DIR%
    pause
    exit /b 1
)

"%PY_EXE%" "%APP_DIR%\\app.py" %*
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [SuperVita] Exited with code %EXIT_CODE%.
    echo If dependencies are missing, run: "%PY_EXE%" -m pip install -r "%APP_DIR%\\requirements.txt"
    pause
)
exit /b %EXIT_CODE%
"""

LAUNCHER_VBS_CONTENT = """Option Explicit
Dim fso, shell, appDir, appPy, pyExe, env, cmd
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

appDir = fso.GetParentFolderName(WScript.ScriptFullName)
appPy = fso.BuildPath(appDir, "app.py")

If Not fso.FileExists(appPy) Then
    MsgBox "app.py not found in: " & appDir, vbCritical, "SuperVita"
    WScript.Quit 1
End If

pyExe = ""
If fso.FileExists(fso.BuildPath(appDir, "python\\pythonw.exe")) Then
    pyExe = fso.BuildPath(appDir, "python\\pythonw.exe")
ElseIf fso.FileExists(fso.BuildPath(appDir, ".venv\\Scripts\\pythonw.exe")) Then
    pyExe = fso.BuildPath(appDir, ".venv\\Scripts\\pythonw.exe")
ElseIf fso.FileExists(fso.BuildPath(appDir, "python\\python.exe")) Then
    pyExe = fso.BuildPath(appDir, "python\\python.exe")
ElseIf fso.FileExists(fso.BuildPath(appDir, ".venv\\Scripts\\python.exe")) Then
    pyExe = fso.BuildPath(appDir, ".venv\\Scripts\\python.exe")
Else
    pyExe = "pythonw.exe"
End If

Set env = shell.Environment("PROCESS")
env("PYTHONPATH") = appDir
shell.CurrentDirectory = appDir

cmd = Chr(34) & pyExe & Chr(34) & " " & Chr(34) & appPy & Chr(34)
shell.Run cmd, 0, False
"""


def _is_forbidden_relpath(rel_posix: str) -> str | None:
    if rel_posix in EXCLUDED_RELPATHS:
        return f"excluded release file {rel_posix!r}"
    lower = rel_posix.lower()
    parts = rel_posix.split("/")
    for part in parts:
        if part in EXCLUDED_PATH_PARTS or part.lower() in EXCLUDED_PATH_PARTS:
            return f"excluded directory segment {part!r}"
    filename = parts[-1]
    if filename in EXCLUDED_FILENAMES:
        return f"excluded filename {filename!r}"
    for tok in FORBIDDEN_NAME_SUBSTRINGS:
        if tok in lower:
            return f"forbidden water/legacy filename pattern {tok!r}"
    return None


def scan_text_for_leaks(rel_path: str, text: str) -> list[tuple[str, str, str]]:
    """Scan a text file's contents for privacy, UID, token, or water-team leaks."""
    findings: list[tuple[str, str, str]] = []
    for rule_name, pattern in LEAK_PATTERNS:
        match = pattern.search(text)
        if match:
            snippet = match.group(0)[:60]
            findings.append((rel_path, rule_name, snippet))
    return findings


def _should_scan_text(rel_path: str) -> bool:
    p = Path(rel_path)
    return p.suffix.lower() in TEXT_SCAN_SUFFIXES or p.name in ("LICENSE",)


def _sanitize_release_bytes(rel_posix: str, raw: bytes) -> bytes:
    """Ensure canonical task JSON defaults carry no user-specific preset/log path."""
    if rel_posix == "files/interface/tasks/climb_tower_universal650.json":
        data = json.loads(raw.decode("utf-8"))
        try:
            task0 = data["task"][0]
            attach = task0["pipeline_override"]["星塔_入口_agent"]["attach"]
            attach["preset_share_code"] = ""
            attach["record_log_path"] = "logs/auto_tower_ex/爬塔纪录日志.txt"
            data["option"]["通用650_潜能预设码"]["inputs"][0]["default"] = ""
            data["option"]["通用650_纪录日志路径"]["inputs"][0]["default"] = (
                "logs/auto_tower_ex/爬塔纪录日志.txt"
            )
        except (KeyError, IndexError, TypeError):
            pass
        return (json.dumps(data, ensure_ascii=False, indent=4) + "\n").encode("utf-8")
    return raw


def collect_delta_files(project_root: Path = PROJECT_ROOT) -> list[tuple[str, Path]]:
    """Collect the deterministic sorted list of ``(safe_relpath, abs_path)`` for the Delta Pack."""
    root = project_root.resolve()
    collected: dict[str, Path] = {}

    def _consider(abs_path: Path) -> None:
        if not abs_path.is_file():
            return
        rel = abs_path.relative_to(root).as_posix()
        if _is_forbidden_relpath(rel) is not None:
            return
        if abs_path.suffix.lower() in EXCLUDED_DELTA_SUFFIXES:
            return
        safe_rel = validate_safe_relpath(rel)
        collected[safe_rel] = abs_path

    for rel_item in DELTA_ROOT_FILES:
        _consider(root / rel_item)

    for rel_item in DELTA_SIM_FILES:
        _consider(root / rel_item)

    for rel_dir in DELTA_INCLUDE_DIRS:
        dir_path = root / rel_dir
        if not dir_path.is_dir():
            continue
        for file_path in sorted(dir_path.rglob("*")):
            _consider(file_path)

    return sorted(collected.items(), key=lambda kv: kv[0])


def scan_delta_zip(zip_path: Path) -> tuple[int, list[tuple[str, str, str]]]:
    """Audit every member inside a built delta ZIP for forbidden paths and text leaks."""
    leaks: list[tuple[str, str, str]] = []
    text_count = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            rel = info.filename
            try:
                safe_rel = validate_safe_relpath(rel)
            except ValueError as exc:
                leaks.append((rel, "unsafe_relpath", str(exc)))
                continue

            forbidden_reason = _is_forbidden_relpath(safe_rel)
            if forbidden_reason is not None:
                leaks.append((safe_rel, "forbidden_member", forbidden_reason))
                continue

            if Path(safe_rel).suffix.lower() in EXCLUDED_DELTA_SUFFIXES:
                leaks.append((safe_rel, "forbidden_suffix", Path(safe_rel).suffix.lower()))
                continue

            if _should_scan_text(safe_rel):
                text_count += 1
                raw = zf.read(info)
                text = raw.decode("utf-8", errors="ignore")
                leaks.extend(scan_text_for_leaks(safe_rel, text))
    return text_count, leaks


def _validate_file_syntax(rel_posix: str, raw: bytes) -> None:
    if rel_posix.endswith(".py"):
        compile(raw.decode("utf-8"), rel_posix, "exec")
    elif rel_posix.endswith(".json") and not rel_posix.startswith("resources/"):
        json.loads(raw.decode("utf-8"))


def build_delta_pack(
    *,
    project_root: Path = PROJECT_ROOT,
    out_dir: Path | None = None,
    version: str = APP_VERSION,
    min_runtime_version: str = MIN_RUNTIME_VERSION,
    release_notes: str = "",
    max_delta_mb: float = DEFAULT_MAX_DELTA_MB,
    removed_files: list[str] | None = None,
) -> tuple[Path, Path, UpdateManifest]:
    """Build ``SuperVita-delta-v{version}.zip`` and ``manifest.json`` with strict leak & size checks."""
    root = project_root.resolve()
    target_dist = (out_dir or (root / "dist")).resolve()
    target_dist.mkdir(parents=True, exist_ok=True)

    delta_filename = f"SuperVita-delta-v{version}.zip"
    zip_path = target_dist / delta_filename
    manifest_path = target_dist / "manifest.json"

    members = collect_delta_files(root)
    if not members:
        raise RuntimeError(f"No delta payload files collected from {root}")

    file_hashes: dict[str, str] = {}
    pre_leaks: list[tuple[str, str, str]] = []

    if zip_path.exists():
        zip_path.unlink()

    try:
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            for safe_rel, abs_path in members:
                raw = _sanitize_release_bytes(safe_rel, abs_path.read_bytes())
                _validate_file_syntax(safe_rel, raw)
                if _should_scan_text(safe_rel):
                    text = raw.decode("utf-8", errors="ignore")
                    pre_leaks.extend(scan_text_for_leaks(safe_rel, text))

                file_hashes[safe_rel] = sha256_bytes_hex(raw)
                zinfo = zipfile.ZipInfo(filename=safe_rel, date_time=(2026, 1, 1, 0, 0, 0))
                zinfo.compress_type = zipfile.ZIP_DEFLATED
                zinfo.external_attr = 0o644 << 16
                zf.writestr(zinfo, raw)

        if pre_leaks:
            raise RuntimeError(f"Privacy/water-team leak scan failed: {pre_leaks[:10]}")

        # Independent post-pack audit directly on the produced ZIP archive.
        scanned_text_files, zip_leaks = scan_delta_zip(zip_path)
        if zip_leaks:
            raise RuntimeError(f"Post-pack ZIP audit failed: {zip_leaks[:10]}")

        zip_size = zip_path.stat().st_size
        max_bytes = int(max_delta_mb * 1024 * 1024)
        if zip_size > max_bytes:
            raise RuntimeError(
                f"Delta ZIP size {zip_size / (1024 * 1024):.2f} MB exceeds limit {max_delta_mb:.2f} MB"
            )

        effective_removed = list(DEFAULT_REMOVED_FILES) if removed_files is None else list(removed_files)
        manifest = build_manifest(
            version=version,
            delta_filename=delta_filename,
            delta_zip_path=zip_path,
            files=file_hashes,
            min_runtime_version=min_runtime_version,
            removed_files=effective_removed,
            release_notes=release_notes or f"{APP_NAME} v{version} 增量热更新包",
        )
        manifest_path.write_text(manifest.to_json(indent=2), encoding="utf-8")

        size_kb = zip_size / 1024.0
        size_mb = zip_size / (1024.0 * 1024.0)
        size_badge = "IDEAL < 1 MB" if size_mb < IDEAL_DELTA_MB else f"OK < {max_delta_mb:.1f} MB"
        print(
            f"[PASS] Delta Pack built: {zip_path.name} ({size_kb:.1f} KB / {size_mb:.3f} MB, {size_badge}) "
            f"| {len(file_hashes)} files | {scanned_text_files} text files scanned (0 leaks)"
        )
        print(f"[PASS] Manifest written: {manifest_path} (sha256={manifest.delta_sha256[:16]}...)")
        return zip_path, manifest_path, manifest
    except Exception:
        if zip_path.exists():
            zip_path.unlink()
        if manifest_path.exists():
            manifest_path.unlink()
        raise


def sha256_bytes_hex(data: bytes) -> str:
    from updater.manifest import sha256_bytes

    return sha256_bytes(data)


def find_csc_compiler() -> Path | None:
    """Locate the built-in Windows .NET Framework C# compiler (``csc.exe``)."""
    if sys.platform != "win32":
        return None
    windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    candidates = (
        windir / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe",
        windir / "Microsoft.NET" / "Framework" / "v4.0.30319" / "csc.exe",
    )
    for cand in candidates:
        if cand.is_file():
            return cand
    found = shutil.which("csc")
    return Path(found) if found else None


def compile_launcher_exe(
    output_exe: Path,
    *,
    project_root: Path = PROJECT_ROOT,
    icon_path: Path | None = None,
    version: str = APP_VERSION,
) -> Path:
    """Compile the native console-free ``SuperVita.exe`` thin launcher via Windows ``csc.exe``."""
    csc = find_csc_compiler()
    if csc is None:
        raise RuntimeError("Windows C# compiler (csc.exe) not found; cannot compile SuperVita.exe")

    root = project_root.resolve()
    cs_source = root / LAUNCHER_CS_RELPATH
    if not cs_source.is_file():
        raise FileNotFoundError(f"Launcher C# source not found: {cs_source}")

    output_exe = Path(output_exe).resolve()
    output_exe.parent.mkdir(parents=True, exist_ok=True)

    # Normalize version to 4 numeric components for AssemblyVersion/AssemblyFileVersion
    core_nums = re.findall(r"\d+", str(version))[:4]
    while len(core_nums) < 4:
        core_nums.append("0")
    asm_ver = ".".join(core_nums)

    src_text = cs_source.read_text(encoding="utf-8")
    src_text = re.sub(r'AssemblyVersion\("[^"]+"\)', f'AssemblyVersion("{asm_ver}")', src_text)
    src_text = re.sub(r'AssemblyFileVersion\("[^"]+"\)', f'AssemblyFileVersion("{asm_ver}")', src_text)

    with tempfile.TemporaryDirectory(prefix="supervita_csc_") as td:
        tmp_cs = Path(td) / "SuperVitaLauncher.cs"
        tmp_cs.write_text(src_text, encoding="utf-8")
        cmd = [
            str(csc),
            "/nologo",
            "/target:winexe",
            "/platform:x64",
            "/optimize+",
            "/debug-",
            "/r:System.dll",
            "/r:System.Windows.Forms.dll",
            f"/out:{output_exe}",
        ]
        if icon_path is not None:
            ico = Path(icon_path).resolve()
            if not ico.is_file():
                raise FileNotFoundError(f"Icon file not found: {ico}")
            cmd.append(f"/win32icon:{ico}")
        cmd.append(str(tmp_cs))

        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0 or not output_exe.is_file():
            detail = (proc.stdout + "\n" + proc.stderr).strip()
            raise RuntimeError(f"csc.exe failed (rc={proc.returncode}): {detail}")

    return output_exe


def _download_embeddable_python(
    dest_zip: Path,
    *,
    python_version: str = PORTABLE_PYTHON_VERSION,
) -> Path:
    if dest_zip.is_file() and dest_zip.stat().st_size > 1_000_000:
        return dest_zip

    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = dest_zip.with_suffix(".zip.part")
    errors: list[str] = []
    for template in PORTABLE_EMBED_MIRRORS:
        url = template.format(version=python_version)
        try:
            print(f"[INFO] Downloading embeddable Python {python_version}: {url}")
            req = urllib.request.Request(url, headers={"User-Agent": f"SuperVita-Packager/{APP_VERSION}"})
            with urllib.request.urlopen(req, timeout=45.0) as resp, tmp_zip.open("wb") as fh:
                shutil.copyfileobj(resp, fh, length=65536)
            if tmp_zip.stat().st_size < 1_000_000:
                raise RuntimeError("Downloaded embeddable zip is unexpectedly small")
            with zipfile.ZipFile(tmp_zip, "r") as zf:
                if "pythonw.exe" not in zf.namelist():
                    raise RuntimeError("Embeddable zip missing pythonw.exe")
            os.replace(tmp_zip, dest_zip)
            return dest_zip
        except Exception as exc:
            errors.append(f"{url}: {exc}")
            if tmp_zip.exists():
                tmp_zip.unlink(missing_ok=True)

    raise RuntimeError(
        f"Failed to download embeddable Python {python_version} from all mirrors: {errors}"
    )


def bundle_portable_python(
    stage_dir: Path,
    *,
    project_root: Path = PROJECT_ROOT,
    cache_dir: Path | None = None,
    python_version: str = PORTABLE_PYTHON_VERSION,
    embed_zip_path: Path | None = None,
    pip_index_url: str | None = None,
) -> Path:
    """Bundle a completely self-contained isolated Python runtime into ``<stage_dir>/python/``."""
    root = project_root.resolve()
    cache = (cache_dir or (root / "build" / "runtime_cache")).resolve()
    wheel_cache = cache / "pip_cache"
    cache.mkdir(parents=True, exist_ok=True)
    wheel_cache.mkdir(parents=True, exist_ok=True)

    embed_zip = (
        Path(embed_zip_path).resolve()
        if embed_zip_path is not None
        else _download_embeddable_python(
            cache / f"python-{python_version}-embed-amd64.zip",
            python_version=python_version,
        )
    )

    py_dir = stage_dir / "python"
    if py_dir.exists():
        shutil.rmtree(py_dir)
    py_dir.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(embed_zip, "r") as zf:
        zf.extractall(py_dir)

    ver_parts = python_version.split(".")
    py_mm = f"{ver_parts[0]}.{ver_parts[1]}"
    py_tag = f"{ver_parts[0]}{ver_parts[1]}"

    # Configure strict embeddable ._pth isolation while exposing app root (`..`)
    # so `-m` subprocesses and multiprocessing workers work cleanly without PYTHONPATH.
    pth_path = py_dir / f"python{py_tag}._pth"
    pth_content = (
        f"python{py_tag}.zip\n"
        ".\n"
        "..\n"
        "Lib\n"
        "Lib\\site-packages\n"
        "import site\n"
    )
    pth_path.write_text(pth_content, encoding="utf-8", newline="\r\n")

    site_packages = py_dir / "Lib" / "site-packages"
    site_packages.mkdir(parents=True, exist_ok=True)

    pip_cmd = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--target",
        str(site_packages),
        "--platform",
        "win_amd64",
        "--python-version",
        py_mm,
        "--implementation",
        "cp",
        "--abi",
        f"cp{py_tag}",
        "--only-binary=:all:",
        "--upgrade",
        "--no-compile",
        "--cache-dir",
        str(wheel_cache),
    ]
    if pip_index_url:
        pip_cmd.extend(["-i", pip_index_url])
    pip_cmd.extend(PORTABLE_RUNTIME_PACKAGES)

    print(f"[INFO] Installing portable runtime wheels into {site_packages} ...")
    proc = subprocess.run(pip_cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = (proc.stdout + "\n" + proc.stderr).strip()
        raise RuntimeError(f"Portable wheel installation failed (rc={proc.returncode}):\n{detail}")

    # Strip any __pycache__ / *.pyc directories to keep archive lean and deterministic
    for cache_folder in list(site_packages.rglob("__pycache__")):
        if cache_folder.is_dir():
            shutil.rmtree(cache_folder, ignore_errors=True)
    # Remove unused console entry scripts generated under site-packages/bin by pip --target
    bin_dir = site_packages / "bin"
    if bin_dir.is_dir():
        shutil.rmtree(bin_dir, ignore_errors=True)

    # Ensure MSVC C++ runtime DLLs sit alongside pythonw.exe so MaaFramework/ONNX/Qt6
    # load cleanly even on fresh Windows installs without VC++ Redistributable.
    pyside_dir = site_packages / "PySide6"
    copied_vc_dlls: list[str] = []
    if pyside_dir.is_dir():
        for dll_name in ("msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "concrt140.dll"):
            src_dll = pyside_dir / dll_name
            dst_dll = py_dir / dll_name
            if src_dll.is_file() and not dst_dll.is_file():
                shutil.copy2(src_dll, dst_dll)
                copied_vc_dlls.append(dll_name)

    py_total_mb = sum(f.stat().st_size for f in py_dir.rglob("*") if f.is_file()) / (1024.0 * 1024.0)
    print(
        f"[PASS] Bundled portable Python {python_version} into {py_dir} "
        f"({py_total_mb:.1f} MB unpacked, VC++ DLLs copied: {copied_vc_dlls})"
    )
    return py_dir


def create_portable_zip(
    stage_dir: Path,
    *,
    out_dir: Path | None = None,
    version: str = APP_VERSION,
    update_manifest_path: Path | None = None,
) -> tuple[Path, str]:
    """Archive ``stage_dir`` into ``SuperVita-win-x64-v{version}.zip`` with top-level folder."""
    stage = Path(stage_dir).resolve()
    target_dist = (out_dir or stage.parent).resolve()
    target_dist.mkdir(parents=True, exist_ok=True)

    zip_name = f"SuperVita-win-x64-v{version}.zip"
    zip_path = target_dist / zip_name
    if zip_path.exists():
        zip_path.unlink()

    root_folder = stage.name
    file_count = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for item in sorted(stage.rglob("*")):
            if not item.is_file():
                continue
            rel = item.relative_to(stage).as_posix()
            arcname = f"{root_folder}/{rel}"
            zf.write(item, arcname=arcname)
            file_count += 1

    digest = sha256_file(zip_path)
    sha_file = target_dist / f"{zip_name}.sha256"
    sha_file.write_text(f"{digest}  {zip_name}\n", encoding="utf-8")

    if update_manifest_path is not None and Path(update_manifest_path).is_file():
        mpath = Path(update_manifest_path)
        raw_manifest = json.loads(mpath.read_text(encoding="utf-8"))
        raw_manifest["portable_filename"] = zip_name
        raw_manifest["portable_sha256"] = digest
        # Re-validate via parse_manifest before persisting
        parsed = parse_manifest(raw_manifest)
        mpath.write_text(parsed.to_json(indent=2), encoding="utf-8")

    zip_mb = zip_path.stat().st_size / (1024.0 * 1024.0)
    print(
        f"[PASS] Portable ZIP built: {zip_path.name} ({zip_mb:.1f} MB, {file_count} files, "
        f"sha256={digest[:16]}...)"
    )
    return zip_path, digest


def build_portable_stage(
    *,
    project_root: Path = PROJECT_ROOT,
    out_dir: Path | None = None,
    version: str = APP_VERSION,
    compile_exe: bool = True,
    icon_path: Path | None = None,
    bundle_python: bool = False,
    cache_dir: Path | None = None,
    pip_index_url: str | None = None,
) -> Path:
    """Stage a runnable standalone portable directory ``dist/SuperVita-win-x64-v{version}/``."""
    root = project_root.resolve()
    target_dist = (out_dir or (root / "dist")).resolve()
    stage_dir = target_dist / f"SuperVita-win-x64-v{version}"

    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    stage_dir.mkdir(parents=True, exist_ok=True)

    # 1) Copy exact clean app payload
    members = collect_delta_files(root)
    leaks: list[tuple[str, str, str]] = []
    for safe_rel, abs_path in members:
        raw = _sanitize_release_bytes(safe_rel, abs_path.read_bytes())
        if _should_scan_text(safe_rel):
            leaks.extend(scan_text_for_leaks(safe_rel, raw.decode("utf-8", errors="ignore")))
        dst = stage_dir / Path(*safe_rel.split("/"))
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(raw)

    if leaks:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise RuntimeError(f"Portable staging privacy/water leak scan failed: {leaks[:10]}")

    # 2) Copy local OCR .onnx models from resources/ (if present)
    onnx_count = 0
    resources_dir = root / "resources"
    if resources_dir.is_dir():
        for onnx_path in sorted(resources_dir.rglob("*.onnx")):
            if not onnx_path.is_file():
                continue
            rel = onnx_path.relative_to(root).as_posix()
            if _is_forbidden_relpath(rel) is not None:
                continue
            safe_rel = validate_safe_relpath(rel)
            dst = stage_dir / Path(*safe_rel.split("/"))
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(onnx_path, dst)
            onnx_count += 1

    # 3) Verify required legal & dependency files
    required_portable_files = (
        "requirements.txt",
        "LICENSE",
        "vendor/maastellasora_ct/LICENSE_MaaStellaSora.txt",
    )
    missing_req = [r for r in required_portable_files if not (stage_dir / r).is_file()]
    if missing_req:
        raise RuntimeError(f"Portable staging missing required files: {missing_req}")

    # 4) Build native Windows GUI launcher SuperVita.exe (or fallback BAT/VBS when csc unavailable)
    launcher_summary: str
    if compile_exe and find_csc_compiler() is not None:
        exe_path = compile_launcher_exe(
            stage_dir / "SuperVita.exe",
            project_root=root,
            icon_path=icon_path,
            version=version,
        )
        exe_kb = exe_path.stat().st_size / 1024.0
        launcher_summary = f"SuperVita.exe ({exe_kb:.1f} KB)"
    else:
        (stage_dir / "SuperVita.bat").write_text(LAUNCHER_BAT_CONTENT, encoding="utf-8", newline="\r\n")
        (stage_dir / "SuperVita.vbs").write_text(LAUNCHER_VBS_CONTENT, encoding="utf-8", newline="\r\n")
        launcher_summary = "SuperVita.bat / SuperVita.vbs"

    # 5) Optionally bundle self-contained portable Python runtime for zero-prerequisite unzip-and-run
    runtime_summary = "no bundled python/"
    if bundle_python:
        bundle_portable_python(
            stage_dir,
            project_root=root,
            cache_dir=cache_dir,
            pip_index_url=pip_index_url,
        )
        runtime_summary = f"bundled Python {PORTABLE_PYTHON_VERSION}"

    print(
        f"[PASS] Portable staged: {stage_dir} | {len(members)} app files + {onnx_count} OCR .onnx models "
        f"+ {launcher_summary} ({runtime_summary})"
    )
    return stage_dir


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def _start_static_server(directory: Path) -> tuple[http.server.ThreadingHTTPServer, threading.Thread, str]:
    handler_cls = functools.partial(_QuietHandler, directory=str(directory))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f"http://127.0.0.1:{port}/{{filename}}"


def run_verify_drill(
    *,
    delta_zip_path: Path,
    manifest_path: Path,
) -> None:
    """Run local HTTP end-to-end upgrade drill (v1.9.9 -> v2.0.0) + corrupt-SHA256 & rollback drills."""
    if not delta_zip_path.is_file() or not manifest_path.is_file():
        raise FileNotFoundError("Delta zip and manifest.json must exist before running --verify")

    manifest = parse_manifest(json.loads(manifest_path.read_text(encoding="utf-8")))

    with tempfile.TemporaryDirectory(prefix="supervita_verify_") as td:
        tmp_root = Path(td)

        # Serve real dist directory for Drill 1 & Drill 2b
        serve_dir = tmp_root / "serve_ok"
        serve_dir.mkdir(parents=True)
        shutil.copy2(delta_zip_path, serve_dir / manifest.delta_filename)
        shutil.copy2(manifest_path, serve_dir / "manifest.json")

        server_ok, thread_ok, mirror_ok = _start_static_server(serve_dir)
        try:
            # --- Drill 1: Clean v1.9.9 -> v{manifest.version} upgrade preserving user_data/ ---
            mock_app = tmp_root / "mock_app_ok"
            (mock_app / "tools").mkdir(parents=True)
            (mock_app / "tools" / "version.py").write_text('APP_VERSION = "1.9.9"\n', encoding="utf-8")

            user_settings = mock_app / "user_data" / "settings.json"
            user_wallpaper = mock_app / "user_data" / "wallpaper" / "test.png"
            user_log = mock_app / "logs" / "drill.log"
            user_settings.parent.mkdir(parents=True, exist_ok=True)
            user_wallpaper.parent.mkdir(parents=True, exist_ok=True)
            user_log.parent.mkdir(parents=True, exist_ok=True)

            settings_bytes = json.dumps({"theme": "dark", "preset_code": "USER_TEST"}).encode("utf-8")
            wallpaper_bytes = b"\x89PNG\r\n\x1a\nFAKE_USER_WALLPAPER_BYTES"
            log_bytes = b"[2026-12-25] preserved user run log\n"
            user_settings.write_bytes(settings_bytes)
            user_wallpaper.write_bytes(wallpaper_bytes)
            user_log.write_bytes(log_bytes)

            mgr = UpdateManager(
                app_root=mock_app,
                current_version="1.9.9",
                runtime_version=manifest.min_runtime_version,
                mirrors=[mirror_ok],
            )
            check = mgr.check_for_updates(timeout=5.0)
            if not check.ok or not check.update_available or not check.compatible or check.manifest is None:
                raise RuntimeError(f"Drill 1 check_for_updates failed: {check}")

            progress_events: list[tuple[int, int, str]] = []
            apply_res = mgr.download_and_apply_delta(
                check.manifest,
                progress_cb=lambda d, t, m: progress_events.append((d, t, m)),
                timeout=15.0,
            )
            if not apply_res.ok or apply_res.rolled_back or apply_res.new_version != manifest.version:
                raise RuntimeError(f"Drill 1 download_and_apply_delta failed: {apply_res}")
            if not progress_events:
                raise RuntimeError("Drill 1 expected progress callbacks to be emitted")

            # Assert protected user files are byte-identical
            assert user_settings.read_bytes() == settings_bytes, "user_data/settings.json was modified!"
            assert user_wallpaper.read_bytes() == wallpaper_bytes, "user_data/wallpaper/test.png was modified!"
            assert user_log.read_bytes() == log_bytes, "logs/drill.log was modified!"

            # Assert applied version.py & file integrity + marker
            assert f'APP_VERSION = "{manifest.version}"' in (mock_app / "tools" / "version.py").read_text(encoding="utf-8")
            marker = mgr.read_version_marker()
            assert marker is not None and marker.get("version") == manifest.version
            assert not mgr.stage_dir.exists() and not mgr.backup_dir.exists()
            for rel, expected_sha in manifest.files.items():
                installed = mock_app / Path(*rel.split("/"))
                if sha256_file(installed) != expected_sha:
                    raise RuntimeError(f"Drill 1 post-install hash mismatch: {rel}")

            print(
                f"[PASS] Verify Drill 1: Local HTTP upgrade v1.9.9 -> v{manifest.version} "
                f"({len(apply_res.applied_files)} files applied, user_data/settings.json & wallpaper preserved)"
            )

            # --- Drill 2a: Corrupt ZIP SHA-256 rejection BEFORE extraction ---
            serve_bad = tmp_root / "serve_bad"
            serve_bad.mkdir(parents=True)
            corrupt_bytes = bytearray(delta_zip_path.read_bytes())
            corrupt_bytes[-1] ^= 0xFF
            (serve_bad / manifest.delta_filename).write_bytes(bytes(corrupt_bytes))
            shutil.copy2(manifest_path, serve_bad / "manifest.json")

            server_bad, thread_bad, mirror_bad = _start_static_server(serve_bad)
            try:
                mock_corrupt = tmp_root / "mock_app_corrupt"
                (mock_corrupt / "tools").mkdir(parents=True)
                orig_ver_bytes = b'APP_VERSION = "1.9.9"\n'
                (mock_corrupt / "tools" / "version.py").write_bytes(orig_ver_bytes)
                (mock_corrupt / "user_data").mkdir(parents=True)
                (mock_corrupt / "user_data" / "settings.json").write_bytes(settings_bytes)

                mgr_bad = UpdateManager(
                    app_root=mock_corrupt,
                    current_version="1.9.9",
                    runtime_version=manifest.min_runtime_version,
                    mirrors=[mirror_bad],
                )
                chk_bad = mgr_bad.check_for_updates(timeout=5.0)
                assert chk_bad.ok and chk_bad.manifest is not None
                res_bad = mgr_bad.download_and_apply_delta(chk_bad.manifest, timeout=15.0)
                if res_bad.ok:
                    raise RuntimeError("Drill 2a expected corrupt ZIP SHA-256 to fail!")
                assert (mock_corrupt / "tools" / "version.py").read_bytes() == orig_ver_bytes
                assert (mock_corrupt / "user_data" / "settings.json").read_bytes() == settings_bytes
                assert not mgr_bad.stage_dir.exists()
            finally:
                server_bad.shutdown()
                server_bad.server_close()
                thread_bad.join(timeout=2.0)

            print("[PASS] Verify Drill 2a: Corrupt ZIP SHA-256 rejected before extraction (0 bytes extracted)")

            # --- Drill 2b: Mid-apply exception triggers full automatic rollback ---
            mock_rb = tmp_root / "mock_app_rollback"
            (mock_rb / "tools").mkdir(parents=True)
            orig_ver_bytes = b'APP_VERSION = "1.9.9"\n# sentinel-before-rollback\n'
            (mock_rb / "tools" / "version.py").write_bytes(orig_ver_bytes)
            (mock_rb / "user_data").mkdir(parents=True)
            (mock_rb / "user_data" / "settings.json").write_bytes(settings_bytes)

            class _FaultInjectingManager(UpdateManager):
                def __init__(self, *args: Any, **kwargs: Any) -> None:
                    super().__init__(*args, **kwargs)
                    self._calls = 0

                def _install_staged_file(self, staged_path: Path, target_path: Path, rel_path: str) -> None:
                    self._calls += 1
                    if self._calls >= 3:
                        raise OSError("Simulated disk full mid-apply")
                    super()._install_staged_file(staged_path, target_path, rel_path)

            mgr_rb = _FaultInjectingManager(
                app_root=mock_rb,
                current_version="1.9.9",
                runtime_version=manifest.min_runtime_version,
                mirrors=[mirror_ok],
            )
            res_rb = mgr_rb.download_and_apply_delta(manifest, timeout=15.0)
            if res_rb.ok or not res_rb.rolled_back:
                raise RuntimeError(f"Drill 2b expected rolled_back=True failure, got: {res_rb}")
            assert (mock_rb / "tools" / "version.py").read_bytes() == orig_ver_bytes
            assert (mock_rb / "user_data" / "settings.json").read_bytes() == settings_bytes
            assert mgr_rb.read_version_marker() is None
            assert not mgr_rb.stage_dir.exists() and not mgr_rb.backup_dir.exists()
            # Ensure newly created files from calls 1..2 were rolled back cleanly
            leftover = [
                p.relative_to(mock_rb).as_posix()
                for p in mock_rb.rglob("*")
                if p.is_file()
            ]
            assert sorted(leftover) == ["tools/version.py", "user_data/settings.json"], (
                f"Drill 2b rollback left unexpected files: {leftover}"
            )

            print("[PASS] Verify Drill 2b: Mid-apply failure automatically rolled back all partial writes")
        finally:
            server_ok.shutdown()
            server_ok.server_close()
            thread_ok.join(timeout=2.0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build SuperVita standalone portable staging & < 1 MB delta pack."
    )
    parser.add_argument("--delta-only", action="store_true", help="Build delta ZIP + manifest.json")
    parser.add_argument("--portable", action="store_true", help="Stage runnable Windows portable directory")
    parser.add_argument(
        "--bundle-python",
        action="store_true",
        help="Bundle self-contained embeddable Python 3.12 + runtime wheels into portable stage (implies --portable)",
    )
    parser.add_argument(
        "--zip-portable",
        action="store_true",
        help="Archive staged portable directory into SuperVita-win-x64-v{version}.zip (implies --portable)",
    )
    parser.add_argument(
        "--icon",
        default=None,
        help="Optional .ico path embedded into SuperVita.exe (omitted by default)",
    )
    parser.add_argument(
        "--pip-index-url",
        default=None,
        help="Optional custom PyPI index URL when bundling portable Python wheels",
    )
    parser.add_argument(
        "--build-local-exe",
        action="store_true",
        help="Also compile SuperVita.exe into the repository root for local double-click testing",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Run local HTTP end-to-end upgrade + corrupt-SHA256/rollback verification drills",
    )
    parser.add_argument("--version", default=APP_VERSION, help=f"Release version (default: {APP_VERSION})")
    parser.add_argument(
        "--min-runtime-version",
        default=MIN_RUNTIME_VERSION,
        help=f"Minimum compatible runtime version (default: {MIN_RUNTIME_VERSION})",
    )
    parser.add_argument("--out-dir", default=None, help="Output directory (default: <repo>/dist)")
    parser.add_argument(
        "--max-delta-mb",
        type=float,
        default=DEFAULT_MAX_DELTA_MB,
        help=f"Hard size cap for delta ZIP in MiB (default: {DEFAULT_MAX_DELTA_MB})",
    )
    parser.add_argument("--release-notes", default="", help="Optional release notes embedded in manifest.json")
    args = parser.parse_args(argv)

    do_portable = bool(args.portable or args.bundle_python or args.zip_portable)
    do_delta = args.delta_only or (not do_portable and not args.verify and not args.build_local_exe)
    out_dir = Path(args.out_dir).resolve() if args.out_dir else (PROJECT_ROOT / "dist")
    icon_path = Path(args.icon).resolve() if args.icon else None

    delta_zip_path = out_dir / f"SuperVita-delta-v{args.version}.zip"
    manifest_path = out_dir / "manifest.json"

    if do_delta or (args.verify and (not delta_zip_path.is_file() or not manifest_path.is_file())):
        delta_zip_path, manifest_path, _manifest = build_delta_pack(
            project_root=PROJECT_ROOT,
            out_dir=out_dir,
            version=args.version,
            min_runtime_version=args.min_runtime_version,
            release_notes=args.release_notes,
            max_delta_mb=args.max_delta_mb,
        )

    if do_portable:
        stage_dir = build_portable_stage(
            project_root=PROJECT_ROOT,
            out_dir=out_dir,
            version=args.version,
            compile_exe=True,
            icon_path=icon_path,
            bundle_python=bool(args.bundle_python),
            pip_index_url=args.pip_index_url,
        )
        if args.zip_portable:
            create_portable_zip(
                stage_dir,
                out_dir=out_dir,
                version=args.version,
                update_manifest_path=manifest_path if manifest_path.is_file() else None,
            )

    if args.build_local_exe:
        local_exe = compile_launcher_exe(
            PROJECT_ROOT / "SuperVita.exe",
            project_root=PROJECT_ROOT,
            icon_path=icon_path,
            version=args.version,
        )
        print(f"[PASS] Compiled local repo launcher: {local_exe} ({local_exe.stat().st_size / 1024.0:.1f} KB)")

    if args.verify:
        run_verify_drill(
            delta_zip_path=delta_zip_path,
            manifest_path=manifest_path,
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
