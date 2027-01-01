from __future__ import annotations

import base64
import json
import os
import queue
import subprocess
import threading
import time
import uuid
from collections import deque
from dataclasses import replace
from pathlib import Path
from typing import Any

from uma_assistant.recognition.skill_refiner import (
    SkillRefinementRequest,
    SkillRefinementResult,
)
from uma_assistant.runtime.paths import AppPaths
from uma_assistant.runtime.resources import bundled_resources_directory
from uma_assistant.runtime.subprocess_utils import silent_windows_subprocess_kwargs


class WorkerSkillNameRefiner:
    """Supervise a separate local OCR worker process over a JSON-line pipe."""

    def __init__(
        self,
        *,
        python_executable: str | Path,
        manifest_path: str | Path,
        package_root: str | Path | None = None,
        request_timeout_seconds: float = 2.5,
        startup_timeout_seconds: float = 12.0,
        idle_timeout_seconds: float = 300.0,
        max_consecutive_failures: int = 3,
        circuit_cooldown_seconds: float = 30.0,
        threads: int = 2,
        popen_factory=subprocess.Popen,
    ) -> None:
        self.python_executable = Path(python_executable).expanduser().resolve()
        self.manifest_path = Path(manifest_path).expanduser().resolve()
        self.package_root = Path(package_root).expanduser().resolve() if package_root else None
        self.request_timeout_seconds = max(0.05, float(request_timeout_seconds))
        self.startup_timeout_seconds = max(0.05, float(startup_timeout_seconds))
        self.idle_timeout_seconds = max(0.0, float(idle_timeout_seconds))
        self.max_consecutive_failures = max(1, int(max_consecutive_failures))
        self.circuit_cooldown_seconds = max(0.0, float(circuit_cooldown_seconds))
        self.threads = max(1, min(4, int(threads)))
        self._popen_factory = popen_factory
        self._lock = threading.RLock()
        self._process: subprocess.Popen[str] | None = None
        self._responses: queue.Queue[dict[str, Any]] = queue.Queue()
        self._ready = threading.Event()
        self._stop_monitor = threading.Event()
        self._monitor_thread: threading.Thread | None = None
        self._reader_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._stderr_tail: deque[str] = deque(maxlen=30)
        self._startup_error = ""
        self._last_failure_message = ""
        self._ready_model_version = ""
        self._last_used = 0.0
        self._in_flight = False
        self._consecutive_failures = 0
        self._circuit_open_until = 0.0
        self._closed = False

    @property
    def running(self) -> bool:
        process = self._process
        return process is not None and process.poll() is None

    @property
    def consecutive_failures(self) -> int:
        return self._consecutive_failures

    @property
    def circuit_open(self) -> bool:
        return time.monotonic() < self._circuit_open_until

    def _worker_environment(self) -> dict[str, str]:
        environment = os.environ.copy()
        environment["PYTHONUTF8"] = "1"
        environment["PYTHONIOENCODING"] = "utf-8"
        paths: list[str] = []
        if self.package_root is not None:
            paths.append(str(self.package_root))
        existing = environment.get("PYTHONPATH", "")
        if existing:
            paths.append(existing)
        environment["PYTHONPATH"] = os.pathsep.join(paths)
        return environment

    def _read_stdout(self, process: subprocess.Popen[str]) -> None:
        try:
            assert process.stdout is not None
            for raw_line in process.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    self._stderr_tail.append(f"invalid worker stdout: {line[:300]}")
                    continue
                event = payload.get("event")
                if event == "ready":
                    self._ready_model_version = str(payload.get("model_version") or "")
                    self._ready.set()
                elif event == "startup_error":
                    self._startup_error = str(payload.get("error") or "worker startup failed")
                    self._ready.set()
                else:
                    self._responses.put(payload)
        finally:
            self._responses.put({"event": "eof"})

    def _read_stderr(self, process: subprocess.Popen[str]) -> None:
        try:
            assert process.stderr is not None
            for line in process.stderr:
                stripped = line.strip()
                if stripped:
                    self._stderr_tail.append(stripped[:500])
        except Exception:
            return

    def _start_process(self) -> bool:
        if self.running:
            return True
        if not self.python_executable.is_file():
            self._record_failure(f"worker python not found: {self.python_executable}")
            return False
        if not self.manifest_path.is_file():
            self._record_failure(f"skill OCR manifest not found: {self.manifest_path}")
            return False
        self._responses = queue.Queue()
        self._ready.clear()
        self._startup_error = ""
        self._ready_model_version = ""
        self._stderr_tail.clear()
        command = [
            str(self.python_executable),
            "-u",
            "-m",
            "uma_assistant.ocr_worker",
            "--manifest",
            str(self.manifest_path),
            "--threads",
            str(self.threads),
        ]
        try:
            process = self._popen_factory(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=self._worker_environment(),
                cwd=str(self.package_root) if self.package_root else None,
                **silent_windows_subprocess_kwargs(),
            )
        except Exception as exc:
            self._record_failure(f"unable to launch OCR worker: {type(exc).__name__}: {exc}")
            return False
        self._process = process
        self._reader_thread = threading.Thread(
            target=self._read_stdout,
            args=(process,),
            name="uma-skill-ocr-stdout",
            daemon=True,
        )
        self._stderr_thread = threading.Thread(
            target=self._read_stderr,
            args=(process,),
            name="uma-skill-ocr-stderr",
            daemon=True,
        )
        self._reader_thread.start()
        self._stderr_thread.start()
        if not self._ready.wait(self.startup_timeout_seconds):
            self._stop_process()
            self._record_failure("OCR worker startup timed out")
            return False
        if self._startup_error or not self.running:
            detail = self._startup_error or self._latest_stderr() or "worker exited during startup"
            self._stop_process()
            self._record_failure(detail)
            return False
        self._start_idle_monitor()
        return True

    def _start_idle_monitor(self) -> None:
        if self.idle_timeout_seconds <= 0.0:
            return
        if self._monitor_thread is not None and self._monitor_thread.is_alive():
            return
        self._stop_monitor.clear()
        self._monitor_thread = threading.Thread(
            target=self._idle_loop,
            name="uma-skill-ocr-idle",
            daemon=True,
        )
        self._monitor_thread.start()

    def _idle_loop(self) -> None:
        interval = min(max(self.idle_timeout_seconds / 2.0, 0.02), 10.0)
        while not self._stop_monitor.wait(interval):
            with self._lock:
                if self._closed or self._process is None:
                    return
                if self._in_flight:
                    continue
                idle = time.monotonic() - self._last_used
                if idle >= self.idle_timeout_seconds:
                    self._stop_process()
                    return

    def _latest_stderr(self) -> str:
        if not self._stderr_tail:
            return ""
        return " | ".join(self._stderr_tail)[-900:]

    def _stop_process(self) -> None:
        process = self._process
        self._process = None
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()
        except Exception:
            pass
        if process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=1.0)
            except Exception:
                try:
                    process.kill()
                    process.wait(timeout=1.0)
                except Exception:
                    pass
        for stream in (process.stdout, process.stderr):
            try:
                if stream is not None:
                    stream.close()
            except Exception:
                pass

    def _record_failure(self, message: str) -> SkillRefinementResult:
        self._last_failure_message = str(message or "OCR worker failure")
        self._consecutive_failures += 1
        if self._consecutive_failures >= self.max_consecutive_failures:
            self._circuit_open_until = time.monotonic() + self.circuit_cooldown_seconds
        return SkillRefinementResult(status="error", error=message)

    def _failure(self, message: str) -> SkillRefinementResult:
        self._stop_process()
        return self._record_failure(message)

    def refine(self, request: SkillRefinementRequest) -> SkillRefinementResult:
        with self._lock:
            started_at = time.monotonic()
            if self._closed:
                return SkillRefinementResult(status="error", error="OCR worker client is closed")
            now = time.monotonic()
            if now < self._circuit_open_until:
                return SkillRefinementResult(
                    status="error",
                    error="OCR worker circuit is open after repeated failures",
                )
            if (
                self._process is not None
                and self.idle_timeout_seconds > 0.0
                and now - self._last_used >= self.idle_timeout_seconds
            ):
                self._stop_process()
            if not self._start_process():
                return SkillRefinementResult(
                    status="error",
                    error=self._last_failure_message or "OCR worker failed to start",
                )
            assert self._process is not None and self._process.stdin is not None
            request_id = uuid.uuid4().hex
            message = {
                "id": request_id,
                "request": {
                    "crop_png_b64": base64.b64encode(request.crop_png).decode("ascii"),
                    "image_width": int(request.image_width),
                    "image_height": int(request.image_height),
                    "page_type": request.page_type,
                    "source_hash": request.source_hash,
                },
            }
            self._in_flight = True
            self._last_used = time.monotonic()
            try:
                self._process.stdin.write(
                    json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"
                )
                self._process.stdin.flush()
                deadline = time.monotonic() + self.request_timeout_seconds
                response: dict[str, Any] | None = None
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0.0:
                        break
                    try:
                        item = self._responses.get(timeout=remaining)
                    except queue.Empty:
                        break
                    if item.get("event") == "eof":
                        response = item
                        break
                    if str(item.get("id") or "") == request_id:
                        response = item
                        break
                if response is None:
                    return self._failure("OCR worker request timed out")
                if response.get("event") == "eof":
                    return self._failure(
                        self._latest_stderr() or "OCR worker exited during request"
                    )
                if not response.get("ok"):
                    return self._failure(str(response.get("error") or "OCR worker request failed"))
                result = self._decode_result(response.get("result") or {})
                self._consecutive_failures = 0
                self._circuit_open_until = 0.0
                self._last_used = time.monotonic()
                return replace(
                    result,
                    total_elapsed_ms=(self._last_used - started_at) * 1000.0,
                )
            except Exception as exc:
                return self._failure(f"OCR worker communication failed: {type(exc).__name__}: {exc}")
            finally:
                self._in_flight = False

    @staticmethod
    def _decode_result(payload: dict[str, Any]) -> SkillRefinementResult:
        probabilities: list[tuple[str, float]] = []
        for item in payload.get("symbol_probabilities") or ():
            if isinstance(item, (list, tuple)) and len(item) == 2:
                probabilities.append((str(item[0]), float(item[1])))
        return SkillRefinementResult(
            status=str(payload.get("status") or "error"),
            candidates=tuple(str(item) for item in payload.get("candidates") or ()),
            raw_text=str(payload.get("raw_text") or ""),
            body_text=str(payload.get("body_text") or ""),
            symbol=str(payload.get("symbol") or "none"),
            symbol_confidence=float(payload.get("symbol_confidence") or 0.0),
            symbol_probabilities=tuple(probabilities),
            text_confidence=float(payload.get("text_confidence") or 0.0),
            model_version=str(payload.get("model_version") or ""),
            elapsed_ms=float(payload.get("elapsed_ms") or 0.0),
            total_elapsed_ms=float(payload.get("total_elapsed_ms") or 0.0),
            quality_flags=tuple(str(item) for item in payload.get("quality_flags") or ()),
            error=str(payload.get("error") or ""),
        )

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._stop_monitor.set()
            self._stop_process()


