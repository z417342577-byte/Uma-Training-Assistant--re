from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _worker_python() -> Path | None:
    override = os.environ.get("UMA_SKILL_OCR_WORKER_PYTHON")
    candidates = []
    if override:
        candidates.append(Path(override).expanduser().resolve())
    candidates.extend(
        (
            ROOT / "runtime" / "ocr-worker" / "Scripts" / "python.exe",
            ROOT / "runtime" / "ocr-bench" / "rapid" / "Scripts" / "python.exe",
        )
    )
    return next((candidate for candidate in candidates if candidate.is_file()), None)


def _reexec_in_worker(arguments: list[str]) -> int | None:
    worker_python = _worker_python()
    if worker_python is None:
        return None
    if Path(sys.executable).resolve() == worker_python.resolve():
        return None
    environment = os.environ.copy()
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    src_root = str(ROOT / "src")
    existing = environment.get("PYTHONPATH", "")
    environment["PYTHONPATH"] = (
        src_root + os.pathsep + existing if existing else src_root
    )
    return subprocess.call(
        [str(worker_python), "-X", "utf8", str(Path(__file__).resolve()), *arguments],
        cwd=str(ROOT),
        env=environment,
    )


if __name__ == "__main__":
    arguments = sys.argv[1:]
    if "--manifest" not in arguments:
        arguments = [
            "--manifest",
            str(ROOT / "resources" / "ocr" / "skill_refiner_manifest.json"),
            *arguments,
        ]
    delegated = _reexec_in_worker(arguments)
    if delegated is not None:
        raise SystemExit(delegated)
    if _worker_python() is None:
        print(
            "未找到 OCR Worker Python；请先运行 scripts\\setup_ocr_worker_env.ps1，"
            "或设置 UMA_SKILL_OCR_WORKER_PYTHON。",
            file=sys.stderr,
        )
        raise SystemExit(2)
    sys.path.insert(0, str(ROOT / "src"))
    from uma_assistant.ocr_worker.selfcheck import main

    raise SystemExit(main(arguments))
