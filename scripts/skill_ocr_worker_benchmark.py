from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _worker_python() -> Path | None:
    override = os.environ.get("UMA_SKILL_OCR_WORKER_PYTHON")
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override).expanduser().resolve())
    candidates.extend(
        (
            ROOT / "runtime" / "ocr-worker" / "Scripts" / "python.exe",
            ROOT / "runtime" / "ocr-bench" / "rapid" / "Scripts" / "python.exe",
        )
    )
    return next((candidate for candidate in candidates if candidate.is_file()), None)


def _reexec(arguments: list[str]) -> int | None:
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


def _main(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Run actual OCR Worker chain on frozen skill rows")
    parser.add_argument(
        "--worker-manifest",
        default=str(ROOT / "resources" / "ocr" / "skill_refiner_manifest.json"),
    )
    parser.add_argument("--candidate-model")
    parser.add_argument("--candidate-version", default="symbol-cnn-candidate")
    parser.add_argument(
        "--rows-manifest",
        default=str(ROOT / "reports" / "ocr-benchmark" / "rows_tight_manifest.json"),
    )
    parser.add_argument(
        "--ground-truth",
        default=str(ROOT / "reports" / "ocr-benchmark" / "ground_truth_rows.json"),
    )
    parser.add_argument(
        "--catalog",
        default=str(ROOT / "resources" / "catalog" / "base-catalog.json"),
    )
    parser.add_argument(
        "--corrections",
        default=str(ROOT / "reports" / "ocr-benchmark" / "symbol_label_corrections.json"),
    )
    parser.add_argument("--work-root", default=str(ROOT / "runtime" / "ocr-worker-bench"))
    parser.add_argument("--output")
    args = parser.parse_args(arguments)

    sys.path.insert(0, str(ROOT / "src"))
    from uma_assistant.ocr_training.worker_benchmark import benchmark_worker_pipeline

    report = benchmark_worker_pipeline(
        base_manifest_path=args.worker_manifest,
        rows_manifest_path=args.rows_manifest,
        ground_truth_path=args.ground_truth,
        catalog_path=args.catalog,
        corrections_path=args.corrections,
        candidate_model_path=args.candidate_model,
        candidate_version=args.candidate_version,
        work_root=args.work_root,
    )
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        output = Path(args.output).expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(payload, encoding="utf-8")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    delegated = _reexec(sys.argv[1:])
    if delegated is not None:
        raise SystemExit(delegated)
    if _worker_python() is None:
        print(
            "未找到 OCR Worker Python；请先运行 scripts\\setup_ocr_worker_env.ps1，"
            "或设置 UMA_SKILL_OCR_WORKER_PYTHON。",
            file=sys.stderr,
        )
        raise SystemExit(2)
    raise SystemExit(_main(sys.argv[1:]))
