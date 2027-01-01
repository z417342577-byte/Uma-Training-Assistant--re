from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from uma_assistant.ocr_training.catalog_sync import load_skill_names
from uma_assistant.ocr_training.dataset import (
    build_symbol_dataset,
    split_skill_names,
)
from uma_assistant.ocr_training.onnx_export import build_symbol_cnn_onnx
from uma_assistant.ocr_training.symbol_trainer import (
    classification_metrics,
    predict_symbol_cnn,
    train_symbol_cnn,
)
from uma_assistant.ocr_worker.manifest import sha256_file
from uma_assistant.ocr_worker.symbol_preprocess import SYMBOL_CLASSES


def main() -> int:
    parser = argparse.ArgumentParser(description="Train local four-class skill symbol CNN")
    parser.add_argument(
        "--font",
        default=str(ROOT / "reports" / "ocr-benchmark" / "fonts" / "Dynamic01.otf"),
    )
    parser.add_argument(
        "--catalog",
        default=str(ROOT / "resources" / "catalog" / "base-catalog.json"),
    )
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--version", default="symbol-cnn-v1")
    parser.add_argument("--epochs", type=int, default=20)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--seed", type=int, default=20270102)
    parser.add_argument("--validation-ratio", type=float, default=0.12)
    args = parser.parse_args()

    catalog_path = Path(args.catalog).expanduser().resolve()
    font_path = Path(args.font).expanduser().resolve()
    _version, _source, names = load_skill_names(catalog_path)
    training_names, validation_names = split_skill_names(
        names,
        validation_ratio=args.validation_ratio,
        seed=args.seed,
    )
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

    def progress(epoch: int, accuracy: float) -> None:
        print(f"epoch={epoch} train_accuracy={accuracy:.4f}", flush=True)

    weights = train_symbol_cnn(
        train_x,
        train_y,
        epochs=args.epochs,
        seed=args.seed,
        progress=progress,
    )
    train_metrics = classification_metrics(predict_symbol_cnn(weights, train_x), train_y)
    validation_metrics = classification_metrics(predict_symbol_cnn(weights, val_x), val_y)
    onnx_bytes = build_symbol_cnn_onnx(weights)

    output_dir = Path(args.output_dir).expanduser().resolve()
    version_dir = output_dir / args.version
    version_dir.mkdir(parents=True, exist_ok=True)
    model_path = version_dir / "symbol-cnn.onnx"
    model_path.write_bytes(onnx_bytes)
    metadata = {
        "schema": "uma.skill_ocr.symbol_model.v1",
        "version": args.version,
        "model_path": str(model_path),
        "model_sha256": sha256_file(model_path),
        "model_size": model_path.stat().st_size,
        "classes": list(SYMBOL_CLASSES),
        "input_size": 28,
        "preprocessing": "dominant-background-tail-v1",
        "font_sha256": sha256_file(font_path),
        "catalog_sha256": sha256_file(catalog_path),
        "dataset": {
            "training": train_meta,
            "validation": val_meta,
            "training_names": len(training_names),
            "validation_names": len(validation_names),
        },
        "metrics": {
            "training": train_metrics,
            "synthetic_validation": validation_metrics,
        },
    }
    metadata_path = version_dir / "training-metadata.json"
    metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "model_path": str(model_path),
                "model_sha256": metadata["model_sha256"],
                "synthetic_validation_accuracy": validation_metrics["accuracy"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
