from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from uma_assistant.ocr_training.benchmark import load_rapid_model_characters
from uma_assistant.ocr_training.catalog_sync import (
    build_catalog_snapshot,
    diff_catalog_snapshots,
    load_skill_names,
)
from uma_assistant.ocr_training.dataset import (
    build_symbol_dataset,
    split_skill_names,
)
from uma_assistant.ocr_training.onnx_export import build_symbol_cnn_onnx
from uma_assistant.ocr_training.registry import ModelRegistry
from uma_assistant.ocr_training.symbol_trainer import (
    classification_metrics,
    predict_symbol_cnn,
    train_symbol_cnn,
)
from uma_assistant.ocr_worker.manifest import sha256_file
from uma_assistant.ocr_worker.symbol_preprocess import SYMBOL_CLASSES


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Offline controlled learning pipeline for the skill OCR symbol model"
    )
    parser.add_argument(
        "--font",
        default=str(ROOT / "reports" / "ocr-benchmark" / "fonts" / "Dynamic01.otf"),
    )
    parser.add_argument(
        "--catalog",
        default=str(ROOT / "resources" / "catalog" / "base-catalog.json"),
    )
    parser.add_argument("--output-root", default=str(ROOT / "runtime" / "ocr-learning"))
    parser.add_argument("--registry-root", default=str(ROOT / "runtime" / "ocr-model-registry"))
    parser.add_argument("--version", default="symbol-cnn-candidate")
    parser.add_argument("--epochs", type=int, default=20)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--seed", type=int, default=20270102)
    parser.add_argument(
        "--candidate-model",
        help="Re-evaluate an existing ONNX candidate instead of retraining",
    )
    parser.add_argument(
        "--manifest",
        default=str(ROOT / "reports" / "ocr-benchmark" / "rows_tight_manifest.json"),
    )
    parser.add_argument(
        "--ground-truth",
        default=str(ROOT / "reports" / "ocr-benchmark" / "ground_truth_rows.json"),
    )
    parser.add_argument(
        "--corrections",
        default=str(ROOT / "reports" / "ocr-benchmark" / "symbol_label_corrections.json"),
    )
    parser.add_argument("--promote", action="store_true")
    parser.add_argument(
        "--publish-model",
        default=str(ROOT / "resources" / "ocr" / "models" / "symbol" / "symbol-cnn.onnx"),
    )
    parser.add_argument(
        "--publish-manifest",
        default=str(ROOT / "resources" / "ocr" / "skill_refiner_manifest.json"),
    )
    args = parser.parse_args()

    output_root = Path(args.output_root).expanduser().resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    catalog_path = Path(args.catalog).expanduser().resolve()
    font_path = Path(args.font).expanduser().resolve()

    snapshot_path = output_root / "catalog-sync.json"
    previous_snapshot = (
        json.loads(snapshot_path.read_text(encoding="utf-8"))
        if snapshot_path.is_file()
        else None
    )
    current_snapshot = build_catalog_snapshot(catalog_path, font_path)
    rapid_model = ROOT / "resources" / "ocr" / "models" / "rapid" / "japan_PP-OCRv4_rec_mobile.onnx"
    supported_characters = load_rapid_model_characters(rapid_model)
    supported_characters.update(SYMBOL_CLASSES)
    sync_diff = diff_catalog_snapshots(
        previous_snapshot,
        current_snapshot,
        supported_characters=supported_characters,
    )
    diff_summary = {
        "added_skills_count": len(sync_diff.added_skills),
        "removed_skills_count": len(sync_diff.removed_skills),
        "added_characters_count": len(sync_diff.added_characters),
        "added_skills_sample": list(sync_diff.added_skills[:20]),
        "removed_skills_sample": list(sync_diff.removed_skills[:20]),
        "added_characters_sample": list(sync_diff.added_characters[:40]),
        "catalog_changed": sync_diff.catalog_changed,
        "font_changed": sync_diff.font_changed,
        "requires_vocab_expansion": sync_diff.requires_vocab_expansion,
    }
    snapshot_path.write_text(
        json.dumps(current_snapshot, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    model_path = output_root / f"{args.version}.onnx"
    metadata = {
        "version": args.version,
        "classes": list(SYMBOL_CLASSES),
        "input_size": 28,
        "font_sha256": sha256_file(font_path),
        "catalog_sha256": sha256_file(catalog_path),
        "catalog_diff": diff_summary,
    }
    if args.candidate_model:
        candidate_source = Path(args.candidate_model).expanduser().resolve()
        if not candidate_source.is_file():
            raise FileNotFoundError(f"candidate model not found: {candidate_source}")
        model_bytes = candidate_source.read_bytes()
        model_path.write_bytes(model_bytes)
        metadata["source_candidate"] = str(candidate_source)
    else:
        _version, _source, names = load_skill_names(catalog_path)
        training_names, validation_names = split_skill_names(names, seed=args.seed)
        train_x, train_y, train_meta = build_symbol_dataset(
            training_names,
            font_path,
            repeats=args.repeats,
            seed=args.seed,
        )
        val_x, val_y, val_meta = build_symbol_dataset(
            validation_names,
            font_path,
            repeats=max(2, args.repeats - 2),
            seed=args.seed + 1000,
        )
        weights = train_symbol_cnn(
            train_x,
            train_y,
            epochs=args.epochs,
            seed=args.seed,
        )
        model_bytes = build_symbol_cnn_onnx(weights)
        model_path.write_bytes(model_bytes)
        metadata["dataset"] = {"training": train_meta, "validation": val_meta}
        metadata["synthetic_metrics"] = {
            "training": classification_metrics(predict_symbol_cnn(weights, train_x), train_y),
            "validation": classification_metrics(predict_symbol_cnn(weights, val_x), val_y),
        }
    registry = ModelRegistry(args.registry_root)
    if str(registry.snapshot().get("active_version") or "") == args.version:
        raise ValueError("candidate version must differ from the active version")
    record = registry.stage_candidate(model_bytes, metadata, version=args.version)

    candidate_model = model_path
    benchmark_work_root = output_root / "worker-benchmark-work"
    benchmark_script = ROOT / "scripts" / "skill_ocr_worker_benchmark.py"

    def run_worker_benchmark(
        output_path: Path,
        *,
        candidate_model: Path | None = None,
        candidate_version: str | None = None,
    ) -> dict[str, object]:
        command = [
            sys.executable,
            "-X",
            "utf8",
            str(benchmark_script),
            "--worker-manifest",
            str(args.publish_manifest),
            "--rows-manifest",
            str(args.manifest),
            "--ground-truth",
            str(args.ground_truth),
            "--catalog",
            str(catalog_path),
            "--corrections",
            str(args.corrections),
            "--work-root",
            str(benchmark_work_root),
            "--output",
            str(output_path),
        ]
        if candidate_model is not None:
            command.extend(("--candidate-model", str(candidate_model)))
        if candidate_version:
            command.extend(("--candidate-version", candidate_version))
        completed = subprocess.run(
            command,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        if completed.returncode != 0:
            raise RuntimeError(
                "Worker batch regression failed:\n"
                f"stdout: {completed.stdout[-1000:]}\n"
                f"stderr: {completed.stderr[-1000:]}"
            )
        return json.loads(output_path.read_text(encoding="utf-8"))

    candidate_report = run_worker_benchmark(
        output_root / f"{args.version}-evaluation.json",
        candidate_model=candidate_model,
        candidate_version=args.version,
    )
    evaluation_path = output_root / f"{args.version}-evaluation.json"
    metrics = dict(candidate_report["summary"])
    metrics["requires_vocab_expansion"] = sync_diff.requires_vocab_expansion
    registry_snapshot = registry.snapshot()
    active_version = str(registry_snapshot.get("active_version") or "")
    baseline_report = run_worker_benchmark(
        output_root / f"{args.version}-baseline-evaluation.json",
    )
    baseline = dict(baseline_report["summary"])
    baseline_path = output_root / f"{args.version}-baseline-evaluation.json"
    accepted, reasons = registry.evaluate_promotion(metrics, baseline=baseline)
    promotion: dict[str, object] = {
        "requested": bool(args.promote),
        "accepted": accepted,
        "reasons": list(reasons),
        "active_version": active_version,
    }
    if args.promote:
        decision = registry.promote(
            args.version,
            metrics,
            target_model_path=args.publish_model,
            manifest_path=args.publish_manifest,
            baseline=baseline,
        )
        promotion.update(
            {
                "accepted": decision.accepted,
                "reasons": list(decision.reasons),
                "active_version": decision.active_version,
                "previous_version": decision.previous_version,
                "published_model": args.publish_model if decision.accepted else "",
                "published_manifest": args.publish_manifest if decision.accepted else "",
            }
        )
    result = {
        "schema": "uma.skill_ocr.learning_result.v1",
        "version": args.version,
        "candidate": record,
        "catalog_diff": diff_summary,
        "benchmark_summary": metrics,
        "baseline_summary": baseline,
        "promotion": promotion,
        "evaluation_path": str(evaluation_path),
        "baseline_evaluation_path": str(baseline_path),
    }
    result_path = output_root / f"{args.version}-result.json"
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    # The full Worker regression needs RapidOCR/ONNX Runtime; re-exec into the
    # local Worker interpreter when the pipeline is launched from base .venv.
    from _worker_python_dispatch import delegate_to_worker_python, find_worker_python

    delegated = delegate_to_worker_python(__file__, sys.argv[1:])
    if delegated is not None:
        raise SystemExit(delegated)
    if find_worker_python(ROOT) is None:
        print(
            "未找到 OCR Worker Python；请先运行 scripts\\setup_ocr_worker_env.ps1，"
            "或设置 UMA_SKILL_OCR_WORKER_PYTHON。",
            file=sys.stderr,
        )
        raise SystemExit(2)
    raise SystemExit(main())
