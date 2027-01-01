from __future__ import annotations

import ctypes
import json
import os
import shutil
import sys
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import numpy as np

from uma_assistant.ocr_training.benchmark import (
    _percentile,
    _replace_trailing_symbol,
    load_label_corrections,
)
from uma_assistant.ocr_training.publication import (
    build_worker_manifest,
    read_manifest,
    serialize_manifest,
)
from uma_assistant.ocr_worker.manifest import sha256_file
from uma_assistant.recognition.skill_refiner import skill_name_key


def peak_rss_mb() -> float:
    if os.name == "nt":
        class ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        try:
            kernel32 = ctypes.windll.kernel32
            psapi = ctypes.windll.psapi
            kernel32.GetCurrentProcess.restype = ctypes.c_void_p
            psapi.GetProcessMemoryInfo.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ProcessMemoryCounters),
                ctypes.c_ulong,
            ]
            psapi.GetProcessMemoryInfo.restype = ctypes.c_int
            ok = psapi.GetProcessMemoryInfo(
                kernel32.GetCurrentProcess(),
                ctypes.byref(counters),
                counters.cb,
            )
            if ok:
                return float(counters.PeakWorkingSetSize) / (1024.0 * 1024.0)
        except Exception:
            return 0.0
        return 0.0
    try:
        import resource

        value = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        return value / (1024.0 * 1024.0) if sys.platform == "darwin" else value / 1024.0
    except Exception:
        return 0.0


def _link_or_copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)


@contextmanager
def candidate_manifest_context(
    base_manifest_path: str | Path,
    candidate_model_path: str | Path,
    *,
    version: str,
    work_root: str | Path,
) -> Iterator[Path]:
    base_path = Path(base_manifest_path).expanduser().resolve()
    candidate_path = Path(candidate_model_path).expanduser().resolve()
    if not candidate_path.is_file():
        raise FileNotFoundError(candidate_path)
    manifest = read_manifest(base_path)
    rapid = manifest.get("rapid") or {}
    rapid_relative = Path(str(rapid.get("path") or ""))
    if rapid_relative.is_absolute() or ".." in rapid_relative.parts:
        raise ValueError("base manifest has an invalid RapidOCR path")
    rapid_source = (base_path.parent / rapid_relative).resolve()
    if not rapid_source.is_file():
        raise FileNotFoundError(rapid_source)
    work = Path(work_root).expanduser().resolve()
    work.mkdir(parents=True, exist_ok=True)
    temp_root = work / f"worker-manifest-{uuid.uuid4().hex}"
    temp_root.mkdir(parents=False, exist_ok=False)
    try:
        rapid_target = temp_root / "models" / "rapid" / rapid_source.name
        candidate_target = temp_root / "models" / "symbol" / "symbol-cnn.onnx"
        _link_or_copy(rapid_source, rapid_target)
        candidate_target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(candidate_path, candidate_target)
        updated = build_worker_manifest(
            manifest,
            version=version,
            model_relative_path="models/symbol/symbol-cnn.onnx",
            model_sha256=sha256_file(candidate_target),
            model_size=candidate_target.stat().st_size,
        )
        manifest_file = temp_root / "skill_refiner_manifest.json"
        manifest_file.write_bytes(serialize_manifest(updated))
        yield manifest_file
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)


def _resolve_candidate(candidates: list[str], catalog_by_key: dict[str, str]) -> str:
    resolved: dict[str, str] = {}
    for candidate in candidates:
        canonical = catalog_by_key.get(skill_name_key(candidate))
        if canonical:
            resolved[skill_name_key(canonical)] = canonical
    return next(iter(resolved.values())) if len(resolved) == 1 else ""


