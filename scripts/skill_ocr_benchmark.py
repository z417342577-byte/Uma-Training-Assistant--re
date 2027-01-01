from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from uma_assistant.ocr_training.benchmark import (
    benchmark_symbol_pipeline,
    load_ort_symbol_predictor,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Score RapidOCR + symbol model on frozen rows")
    parser.add_argument("--manifest", default=str(ROOT / "reports" / "ocr-benchmark" / "rows_tight_manifest.json"))
    parser.add_argument("--ground-truth", default=str(ROOT / "reports" / "ocr-benchmark" / "ground_truth_rows.json"))
    parser.add_argument("--rapid-results", default=str(ROOT / "reports" / "ocr-benchmark" / "results_rapid_tight_raw.json"))
    parser.add_argument("--catalog", default=str(ROOT / "resources" / "catalog" / "base-catalog.json"))
    parser.add_argument("--symbol-model", required=True)
    parser.add_argument("--corrections")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    predictor = load_ort_symbol_predictor(args.symbol_model, threads=2)
    report = benchmark_symbol_pipeline(
        manifest_path=args.manifest,
        ground_truth_path=args.ground_truth,
        rapid_results_path=args.rapid_results,
        catalog_path=args.catalog,
        symbol_predictor=predictor,
        corrections_path=args.corrections,
    )
    output = Path(args.output).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
