from __future__ import annotations

import json
import time
from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path

import cv2
import numpy as np

from uma_assistant.ocr_worker.symbol_preprocess import (
    SYMBOL_CLASSES,
    preprocess_symbol_tail,
)
from uma_assistant.recognition.skill_refiner import (
    assemble_refinement_candidates,
    skill_name_key,
)


def load_ort_symbol_predictor(
    model_path: str | Path,
    *,
    threads: int = 2,
) -> Callable[[np.ndarray], np.ndarray]:
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = max(1, int(threads))
    options.inter_op_num_threads = 1
    options.enable_cpu_mem_arena = False
    session = ort.InferenceSession(
        str(Path(model_path).resolve()),
        sess_options=options,
        providers=["CPUExecutionProvider"],
    )
    input_name = session.get_inputs()[0].name

    def predict(features: np.ndarray) -> np.ndarray:
        tensor = np.asarray(features, dtype=np.float32).reshape(1, 1, 28, 28)
        return np.asarray(
            session.run(None, {input_name: tensor})[0],
            dtype=np.float32,
        ).reshape(-1)

    return predict


def load_rapid_model_characters(model_path: str | Path) -> set[str]:
    """Read RapidOCR's embedded recognition alphabet without importing RapidOCR."""

    import onnxruntime as ort

    session = ort.InferenceSession(
        str(Path(model_path).resolve()),
        providers=["CPUExecutionProvider"],
    )
    metadata = session.get_modelmeta().custom_metadata_map
    characters = metadata.get("character") or metadata.get("dict") or ""
    if isinstance(characters, bytes):
        characters = characters.decode("utf-8", errors="replace")
    return {character for character in str(characters).splitlines() if character}


def load_label_corrections(path: str | Path | None) -> dict[str, dict[str, str]]:
    if not path:
        return {}
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"label corrections not found: {file_path}")
    raw = json.loads(file_path.read_text(encoding="utf-8-sig"))
    corrections: dict[str, dict[str, str]] = {}
    for row_id, value in raw.items():
        if isinstance(value, str):
            corrections[str(row_id)] = {"symbol": value, "reason": "visual audit"}
        elif isinstance(value, Mapping):
            symbol = str(value.get("symbol") or value.get("corrected_symbol") or "").strip()
            if symbol:
                corrections[str(row_id)] = {
                    "symbol": symbol,
                    "reason": str(value.get("reason") or "visual audit"),
                }
    return corrections


def _replace_trailing_symbol(name: str, symbol: str) -> str:
    return name[:-1] + symbol if name[-1:] in "○◎×" else name + symbol