def _resolve_package_root(paths: AppPaths, resources: Path | None) -> Path | None:
    override = os.environ.get("UMA_SKILL_OCR_PACKAGE_ROOT")
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override).expanduser().resolve())
    if resources is not None:
        application_root = resources.parent
        candidates.extend(
            (
                application_root / "app",
                application_root / "src",
            )
        )
    application_root = paths.application_root
    if application_root is not None:
        candidates.extend(
            (
                application_root / "app",
                application_root / "src",
            )
        )
    candidates.append(Path(__file__).resolve().parents[2])
    for candidate in candidates:
        if (candidate / "uma_assistant" / "ocr_worker").is_dir():
            return candidate
    return None


def _resolve_manifest(paths: AppPaths) -> Path | None:
    override = os.environ.get("UMA_SKILL_OCR_MANIFEST")
    if override:
        candidate = Path(override).expanduser().resolve()
        return candidate if candidate.is_file() else None
    resources = bundled_resources_directory()
    if resources is not None:
        candidate = resources / "ocr" / "skill_refiner_manifest.json"
        if candidate.is_file():
            return candidate
    application_root = paths.application_root
    if application_root is not None:
        candidate = application_root / "resources" / "ocr" / "skill_refiner_manifest.json"
        if candidate.is_file():
            return candidate
    return None


