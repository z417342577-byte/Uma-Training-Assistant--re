from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from uma_assistant.ocr_training.publication import (
    atomic_write_bytes,
    build_worker_manifest,
    read_manifest,
    relative_model_path,
    restore_file,
    serialize_manifest,
)
from uma_assistant.ocr_worker.manifest import sha256_file


@dataclass(frozen=True, slots=True)
class PromotionGates:
    min_ordinary_accuracy: float = 0.90
    max_wrong_locks: int = 0
    max_out_of_catalog_wrong_locks: int = 0
    max_circle_swaps: int = 0
    min_circle_symbol_accuracy: float = 0.95
    max_accuracy_regression: float = 0.005
    max_worker_cold_start_ms: float = 12000.0
    max_worker_p95_ms: float = 2500.0
    max_worker_peak_rss_mb: float = 1024.0
    max_worker_errors: int = 0
    max_worker_latency_regression_ratio: float = 0.25
    max_worker_memory_regression_mb: float = 128.0


@dataclass(frozen=True, slots=True)
class PromotionDecision:
    accepted: bool
    reasons: tuple[str, ...]
    active_version: str
    previous_version: str


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


class ModelRegistry:
    """Versioned registry with manifest-aware publication and compensated rollback."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.versions_dir = self.root / "versions"
        self.registry_path = self.root / "registry.json"
        self.versions_dir.mkdir(parents=True, exist_ok=True)
        if not self.registry_path.is_file():
            self._write_registry(
                {
                    "schema": 2,
                    "active_version": "",
                    "previous_version": "",
                    "versions": {},
                }
            )

    def _read_registry(self) -> dict[str, Any]:
        return json.loads(self.registry_path.read_text(encoding="utf-8"))

    def _write_registry(self, payload: dict[str, Any]) -> None:
        atomic_write_bytes(
            self.registry_path,
            (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )

    def stage_candidate(
        self,
        model_bytes: bytes,
        metadata: dict[str, Any],
        *,
        version: str,
    ) -> dict[str, Any]:
        normalized = str(version or "").strip()
        if not normalized:
            raise ValueError("model version is required")
        version_dir = self.versions_dir / normalized
        version_dir.mkdir(parents=True, exist_ok=True)
        model_path = version_dir / "symbol-cnn.onnx"
        atomic_write_bytes(model_path, model_bytes)
        record = {
            "version": normalized,
            "status": "candidate",
            "model_path": model_path.relative_to(self.root).as_posix(),
            "sha256": sha256_file(model_path),
            "size": len(model_bytes),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "metadata": dict(metadata),
        }
        registry = self._read_registry()
        registry["versions"][normalized] = record
        self._write_registry(registry)
        return record

    def evaluate_promotion(
        self,
        evaluation: dict[str, Any],
        *,
        gates: PromotionGates | None = None,
        baseline: dict[str, Any] | None = None,
    ) -> tuple[bool, tuple[str, ...]]:
        active_gates = gates or PromotionGates()
        reasons: list[str] = []
        ordinary = float(evaluation.get("ordinary_accuracy") or 0.0)
        wrong_locks = int(evaluation.get("wrong_locks") or 0)
        out_of_catalog_wrong_locks = int(
            evaluation.get("out_of_catalog_wrong_locks") or 0
        )
        circle_swaps = int(evaluation.get("circle_swaps") or 0)
        circle_accuracy = float(evaluation.get("circle_symbol_accuracy") or 0.0)
        if ordinary < active_gates.min_ordinary_accuracy:
            reasons.append(
                f"ordinary_accuracy {ordinary:.4f} < {active_gates.min_ordinary_accuracy:.4f}"
            )
        if wrong_locks > active_gates.max_wrong_locks:
            reasons.append(f"wrong_locks {wrong_locks} > {active_gates.max_wrong_locks}")
        if out_of_catalog_wrong_locks > active_gates.max_out_of_catalog_wrong_locks:
            reasons.append(
                "out_of_catalog_wrong_locks "
                f"{out_of_catalog_wrong_locks} > "
                f"{active_gates.max_out_of_catalog_wrong_locks}"
            )
        if circle_swaps > active_gates.max_circle_swaps:
            reasons.append(f"circle_swaps {circle_swaps} > {active_gates.max_circle_swaps}")
        if circle_accuracy < active_gates.min_circle_symbol_accuracy:
            reasons.append(
                f"circle_symbol_accuracy {circle_accuracy:.4f} < "
                f"{active_gates.min_circle_symbol_accuracy:.4f}"
            )
        if bool(evaluation.get("requires_vocab_expansion")):
            reasons.append(
                "requires_vocab_expansion requires body-model or output-head upgrade"
            )

        cold_start_ms = evaluation.get("worker_cold_start_ms")
        worker_p95_ms = evaluation.get("worker_p95_ms")
        peak_rss_mb = evaluation.get("worker_peak_rss_mb")
        worker_errors = int(evaluation.get("worker_errors") or 0)
        if worker_errors > active_gates.max_worker_errors:
            reasons.append(
                f"worker_errors {worker_errors} > {active_gates.max_worker_errors}"
            )
        if cold_start_ms is None:
            reasons.append("worker_cold_start_ms missing")
        elif float(cold_start_ms) > active_gates.max_worker_cold_start_ms:
            reasons.append(
                f"worker_cold_start_ms {float(cold_start_ms):.1f} > "
                f"{active_gates.max_worker_cold_start_ms:.1f}"
            )
        if worker_p95_ms is None:
            reasons.append("worker_p95_ms missing")
        elif float(worker_p95_ms) > active_gates.max_worker_p95_ms:
            reasons.append(
                f"worker_p95_ms {float(worker_p95_ms):.1f} > "
                f"{active_gates.max_worker_p95_ms:.1f}"
            )
        if peak_rss_mb is None:
            reasons.append("worker_peak_rss_mb missing")
        elif float(peak_rss_mb) > active_gates.max_worker_peak_rss_mb:
            reasons.append(
                f"worker_peak_rss_mb {float(peak_rss_mb):.1f} > "
                f"{active_gates.max_worker_peak_rss_mb:.1f}"
            )

        if baseline is not None:
            baseline_accuracy = float(baseline.get("ordinary_accuracy") or 0.0)
            if ordinary + active_gates.max_accuracy_regression < baseline_accuracy:
                reasons.append(
                    f"ordinary_accuracy regression {ordinary:.4f} < "
                    f"{baseline_accuracy:.4f} - {active_gates.max_accuracy_regression:.4f}"
                )
            baseline_p95 = baseline.get("worker_p95_ms")
            if (
                baseline_p95 is not None
                and worker_p95_ms is not None
                and float(baseline_p95) > 0
                and float(worker_p95_ms)
                > float(baseline_p95)
                * (1.0 + active_gates.max_worker_latency_regression_ratio)
            ):
                reasons.append(
                    f"worker_p95_ms regression {float(worker_p95_ms):.1f} > "
                    f"{float(baseline_p95):.1f} * "
                    f"{1.0 + active_gates.max_worker_latency_regression_ratio:.2f}"
                )
            baseline_rss = baseline.get("worker_peak_rss_mb")
            if (
                baseline_rss is not None
                and peak_rss_mb is not None
                and float(baseline_rss) > 0
                and float(peak_rss_mb)
                > float(baseline_rss) + active_gates.max_worker_memory_regression_mb
            ):
                reasons.append(
                    f"worker_peak_rss_mb regression {float(peak_rss_mb):.1f} > "
                    f"{float(baseline_rss):.1f} + "
                    f"{active_gates.max_worker_memory_regression_mb:.1f}"
                )
        return not reasons, tuple(reasons)

    def _load_stashed_manifest(self, record: dict[str, Any]) -> bytes | None:
        stored = str(record.get("bundle_manifest_path") or "").strip()
        if not stored:
            return None
        path = self.root / stored
        return path.read_bytes() if path.is_file() else None

    @staticmethod
    def _baseline_version(
        registry: dict[str, Any],
        manifest: dict[str, Any],
        old_sha: str,
    ) -> str:
        symbol = manifest.get("symbol") or {}
        identifier = str(symbol.get("model_id") or old_sha[:12]).strip() or old_sha[:12]
        candidate = f"baseline-{identifier}"
        suffix = 1
        while candidate in registry["versions"]:
            suffix += 1
            candidate = f"baseline-{identifier}-{suffix}"
        return candidate

    def _capture_baseline_record(
        self,
        registry: dict[str, Any],
        *,
        old_model_bytes: bytes,
        old_manifest_bytes: bytes,
        old_manifest: dict[str, Any],
    ) -> dict[str, Any]:
        old_sha = _sha256_bytes(old_model_bytes)
        version = self._baseline_version(registry, old_manifest, old_sha)
        version_dir = self.versions_dir / version
        version_dir.mkdir(parents=True, exist_ok=True)
        model_path = version_dir / "symbol-cnn.onnx"
        atomic_write_bytes(model_path, old_model_bytes)
        manifest_stash = version_dir / "worker-manifest.json"
        atomic_write_bytes(manifest_stash, old_manifest_bytes)
        return {
            "version": version,
            "status": "baseline",
            "model_path": model_path.relative_to(self.root).as_posix(),
            "sha256": old_sha,
            "size": len(old_model_bytes),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "bundle_manifest_path": manifest_stash.relative_to(self.root).as_posix(),
            "metadata": {"captured_before_promotion": True},
        }

    @staticmethod
    def _publish_files(
        *,
        model_bytes: bytes,
        target_model_path: Path,
        manifest_bytes: bytes | None,
        manifest_path: Path | None,
    ) -> tuple[bytes | None, bytes | None]:
        old_model = target_model_path.read_bytes() if target_model_path.is_file() else None
        old_manifest = (
            manifest_path.read_bytes()
            if manifest_path is not None and manifest_path.is_file()
            else None
        )
        try:
            atomic_write_bytes(target_model_path, model_bytes)
            if manifest_path is not None and manifest_bytes is not None:
                atomic_write_bytes(manifest_path, manifest_bytes)
        except Exception:
            restore_file(target_model_path, old_model)
            if manifest_path is not None:
                restore_file(manifest_path, old_manifest)
            raise
        return old_model, old_manifest

    def promote(
        self,
        version: str,
        evaluation: dict[str, Any],
        *,
        target_model_path: str | Path,
        manifest_path: str | Path | None = None,
        gates: PromotionGates | None = None,
        baseline: dict[str, Any] | None = None,
    ) -> PromotionDecision:
        registry = self._read_registry()
        record = registry["versions"].get(version)
        if record is None:
            raise KeyError(version)
        accepted, reasons = self.evaluate_promotion(
            evaluation,
            gates=gates,
            baseline=baseline,
        )
        current_active = str(registry.get("active_version") or "")
        record["evaluation"] = dict(evaluation)
        record["evaluated_at"] = datetime.now(timezone.utc).isoformat()
        if not accepted:
            record["status"] = "rejected"
            record["rejection_reasons"] = list(reasons)
            self._write_registry(registry)
            return PromotionDecision(False, reasons, current_active, current_active)

        source = self.root / str(record["model_path"])
        candidate_model = source.read_bytes()
        target = Path(target_model_path).resolve()
        target_manifest = Path(manifest_path).resolve() if manifest_path else None
        old_model = target.read_bytes() if target.is_file() else None
        old_manifest_bytes = (
            target_manifest.read_bytes()
            if target_manifest is not None and target_manifest.is_file()
            else None
        )
        old_manifest_dict = read_manifest(target_manifest) if target_manifest else None
        manifest_bytes: bytes | None = None
        if target_manifest is not None:
            if old_manifest_dict is None:
                raise FileNotFoundError(target_manifest)
            relative = relative_model_path(target_manifest, target)
            new_manifest = build_worker_manifest(
                old_manifest_dict,
                version=version,
                model_relative_path=relative,
                model_sha256=str(record["sha256"]),
                model_size=int(record["size"]),
            )
            manifest_bytes = serialize_manifest(new_manifest)
            stash = self.versions_dir / version / "worker-manifest.json"
            atomic_write_bytes(stash, manifest_bytes)
            record["bundle_manifest_path"] = stash.relative_to(self.root).as_posix()

        baseline_record: dict[str, Any] | None = None
        previous_version = current_active
        active_record = registry["versions"].get(current_active) if current_active else None
        active_bundle_ready = bool(
            active_record is not None
            and self._load_stashed_manifest(active_record) is not None
        )
        if (
            target_manifest is not None
            and old_model is not None
            and old_manifest_bytes is not None
            and old_manifest_dict is not None
            and (not current_active or not active_bundle_ready)
        ):
            baseline_record = self._capture_baseline_record(
                registry,
                old_model_bytes=old_model,
                old_manifest_bytes=old_manifest_bytes,
                old_manifest=old_manifest_dict,
            )
            previous_version = baseline_record["version"]

        published_old_model, published_old_manifest = self._publish_files(
            model_bytes=candidate_model,
            target_model_path=target,
            manifest_bytes=manifest_bytes,
            manifest_path=target_manifest,
        )
        record["status"] = "active"
        record["promoted_at"] = datetime.now(timezone.utc).isoformat()
        record.pop("rejection_reasons", None)
        record["published_model_path"] = str(target)
        if target_manifest is not None:
            record["published_manifest_path"] = str(target_manifest)
            record["published_manifest_sha256"] = _sha256_bytes(manifest_bytes or b"")
        if baseline_record is not None:
            registry["versions"][baseline_record["version"]] = baseline_record
        registry["previous_version"] = previous_version
        registry["active_version"] = version
        if (
            current_active
            and current_active != version
            and current_active in registry["versions"]
        ):
            registry["versions"][current_active]["status"] = "superseded"
        try:
            self._write_registry(registry)
        except Exception:
            restore_file(target, published_old_model)
            if target_manifest is not None:
                restore_file(target_manifest, published_old_manifest)
            raise
        return PromotionDecision(True, (), version, previous_version)

    def rollback(
        self,
        *,
        target_model_path: str | Path,
        manifest_path: str | Path | None = None,
    ) -> PromotionDecision:
        registry = self._read_registry()
        active = str(registry.get("active_version") or "")
        previous = str(registry.get("previous_version") or "")
        if not previous or previous not in registry["versions"]:
            return PromotionDecision(False, ("no previous model version",), active, active)
        record = registry["versions"][previous]
        source = self.root / str(record["model_path"])
        if not source.is_file():
            return PromotionDecision(False, ("previous model file is missing",), active, active)

        target = Path(target_model_path).resolve()
        target_manifest = Path(manifest_path).resolve() if manifest_path else None
        manifest_bytes: bytes | None = None
        if target_manifest is not None:
            current_manifest = read_manifest(target_manifest)
            stashed = self._load_stashed_manifest(record)
            if stashed is not None:
                manifest_bytes = stashed
            else:
                relative = relative_model_path(target_manifest, target)
                manifest_bytes = serialize_manifest(
                    build_worker_manifest(
                        current_manifest,
                        version=str(record["version"]),
                        model_relative_path=relative,
                        model_sha256=str(record["sha256"]),
                        model_size=int(record["size"]),
                    )
                )
        published_old_model, published_old_manifest = self._publish_files(
            model_bytes=source.read_bytes(),
            target_model_path=target,
            manifest_bytes=manifest_bytes,
            manifest_path=target_manifest,
        )
        if active in registry["versions"]:
            registry["versions"][active]["status"] = "rolled_back"
        record["status"] = "active"
        registry["active_version"] = previous
        registry["previous_version"] = active
        registry["versions"][previous]["rolled_back_at"] = datetime.now(
            timezone.utc
        ).isoformat()
        try:
            self._write_registry(registry)
        except Exception:
            restore_file(target, published_old_model)
            if target_manifest is not None:
                restore_file(target_manifest, published_old_manifest)
            raise
        return PromotionDecision(True, (), previous, active)

    def snapshot(self) -> dict[str, Any]:
        return self._read_registry()
