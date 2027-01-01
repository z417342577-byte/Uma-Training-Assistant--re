from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = (len(ordered) - 1) * max(0.0, min(1.0, fraction))
    lower = int(index)
    upper = min(len(ordered) - 1, lower + 1)
    weight = index - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def main() -> int:
    parser = argparse.ArgumentParser(description="Aggregate skill OCR shadow/gray rollout events")
    parser.add_argument("events", help="events.jsonl file or logs directory")
    parser.add_argument("--output")
    args = parser.parse_args()

    source = Path(args.events).expanduser().resolve()
    files = sorted(source.glob("events.jsonl*")) if source.is_dir() else [source]
    counts: Counter[str] = Counter()
    worker_elapsed: list[float] = []
    total_elapsed: list[float] = []
    symbol_confidence: list[float] = []
    model_versions: Counter[str] = Counter()
    low_confidence = 0
    for file_path in files:
        if not file_path.is_file():
            continue
        with file_path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                kind = str(entry.get("kind") or "")
                if not kind.startswith("task.skill_reader.name_refiner_"):
                    continue
                counts[kind.rsplit(".", 1)[-1]] += 1
                details = entry.get("details") or {}
                if details.get("elapsed_ms") is not None:
                    worker_elapsed.append(float(details["elapsed_ms"]))
                if details.get("total_elapsed_ms") is not None:
                    total_elapsed.append(float(details["total_elapsed_ms"]))
                if details.get("symbol_confidence") is not None:
                    symbol_confidence.append(float(details["symbol_confidence"]))
                if details.get("model_version"):
                    model_versions[str(details["model_version"])] += 1
                flags = details.get("quality_flags") or []
                if "low_symbol_confidence" in flags or "low_text_confidence" in flags:
                    low_confidence += 1

    calls = sum(counts.values())
    accepted = counts["name_refiner_applied"] + counts["name_refiner_shadow"]
    skipped = counts["name_refiner_rejected"] + counts["name_refiner_failed"]
    report = {
        "schema": "uma.skill_ocr.gray_report.v1",
        "calls": calls,
        "counts": dict(counts),
        "accepted_rate": accepted / calls if calls else 0.0,
        "safe_skip_rate": skipped / calls if calls else 0.0,
        "low_confidence_count": low_confidence,
        "worker_elapsed_ms": {
            "p50": percentile(worker_elapsed, 0.50),
            "p95": percentile(worker_elapsed, 0.95),
            "max": max(worker_elapsed, default=0.0),
        },
        "total_elapsed_ms": {
            "p50": percentile(total_elapsed, 0.50),
            "p95": percentile(total_elapsed, 0.95),
            "max": max(total_elapsed, default=0.0),
        },
        "symbol_confidence": {
            "min": min(symbol_confidence, default=0.0),
            "p50": percentile(symbol_confidence, 0.50),
        },
        "model_versions": dict(model_versions),
    }
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        output = Path(args.output).expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(payload, encoding="utf-8")
    print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