def benchmark_worker_pipeline(
    *,
    base_manifest_path: str | Path,
    rows_manifest_path: str | Path,
    ground_truth_path: str | Path,
    catalog_path: str | Path,
    corrections_path: str | Path | None = None,
    candidate_model_path: str | Path | None = None,
    candidate_version: str = "",
    work_root: str | Path = ".",
    wrong_lock_confidence: float = 0.80,
) -> dict[str, object]:
    """Run the actual RapidOCR + symbol Worker engine over frozen skill rows."""

    from uma_assistant.ocr_worker.engine import RapidSymbolEngine

    if candidate_model_path is not None:
        if not candidate_version:
            raise ValueError("candidate_version is required for candidate model evaluation")
        with candidate_manifest_context(
            base_manifest_path,
            candidate_model_path,
            version=candidate_version,
            work_root=work_root,
        ) as manifest_path:
            return benchmark_worker_pipeline(
                base_manifest_path=manifest_path,
                rows_manifest_path=rows_manifest_path,
                ground_truth_path=ground_truth_path,
                catalog_path=catalog_path,
                corrections_path=corrections_path,
                candidate_model_path=None,
                candidate_version="",
                work_root=work_root,
                wrong_lock_confidence=wrong_lock_confidence,
            )

    rows_manifest = json.loads(Path(rows_manifest_path).read_text(encoding="utf-8-sig"))
    ground_truth = json.loads(Path(ground_truth_path).read_text(encoding="utf-8-sig"))["rows"]
    corrections = load_label_corrections(corrections_path)
    catalog = json.loads(Path(catalog_path).read_text(encoding="utf-8-sig"))
    catalog_names = [
        str(item["canonical_japanese_name"])
        for item in catalog.get("items", ())
        if item.get("category") == "skill"
    ]
    catalog_by_key = {skill_name_key(name): name for name in catalog_names}

    started = time.perf_counter()
    engine = RapidSymbolEngine(base_manifest_path)
    cold_start_ms = (time.perf_counter() - started) * 1000.0

    counters: Counter[str] = Counter()
    confusion: Counter[tuple[str, str]] = Counter()
    latencies: list[float] = []
    wrong_locks: list[dict[str, object]] = []
    circle_swaps: list[dict[str, object]] = []
    misses: list[dict[str, object]] = []
    for row in rows_manifest.get("rows", ()):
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
        crop_path = Path(str(row.get("crop_path") or ""))
        if not crop_path.is_file():
            counters["worker_errors"] += 1
            continue
        payload = crop_path.read_bytes()
        row_started = time.perf_counter()
        try:
            result = engine.recognize_png(payload)
        except Exception as exc:
            counters["worker_errors"] += 1
            if len(misses) < 80:
                misses.append(
                    {
                        "row_id": row_id,
                        "expected": visual_name,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
            continue
        latencies.append((time.perf_counter() - row_started) * 1000.0)
        candidates = [str(item) for item in result.get("candidates") or ()]
        predicted_symbol = str(result.get("symbol") or "none")
        symbol_confidence = float(result.get("symbol_confidence") or 0.0)
        resolved_name = _resolve_candidate(candidates, catalog_by_key)
        counters["rows"] += 1
        counters["symbol_correct"] += int(predicted_symbol == expected_symbol)
        counters["circle_rows"] += int(expected_symbol in "○◎")
        counters["circle_symbol_correct"] += int(
            expected_symbol in "○◎" and predicted_symbol == expected_symbol
        )
        confusion[(expected_symbol, predicted_symbol)] += 1
        if (
            expected_symbol in "○◎"
            and predicted_symbol in "○◎"
            and predicted_symbol != expected_symbol
            and symbol_confidence >= wrong_lock_confidence
        ):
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
                        "raw_text": result.get("raw_text"),
                        "symbol": predicted_symbol,
                        "symbol_confidence": symbol_confidence,
                    }
                )
            continue
        counters["ordinary_rows"] += 1
        ordinary_correct = bool(
            resolved_name and skill_name_key(resolved_name) == expected_key
        )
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
                    "raw_text": result.get("raw_text"),
                    "symbol": predicted_symbol,
                    "symbol_confidence": symbol_confidence,
                }
            )
        elif not ordinary_correct and len(misses) < 80:
            misses.append(
                {
                    "row_id": row_id,
                    "expected": visual_name,
                    "raw_text": result.get("raw_text"),
                    "symbol": predicted_symbol,
                    "symbol_confidence": round(symbol_confidence, 6),
                    "candidates": candidates,
                    "quality_flags": result.get("quality_flags") or [],
                }
            )

    ordinary_rows = max(int(counters["ordinary_rows"]), 1)
    circle_rows = max(int(counters["circle_rows"]), 1)
    summary = {
        "rows": int(counters["rows"]),
        "worker_errors": int(counters["worker_errors"]),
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
        "worker_cold_start_ms": cold_start_ms,
        "worker_p50_ms": _percentile(latencies, 50),
        "worker_p95_ms": _percentile(latencies, 95),
        "worker_max_ms": max(latencies, default=0.0),
        "worker_peak_rss_mb": peak_rss_mb(),
        "model_version": engine.manifest.model_version,
    }
    return {
        "schema": "uma.skill_ocr.worker_benchmark.v1",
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