def _percentile(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    return float(np.percentile(np.asarray(values, dtype=np.float32), percentile))


def benchmark_symbol_pipeline(
    *,
    manifest_path: str | Path,
    ground_truth_path: str | Path,
    rapid_results_path: str | Path,
    catalog_path: str | Path,
    symbol_predictor: Callable[[np.ndarray], np.ndarray],
    corrections_path: str | Path | None = None,
    min_text_confidence: float = 0.35,
    min_symbol_confidence: float = 0.80,
    wrong_lock_confidence: float = 0.80,
) -> dict[str, object]:
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8-sig"))
    ground_truth = json.loads(Path(ground_truth_path).read_text(encoding="utf-8-sig"))["rows"]
    rapid_rows = {
        str(row["row_id"]): row
        for row in json.loads(Path(rapid_results_path).read_text(encoding="utf-8-sig"))["rows"]
    }
    catalog = json.loads(Path(catalog_path).read_text(encoding="utf-8-sig"))
    catalog_names = [
        str(item["canonical_japanese_name"])
        for item in catalog.get("items", ())
        if item.get("category") == "skill"
    ]
    catalog_by_key = {skill_name_key(name): name for name in catalog_names}
    corrections = load_label_corrections(corrections_path)

    counters = Counter()
    confusion = Counter()
    wrong_locks: list[dict[str, object]] = []
    circle_swaps: list[dict[str, object]] = []
    symbol_latencies: list[float] = []
    misses: list[dict[str, object]] = []
    for row in manifest.get("rows", ()):
        row_id = str(row["row_id"])
        truth_entry = ground_truth.get(row_id) or {}
        original_name = str(truth_entry.get("ground_truth") or "")
        in_catalog = bool(truth_entry.get("in_catalog", False))
        correction = corrections.get(row_id)
        visual_name = (
            _replace_trailing_symbol(original_name, correction["symbol"])
            if correction
            else original_name
        )
        expected_symbol = visual_name[-1] if visual_name[-1:] in "○◎×" else "none"
        rapid = rapid_rows.get(row_id) or {}
        raw_text = str(rapid.get("text") or "")
        text_confidence = float(rapid.get("score") or 0.0)
        image = cv2.imread(str(row.get("crop_path") or ""), cv2.IMREAD_COLOR)
        if image is None:
            counters["unreadable_crops"] += 1
            continue
        features, _quality = preprocess_symbol_tail(image)
        started = time.perf_counter()
        probabilities = np.asarray(symbol_predictor(features), dtype=np.float32).reshape(-1)
        symbol_latencies.append((time.perf_counter() - started) * 1000.0)
        if probabilities.shape != (4,):
            raise ValueError(f"symbol predictor returned invalid shape: {probabilities.shape}")
        symbol_index = int(probabilities.argmax())
        predicted_symbol = SYMBOL_CLASSES[symbol_index]
        symbol_confidence = float(probabilities[symbol_index])
        candidates, _body = assemble_refinement_candidates(
            raw_text,
            text_confidence=text_confidence,
            symbol=predicted_symbol,
            symbol_confidence=symbol_confidence,
            min_text_confidence=min_text_confidence,
            min_symbol_confidence=min_symbol_confidence,
        )
        resolved_ids: dict[str, str] = {}
        for candidate in candidates:
            canonical = catalog_by_key.get(skill_name_key(candidate))
            if canonical:
                resolved_ids[skill_name_key(canonical)] = canonical
        resolved_name = next(iter(resolved_ids.values())) if len(resolved_ids) == 1 else ""
        counters["rows"] += 1
        counters["symbol_correct"] += int(predicted_symbol == expected_symbol)
        counters["circle_rows"] += int(expected_symbol in "○◎")
        counters["circle_symbol_correct"] += int(
            expected_symbol in "○◎" and predicted_symbol == expected_symbol
        )
        confusion[(expected_symbol, predicted_symbol)] += 1
        if expected_symbol in "○◎" and predicted_symbol in "○◎" and predicted_symbol != expected_symbol:
            if symbol_confidence >= wrong_lock_confidence:
                circle_swaps.append(
                    {
                        "row_id": row_id,
                        "ground_truth": visual_name,
                        "predicted": predicted_symbol,
                        "confidence": symbol_confidence,
                    }
                )
        expected_key = skill_name_key(visual_name)
        original_key = skill_name_key(original_name)
        if not in_catalog:
            counters["out_of_catalog_rows"] += 1
            if resolved_name:
                counters["out_of_catalog_wrong_locks"] += 1
                wrong_locks.append(
                    {
                        "row_id": row_id,
                        "expected": visual_name,
                        "resolved": resolved_name,
                        "symbol": predicted_symbol,
                        "symbol_confidence": symbol_confidence,
                    }
                )
            continue
        counters["ordinary_rows"] += 1
        ordinary_correct = bool(resolved_name and skill_name_key(resolved_name) == expected_key)
        counters["ordinary_strict_correct"] += int(ordinary_correct)
        counters["original_label_strict_correct"] += int(
            bool(resolved_name and skill_name_key(resolved_name) == original_key)
        )
        if resolved_name and skill_name_key(resolved_name) != expected_key:
            counters["wrong_locks"] += 1
            wrong_locks.append(
                {
                    "row_id": row_id,
                    "expected": visual_name,
                    "resolved": resolved_name,
                    "raw_text": raw_text,
                    "symbol": predicted_symbol,
                    "symbol_confidence": symbol_confidence,
                }
            )
        elif not ordinary_correct and len(misses) < 80:
            misses.append(
                {
                    "row_id": row_id,
                    "expected": visual_name,
                    "raw_text": raw_text,
                    "symbol": predicted_symbol,
                    "symbol_confidence": round(symbol_confidence, 6),
                    "candidates": list(candidates),
                }
            )
    ordinary_rows = max(int(counters["ordinary_rows"]), 1)
    circle_rows = max(int(counters["circle_rows"]), 1)
    summary = {
        "rows": int(counters["rows"]),
        "ordinary_rows": int(counters["ordinary_rows"]),
        "ordinary_strict_correct": int(counters["ordinary_strict_correct"]),
        "ordinary_accuracy": counters["ordinary_strict_correct"] / ordinary_rows,
        "original_label_accuracy": counters["original_label_strict_correct"] / ordinary_rows,
        "out_of_catalog_rows": int(counters["out_of_catalog_rows"]),
        "out_of_catalog_wrong_locks": int(counters["out_of_catalog_wrong_locks"]),
        "wrong_locks": int(counters["wrong_locks"]),
        "circle_rows": int(counters["circle_rows"]),
        "circle_symbol_correct": int(counters["circle_symbol_correct"]),
        "circle_symbol_accuracy": counters["circle_symbol_correct"] / circle_rows,
        "circle_swaps": len(circle_swaps),
        "corrections_applied": len(corrections),
        "symbol_inference_p50_ms": _percentile(symbol_latencies, 50),
        "symbol_inference_p95_ms": _percentile(symbol_latencies, 95),
    }
    return {
        "schema": "uma.skill_ocr.benchmark.v1",
        "summary": summary,
        "symbol_confusion": [
            {
                "expected": expected,
                "predicted": predicted,
                "count": count,
            }
            for (expected, predicted), count in sorted(confusion.items())
        ],
        "wrong_locks": wrong_locks,
        "circle_swaps": circle_swaps,
        "missed_examples": misses,
    }
