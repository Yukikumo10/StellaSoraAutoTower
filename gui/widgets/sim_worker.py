"""Subprocess-isolated CRN Simulator Runner (Qt QProcess + CLI worker).

Executes :func:`sim.benchmark.run_crn_ablation` in a completely isolated child
Python process so offline Monte Carlo benchmarks never share or mutate global
``Universal650State`` alongside a live ``StandaloneMaaEngine`` run, never block
the Qt UI event loop, and support immediate clean cancellation.

Usage as child worker (invoked internally by :class:`SimSubprocessRunner`):
    python -u -m gui.widgets.sim_worker --stdin
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

_JSON_MARKER = "@@SIMJSON@@"
_PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass
class SimRunRequest:
    """Serializable parameters for an isolated CRN ablation subprocess."""

    preset_code: str = "light_721"
    forbidden: tuple[str, ...] = ()
    lang: str = "cn"
    n_runs: int = 2000
    seed: int = 42
    workers: int = 1
    baseline_overrides: dict[str, Any] = field(default_factory=dict)
    candidate_overrides: dict[str, Any] = field(default_factory=dict)
    evaluate_fit: bool = True

    def to_payload(self) -> dict[str, Any]:
        return {
            "preset_code": str(self.preset_code),
            "forbidden": [str(x) for x in self.forbidden if str(x).strip()],
            "lang": str(self.lang or "cn"),
            "n_runs": max(2, int(self.n_runs)),
            "seed": int(self.seed),
            "workers": max(1, int(self.workers)),
            "baseline_overrides": dict(self.baseline_overrides or {}),
            "candidate_overrides": dict(self.candidate_overrides or {}),
            "evaluate_fit": bool(self.evaluate_fit),
        }


def _emit_ipc(msg_type: str, **payload: Any) -> None:
    line = json.dumps({"type": msg_type, **payload}, ensure_ascii=False)
    sys.stdout.write(f"{_JSON_MARKER}{line}\n")
    sys.stdout.flush()


def _run_worker_payload(payload: dict[str, Any]) -> int:
    """Execute CRN ablation inside the isolated child process."""
    if str(_PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(_PROJECT_ROOT))

    try:
        from sim.adapter import PolicyOverrides
        from sim.benchmark import evaluate_calibration_fit, run_crn_ablation
        from sim.world_model import load_calibration_profile

        preset_code = str(payload.get("preset_code") or "light_721").strip()
        raw_forb = payload.get("forbidden")
        forbidden = tuple(str(x).strip() for x in raw_forb if str(x).strip()) if raw_forb is not None else None
        lang = str(payload.get("lang") or "cn")
        n_runs = max(2, int(payload.get("n_runs") or 200))
        seed = int(payload.get("seed", 42))
        workers = max(1, int(payload.get("workers", 1)))
        evaluate_fit = bool(payload.get("evaluate_fit", True))

        base_kw = dict(payload.get("baseline_overrides") or {})
        cand_kw = dict(payload.get("candidate_overrides") or {})
        base_ov = PolicyOverrides().with_updates(**base_kw) if base_kw else PolicyOverrides()
        cand_ov = PolicyOverrides().with_updates(**cand_kw) if cand_kw else PolicyOverrides()

        profile = load_calibration_profile()

        def _on_progress(done: int, total: int) -> None:
            _emit_ipc("progress", done=int(done), total=int(total))

        ablation = run_crn_ablation(
            preset_code,
            baseline_overrides=base_ov,
            candidate_overrides=cand_ov,
            n_runs=n_runs,
            seed=seed,
            progress_cb=_on_progress,
            forbidden=forbidden,
            lang=lang,
            calibration_profile=profile,
            workers=workers,
        )

        result_dict = ablation.to_dict()
        if evaluate_fit:
            fit_target = ablation.candidate if cand_ov == PolicyOverrides() else ablation.baseline
            fit_report = evaluate_calibration_fit(fit_target, profile)
            result_dict["calibration_fit"] = fit_report.to_dict()

        _emit_ipc("result", data=result_dict)
        return 0
    except Exception as exc:
        _emit_ipc("error", message=f"{type(exc).__name__}: {exc}", traceback=traceback.format_exc())
        return 1


def _worker_main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
        except Exception:
            pass
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", line_buffering=True)
        except Exception:
            pass

    parser = argparse.ArgumentParser(description="AutoTowerEX Isolated CRN Simulator Worker")
    parser.add_argument("--stdin", action="store_true", help="Read JSON request payload from stdin")
    parser.add_argument("--payload", default="", help="Inline JSON request payload")
    args = parser.parse_args(argv)

    try:
        if args.stdin:
            raw = sys.stdin.read()
        elif args.payload:
            raw = args.payload
        else:
            raw = "{}"
        payload = json.loads(raw or "{}")
    except Exception as exc:
        _emit_ipc("error", message=f"Invalid simulator payload: {exc}")
        return 2

    return _run_worker_payload(payload)


# Only import PySide6 when imported as a Qt module (child worker stays lean & headless!)
if __name__ != "__main__":
    from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, Signal

    class SimSubprocessRunner(QObject):
        """Qt controller managing one isolated ``QProcess`` simulator run at a time."""

        started = Signal()
        progress = Signal(int, int)
        finished = Signal(dict)
        failed = Signal(str)
        cancelled = Signal()

        def __init__(self, parent: QObject | None = None, project_root: Path | None = None) -> None:
            super().__init__(parent)
            self._root = Path(project_root) if project_root is not None else _PROJECT_ROOT
            self._proc: QProcess | None = None
            self._stdout_buf: str = ""
            self._stderr_chunks: list[str] = []
            self._result_data: dict[str, Any] | None = None
            self._error_msg: str = ""
            self._cancel_requested: bool = False

        def is_running(self) -> bool:
            return (
                self._proc is not None
                and self._proc.state() != QProcess.ProcessState.NotRunning
            )

        def start(self, request: SimRunRequest | dict[str, Any]) -> bool:
            """Launch an isolated child Python process for the given CRN request."""
            if self.is_running():
                return False

            payload = request.to_payload() if isinstance(request, SimRunRequest) else dict(request)
            self._stdout_buf = ""
            self._stderr_chunks = []
            self._result_data = None
            self._error_msg = ""
            self._cancel_requested = False

            proc = QProcess(self)
            proc.setWorkingDirectory(str(self._root))

            env = QProcessEnvironment.systemEnvironment()
            env.insert("PYTHONUTF8", "1")
            env.insert("PYTHONUNBUFFERED", "1")
            existing_pp = env.value("PYTHONPATH", "")
            root_str = str(self._root)
            if root_str not in existing_pp.split(os.pathsep):
                new_pp = f"{root_str}{os.pathsep}{existing_pp}" if existing_pp else root_str
                env.insert("PYTHONPATH", new_pp)
            proc.setProcessEnvironment(env)

            proc.readyReadStandardOutput.connect(self._on_stdout)
            proc.readyReadStandardError.connect(self._on_stderr)
            proc.finished.connect(self._on_finished)
            proc.errorOccurred.connect(self._on_error)

            self._proc = proc
            worker_exe = sys.executable
            if sys.platform == "win32" and Path(worker_exe).name.lower() == "pythonw.exe":
                sibling_py = Path(worker_exe).with_name("python.exe")
                if sibling_py.is_file():
                    worker_exe = str(sibling_py)
            worker_script = self._root / "gui" / "widgets" / "sim_worker.py"
            if worker_script.is_file():
                worker_args = ["-u", str(worker_script), "--stdin"]
            else:
                worker_args = ["-u", "-m", "gui.widgets.sim_worker", "--stdin"]
            proc.start(worker_exe, worker_args)
            if not proc.waitForStarted(5000):
                err = proc.errorString() or "无法启动离线模拟子进程"
                self._cleanup_proc()
                self.failed.emit(err)
                return False

            raw_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            proc.write(raw_bytes)
            proc.closeWriteChannel()
            self.started.emit()
            return True

        def cancel(self) -> None:
            """Immediately terminate the active simulator child process."""
            if self._proc is None:
                return
            self._cancel_requested = True
            proc = self._proc
            if proc.state() != QProcess.ProcessState.NotRunning:
                proc.kill()
                proc.waitForFinished(1500)

        def _cleanup_proc(self) -> None:
            proc = self._proc
            self._proc = None
            if proc is not None:
                try:
                    proc.readyReadStandardOutput.disconnect()
                    proc.readyReadStandardError.disconnect()
                    proc.finished.disconnect()
                    proc.errorOccurred.disconnect()
                except Exception:
                    pass
                proc.deleteLater()

        def _parse_stdout_lines(self) -> None:
            while "\n" in self._stdout_buf:
                line, self._stdout_buf = self._stdout_buf.split("\n", 1)
                line = line.strip()
                if not line.startswith(_JSON_MARKER):
                    continue
                raw = line[len(_JSON_MARKER) :]
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                mtype = msg.get("type")
                if mtype == "progress":
                    self.progress.emit(int(msg.get("done", 0)), int(msg.get("total", 1)))
                elif mtype == "result":
                    data = msg.get("data")
                    if isinstance(data, dict):
                        self._result_data = data
                elif mtype == "error":
                    self._error_msg = str(msg.get("message") or "模拟器运行出错")

        def _on_stdout(self) -> None:
            if self._proc is None:
                return
            chunk = bytes(self._proc.readAllStandardOutput()).decode("utf-8", errors="replace")
            if chunk:
                self._stdout_buf += chunk
                self._parse_stdout_lines()

        def _on_stderr(self) -> None:
            if self._proc is None:
                return
            chunk = bytes(self._proc.readAllStandardError()).decode("utf-8", errors="replace")
            if chunk:
                self._stderr_chunks.append(chunk)

        def _on_error(self, proc_error: QProcess.ProcessError) -> None:
            if self._cancel_requested:
                return
            if proc_error == QProcess.ProcessError.FailedToStart:
                self._error_msg = "离线模拟子进程启动失败"

        def _on_finished(self, exit_code: int, exit_status: QProcess.ExitStatus) -> None:
            self._on_stdout()
            self._on_stderr()
            if self._stdout_buf.strip():
                self._stdout_buf += "\n"
                self._parse_stdout_lines()

            was_cancelled = self._cancel_requested
            result = self._result_data
            err_msg = self._error_msg
            stderr_tail = "".join(self._stderr_chunks).strip()[-400:]
            self._cleanup_proc()

            if was_cancelled:
                self.cancelled.emit()
                return

            if result is not None and exit_code == 0:
                self.finished.emit(result)
                return

            if not err_msg:
                err_msg = stderr_tail or f"离线模拟子进程异常退出 (code={exit_code})"
            self.failed.emit(err_msg)


if __name__ == "__main__":
    raise SystemExit(_worker_main())