def _resolve_worker_python(paths: AppPaths) -> Path | None:
    override = os.environ.get("UMA_SKILL_OCR_WORKER_PYTHON")
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override).expanduser().resolve())
    runtime_root = paths.runtime_dir
    candidates.extend(
        (
            runtime_root / "ocr-worker" / "Scripts" / "python.exe",
            runtime_root / "ocr-worker" / "python" / "python.exe",
            runtime_root / "ocr-worker" / "python.exe",
            runtime_root / "ocr-bench" / "rapid" / "Scripts" / "python.exe",
        )
    )
    if paths.application_root is not None:
        repo_runtime = paths.application_root / "runtime"
        candidates.extend(
            (
                repo_runtime / "ocr-worker" / "Scripts" / "python.exe",
                repo_runtime / "ocr-bench" / "rapid" / "Scripts" / "python.exe",
            )
        )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def create_skill_name_refiner(
    paths: AppPaths | None = None,
    *,
    request_timeout_seconds: float = 2.5,
    idle_timeout_seconds: float = 300.0,
) -> WorkerSkillNameRefiner | None:
    resolved_paths = paths or AppPaths.discover()
    manifest = _resolve_manifest(resolved_paths)
    worker_python = _resolve_worker_python(resolved_paths)
    if manifest is None or worker_python is None:
        return None
    package_root = _resolve_package_root(resolved_paths, manifest.parent.parent)
    return WorkerSkillNameRefiner(
        python_executable=worker_python,
        manifest_path=manifest,
        package_root=package_root,
        request_timeout_seconds=request_timeout_seconds,
        idle_timeout_seconds=idle_timeout_seconds,
    )
