from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def find_worker_python(root: Path) -> Path | None:
    override = os.environ.get("UMA_SKILL_OCR_WORKER_PYTHON")
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override).expanduser().resolve())
    candidates.extend(
        (
            root / "runtime" / "ocr-worker" / "Scripts" / "python.exe",
            root / "runtime" / "ocr-bench" / "rapid" / "Scripts" / "python.exe",
        )
    )
    return next((candidate for candidate in candidates if candidate.is_file()), None)


def delegate_to_worker_python(
    script_file: str | Path,
    arguments: list[str],
    *,
    root: Path | None = None,
) -> int | None:
    project_root = root or Path(__file__).resolve().parents[1]
    worker_python = find_worker_python(project_root)
    if worker_python is None:
        return None
    if Path(sys.executable).resolve() == worker_python.resolve():
        return None
    environment = os.environ.copy()
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    src_root = str(project_root / "src")
    existing = environment.get("PYTHONPATH", "")
    environment["PYTHONPATH"] = (
        src_root + os.pathsep + existing if existing else src_root
    )
    return subprocess.call(
        [str(worker_python), "-X", "utf8", str(Path(script_file).resolve()), *arguments],
        cwd=str(project_root),
        env=environment,
    )
