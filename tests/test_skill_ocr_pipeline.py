from __future__ import annotations

import importlib
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from uma_assistant.devices.base import CapturedViewport
from uma_assistant.ocr_training.catalog_sync import (
    build_catalog_snapshot,
    diff_catalog_snapshots,
)
from uma_assistant.ocr_training.onnx_export import build_symbol_cnn_onnx
from uma_assistant.ocr_training.registry import ModelRegistry
import uma_assistant.ocr_training.registry as registry_module
from uma_assistant.ocr_training.symbol_trainer import (
    predict_symbol_cnn,
    train_symbol_cnn,
)
from uma_assistant.ocr_worker.engine import RapidSymbolEngine
from uma_assistant.ocr_worker.manifest import load_skill_ocr_manifest
from uma_assistant.ocr_worker.symbol_preprocess import preprocess_symbol_tail
from uma_assistant.recognition.skill_learning import LearningCollector, LearningSample
from uma_assistant.recognition.skill_refiner import (
    SkillRefinementRequest,
    SkillRefinementResult,
    assemble_refinement_candidates,
    resolve_refined_skill,
    strip_ocr_symbol_placeholder,
)
from uma_assistant.recognition.skill_refiner_client import WorkerSkillNameRefiner
from uma_assistant.recognition.windows_ocr import OcrLine, OcrResult, OcrWord
from uma_assistant.workflows.alarm_skill_reader import AlarmSkillCompactReader
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


def _promotion_metrics(**overrides):
    metrics = {
        "ordinary_accuracy": 0.93,
        "wrong_locks": 0,
        "out_of_catalog_wrong_locks": 0,
        "circle_swaps": 0,
        "circle_symbol_accuracy": 0.98,
        "worker_errors": 0,
        "worker_cold_start_ms": 800.0,
        "worker_p95_ms": 100.0,
        "worker_peak_rss_mb": 220.0,
        "requires_vocab_expansion": False,
    }
    metrics.update(overrides)
    return metrics


def _line(text: str, x: float, y: float, width: float, height: float = 14) -> OcrLine:
    return OcrLine(text, [OcrWord(text, x, y, width, height)])


def _observation(lines: list[OcrLine], *, bgr: np.ndarray) -> TaskScreenObservation:
    height, width = bgr.shape[:2]
    return TaskScreenObservation(
        captured=CapturedViewport(
            width=width,
            height=height,
            stride=width * 4,
            pixel_format="BGRA",
            data=bytes(width * height * 4),
        ),
        bgr=bgr,
        image_path="",
        ocr=OcrResult("ja", width, height, lines),
        ocr_text="",
        ocr_page_hint="",
        ocr_error="",
        visual=None,
        anchor_hit=None,
        retained_image=False,
        duration_ms=0,
    )


def _skill_observation(*, plus_green: bool = True) -> TaskScreenObservation:
    image = np.zeros((562, 1000, 3), dtype=np.uint8)
    if plus_green:
        image[279:294, 410:423] = (45, 200, 130)
    return _observation(
        [
            _line("現在のスキルPt", 270, 175, 110),
            _line("792", 380, 180, 35),
            _line("説明省略ON", 155, 430, 90),
            _line("冬ウマ娘0", 200, 275, 100),
            _line("ヒントLv3", 380, 267, 75),
            _line("78", 390, 287, 25),
        ],
        bgr=image,
    )


class _FakeRefiner:
    def __init__(self, candidates: list[str], *, symbol: str = "◎") -> None:
        self.candidates = tuple(candidates)
        self.symbol = symbol
        self.calls: list[SkillRefinementRequest] = []

    def refine(self, request: SkillRefinementRequest) -> SkillRefinementResult:
        self.calls.append(request)
        return SkillRefinementResult(
            status="ok",
            candidates=self.candidates,
            raw_text="冬ウマ娘0",
            body_text="冬ウマ娘",
            symbol=self.symbol,
            symbol_confidence=0.99,
            text_confidence=0.99,
            model_version="test-model",
            elapsed_ms=1.0,
        )


class SkillRefinementCandidateTests(unittest.TestCase):
    def test_placeholder_stripping_handles_multiple_ocr_artifacts(self) -> None:
        self.assertEqual(strip_ocr_symbol_placeholder("右回Ｕ0"), "右回")
        self.assertEqual(strip_ocr_symbol_placeholder("冬ウマ娘Ｏ"), "冬ウマ娘")
        self.assertEqual(strip_ocr_symbol_placeholder("先行のコツ0"), "先行のコツ")

    def test_candidate_assembly_and_exact_ambiguity_rejection(self) -> None:
        candidates, body = assemble_refinement_candidates(
            "冬ウマ娘0",
            text_confidence=0.99,
            symbol="◎",
            symbol_confidence=0.99,
            min_text_confidence=0.35,
            min_symbol_confidence=0.80,
        )
        self.assertEqual(body, "冬ウマ娘")
        self.assertIn("冬ウマ娘◎", candidates)
        result = SkillRefinementResult(status="ok", candidates=candidates)
        self.assertEqual(
            resolve_refined_skill(result, {"冬ウマ娘◎": "skill_double"}),
            ("skill_double", "冬ウマ娘◎"),
        )
        ambiguous = SkillRefinementResult(
            status="ok",
            candidates=("冬ウマ娘○", "冬ウマ娘◎"),
        )
        self.assertEqual(
            resolve_refined_skill(
                ambiguous,
                {"冬ウマ娘○": "skill_single", "冬ウマ娘◎": "skill_double"},
            ),
            ("", ""),
        )

    def test_refiner_rejects_kaku_season_candidate(self) -> None:
        result = SkillRefinementResult(status="ok", candidates=("各ウマ娘○",))

        self.assertEqual(
            resolve_refined_skill(
                result,
                {
                    "冬ウマ娘○": "skill_200202",
                    "夏ウマ娘○": "skill_200182",
                    "秋ウマ娘○": "skill_200192",
                },
            ),
            ("", ""),
        )

    def test_refiner_returns_canonical_catalog_name(self) -> None:
        result = SkillRefinementResult(
            status="ok",
            candidates=("レースの真髄・カ",),
        )

        self.assertEqual(
            resolve_refined_skill(
                result,
                {"レースの真髄・力": "skill_210111"},
                {"skill_210111": "レースの真髄・力"},
            ),
            ("skill_210111", "レースの真髄・力"),
        )

    def test_gray_report_counts_normalized_event_names(self) -> None:
        directory = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        directory.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        events_path = directory / "events.jsonl"
        records = [
            {
                "kind": "task.skill_reader.name_refiner_shadow",
                "details": {"elapsed_ms": 10, "total_elapsed_ms": 20},
            },
            {
                "kind": "task.skill_reader.name_refiner_rejected",
                "details": {"elapsed_ms": 15, "total_elapsed_ms": 25},
            },
            {
                "kind": "task.skill_reader.name_refiner_applied",
                "details": {"elapsed_ms": 20, "total_elapsed_ms": 30},
            },
        ]
        events_path.write_text(
            "\n".join(json.dumps(item) for item in records),
            encoding="utf-8",
        )
        script = Path(__file__).resolve().parents[1] / "scripts" / "skill_ocr_gray_report.py"

        completed = subprocess.run(
            [sys.executable, "-X", "utf8", str(script), str(events_path)],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        report = json.loads(completed.stdout)

        self.assertEqual(report["calls"], 3)
        self.assertAlmostEqual(report["accepted_rate"], 2 / 3)
        self.assertAlmostEqual(report["safe_skip_rate"], 1 / 3)

    def test_main_process_refiner_module_imports_without_ocr_dependencies(self) -> None:
        import uma_assistant.recognition.skill_refiner_client as client_module

        with patch.dict(sys.modules, {"rapidocr": None, "onnxruntime": None}):
            reloaded = importlib.reload(client_module)
        self.assertTrue(callable(reloaded.create_skill_name_refiner))

    def test_worker_recognize_adds_low_confidence_flag_without_mutating_tuple(self) -> None:
        engine = RapidSymbolEngine.__new__(RapidSymbolEngine)
        engine.manifest = SimpleNamespace(
            symbol_classes=("none", "○", "◎", "×"),
            min_text_confidence=0.35,
            min_symbol_confidence=0.80,
            model_version="test-model",
        )
        engine._rapid = lambda *_args, **_kwargs: SimpleNamespace(
            txts=("冬ウマ娘0",),
            scores=(0.95,),
        )
        engine._predict_symbol = lambda _image: (
            0,
            np.asarray([0.40, 0.30, 0.20, 0.10], dtype=np.float32),
            ("right_edge_contact",),
        )

        result = engine.recognize(np.zeros((20, 60, 3), dtype=np.uint8))

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["symbol"], "none")
        self.assertEqual(
            result["quality_flags"],
            ["right_edge_contact", "low_symbol_confidence"],
        )


class SkillReaderRefinementTests(unittest.TestCase):
    def test_enabled_refiner_updates_skill_id_and_display_name(self) -> None:
        refiner = _FakeRefiner(["冬ウマ娘◎"])
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={"冬ウマ娘◎": "skill_double"},
            name_refiner=refiner,
        )
        snapshot = reader.read(_skill_observation())
        self.assertEqual(snapshot.offers[0].skill_id, "skill_double")
        self.assertEqual(snapshot.offers[0].name, "冬ウマ娘◎")
        self.assertEqual(len(refiner.calls), 1)
        self.assertTrue(refiner.calls[0].crop_png.startswith(b"\x89PNG"))

    def test_shadow_refiner_never_changes_learning_decision(self) -> None:
        refiner = _FakeRefiner(["冬ウマ娘◎"])
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={"冬ウマ娘◎": "skill_double"},
            name_refiner=refiner,
            name_refiner_shadow=True,
        )
        snapshot = reader.read(_skill_observation())
        self.assertEqual(snapshot.offers[0].skill_id, "冬ウマ娘0")
        self.assertEqual(snapshot.offers[0].name, "冬ウマ娘0")
        self.assertEqual(len(refiner.calls), 1)

    def test_unresolved_row_enqueues_learning_sample(self) -> None:
        class Collector:
            def __init__(self) -> None:
                self.samples: list[LearningSample] = []

            def enqueue(self, sample: LearningSample) -> bool:
                self.samples.append(sample)
                return True

        collector = Collector()
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={"冬ウマ娘◎": "skill_double"},
            learning_collector=collector,
        )
        snapshot = reader.read(_skill_observation())
        self.assertEqual(snapshot.offers[0].skill_id, "冬ウマ娘0")
        self.assertEqual(len(collector.samples), 1)
        self.assertEqual(collector.samples[0].candidate_text, "冬ウマ娘0")
        self.assertTrue(collector.samples[0].crop_png.startswith(b"\x89PNG"))


class LearningCollectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        self.base.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)

    def test_collector_deduplicates_images_and_persists_metadata(self) -> None:
        directory = self.base / "collector"
        collector = LearningCollector(directory)
        try:
            sample = LearningSample(
                crop_png=b"fake-png-a",
                source_hash="source-a",
                image_width=20,
                image_height=10,
                candidate_text="未知技能",
                model_version="v1",
            )
            self.assertTrue(collector.enqueue(sample))
            self.assertFalse(collector.enqueue(sample))
            self.assertTrue(
                collector.enqueue(
                    LearningSample(
                        crop_png=b"fake-png-b",
                        source_hash="source-b",
                        image_width=30,
                        image_height=12,
                        reason="low_confidence",
                    )
                )
            )
            self.assertTrue(collector.flush(2.0))
        finally:
            collector.close()
        with sqlite3.connect(directory / "samples.sqlite3") as connection:
            count = connection.execute("SELECT COUNT(*) FROM learning_samples").fetchone()[0]
        self.assertEqual(count, 2)
        self.assertEqual(len(list((directory / "images").glob("*.png"))), 2)


class WorkerClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        self.root.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        package = self.root / "uma_assistant" / "ocr_worker"
        package.mkdir(parents=True)
        (self.root / "uma_assistant" / "__init__.py").write_text("", encoding="utf-8")
        (package / "__init__.py").write_text("", encoding="utf-8")
        (package / "__main__.py").write_text(
            """
import argparse
import json
import sys
import time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('--manifest', required=True)
parser.add_argument('--threads', type=int, default=2)
args = parser.parse_args()
mode = Path(args.manifest).stem
counter = Path(args.manifest).with_suffix('.count')
if mode == 'startup_error':
    print(json.dumps({'event': 'startup_error', 'error': 'boom'}), flush=True)
    raise SystemExit(2)
print(json.dumps({'event': 'ready', 'protocol_version': 1}), flush=True)
for raw in sys.stdin:
    message = json.loads(raw)
    if mode == 'timeout':
        time.sleep(5)
    if mode == 'crash_once':
        count = int(counter.read_text()) + 1 if counter.exists() else 1
        counter.write_text(str(count), encoding='utf-8')
        if count == 1:
            raise SystemExit(3)
    result = {
        'status': 'ok',
        'candidates': ['冬ウマ娘◎'],
        'raw_text': '冬ウマ娘0',
        'body_text': '冬ウマ娘',
        'symbol': '◎',
        'symbol_confidence': 0.99,
        'symbol_probabilities': [['none', 0.01], ['○', 0.0], ['◎', 0.99], ['×', 0.0]],
        'text_confidence': 0.98,
        'model_version': 'fake',
        'elapsed_ms': 0.5,
        'quality_flags': [],
        'error': '',
    }
    print(json.dumps({'id': message['id'], 'ok': True, 'result': result}, ensure_ascii=False), flush=True)
""".strip(),
            encoding="utf-8",
        )

    def _client(self, mode: str, **kwargs) -> WorkerSkillNameRefiner:
        manifest = self.root / f"{mode}.json"
        manifest.write_text("{}", encoding="utf-8")
        return WorkerSkillNameRefiner(
            python_executable=sys.executable,
            manifest_path=manifest,
            package_root=self.root,
            **kwargs,
        )

    @staticmethod
    def _request() -> SkillRefinementRequest:
        return SkillRefinementRequest(b"png", 20, 10)

    def test_success_and_idle_shutdown(self) -> None:
        client = self._client("success", idle_timeout_seconds=0.1)
        try:
            result = client.refine(self._request())
            self.assertTrue(result.ok)
            self.assertEqual(result.candidates, ("冬ウマ娘◎",))
            deadline = time.monotonic() + 2.0
            while client.running and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertFalse(client.running)
        finally:
            client.close()

    def test_timeout_opens_circuit_after_repeated_failures(self) -> None:
        client = self._client(
            "timeout",
            request_timeout_seconds=0.08,
            max_consecutive_failures=2,
            circuit_cooldown_seconds=10.0,
        )
        try:
            self.assertEqual(client.refine(self._request()).status, "error")
            self.assertEqual(client.refine(self._request()).status, "error")
            started = time.monotonic()
            third = client.refine(self._request())
            self.assertIn("circuit", third.error)
            self.assertLess(time.monotonic() - started, 0.2)
        finally:
            client.close()

    def test_crash_restarts_worker_on_next_request(self) -> None:
        client = self._client("crash_once", max_consecutive_failures=3)
        try:
            self.assertEqual(client.refine(self._request()).status, "error")
            self.assertTrue(client.refine(self._request()).ok)
        finally:
            client.close()

    def test_startup_error_is_safe_failure(self) -> None:
        client = self._client("startup_error")
        try:
            result = client.refine(self._request())
            self.assertEqual(result.status, "error")
            self.assertIn("boom", result.error)
        finally:
            client.close()


class OfflineTrainingAndRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        self.base.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)

    def test_symbol_preprocess_is_bounded_and_distinguishes_shapes(self) -> None:
        image = np.full((30, 90, 3), 235, dtype=np.uint8)
        image[8:23, 12:72] = (70, 45, 30)
        single = image.copy()
        import cv2

        cv2.circle(single, (78, 15), 9, (70, 45, 30), 2)
        vector_single, quality_single = preprocess_symbol_tail(single)
        double = image.copy()
        cv2.circle(double, (78, 15), 9, (70, 45, 30), 2)
        cv2.circle(double, (78, 15), 4, (70, 45, 30), 2)
        vector_double, quality_double = preprocess_symbol_tail(double)
        self.assertEqual(vector_single.shape, (784,))
        self.assertEqual(vector_double.shape, (784,))
        self.assertTrue(np.isfinite(vector_single).all())
        self.assertGreater(quality_single.ink_height, 0)
        self.assertGreater(quality_double.ink_height, 0)
        self.assertGreater(float(np.abs(vector_single - vector_double).sum()), 1.0)

    def test_onnx_export_contains_expected_graph_and_inputs(self) -> None:
        weights = {
            "conv1_weight": np.zeros((8, 1, 3, 3), dtype=np.float32),
            "conv1_bias": np.zeros(8, dtype=np.float32),
            "conv2_weight": np.zeros((16, 8, 3, 3), dtype=np.float32),
            "conv2_bias": np.zeros(16, dtype=np.float32),
            "fc1_weight": np.zeros((784, 40), dtype=np.float32),
            "fc1_bias": np.zeros(40, dtype=np.float32),
            "fc2_weight": np.zeros((40, 4), dtype=np.float32),
            "fc2_bias": np.zeros(4, dtype=np.float32),
        }
        payload = build_symbol_cnn_onnx(weights)
        self.assertGreater(len(payload), 1000)
        for marker in (b"skill_symbol_cnn", b"image", b"probabilities", b"Conv", b"Softmax"):
            self.assertIn(marker, payload)

    def test_tiny_training_returns_probabilities_for_four_classes(self) -> None:
        features = np.random.default_rng(7).random((12, 784)).astype(np.float32)
        labels = np.asarray([0, 1, 2, 3] * 3, dtype=np.int64)
        weights = train_symbol_cnn(features, labels, epochs=1, seed=9)
        probabilities = predict_symbol_cnn(weights, features[:4])
        self.assertEqual(probabilities.shape, (4, 4))
        np.testing.assert_allclose(probabilities.sum(axis=1), np.ones(4), atol=1e-5)

    def test_registry_rejects_regression_and_supports_rollback(self) -> None:
        root = self.base / "registry-case"
        registry = ModelRegistry(root / "registry")
        target = root / "published" / "symbol-cnn.onnx"
        registry.stage_candidate(b"v1-model", {"font": "a"}, version="v1")
        first = registry.promote(
            "v1",
            _promotion_metrics(ordinary_accuracy=0.92),
            target_model_path=target,
        )
        self.assertTrue(first.accepted)
        self.assertEqual(target.read_bytes(), b"v1-model")

        registry.stage_candidate(b"v2-bad", {"font": "b"}, version="v2")
        rejected = registry.promote(
            "v2",
            _promotion_metrics(
                ordinary_accuracy=0.85,
                wrong_locks=1,
                out_of_catalog_wrong_locks=1,
                circle_swaps=1,
                circle_symbol_accuracy=0.80,
                requires_vocab_expansion=True,
                worker_p95_ms=3000.0,
                worker_peak_rss_mb=1500.0,
            ),
            target_model_path=target,
            baseline=_promotion_metrics(ordinary_accuracy=0.92),
        )
        self.assertFalse(rejected.accepted)
        self.assertTrue(any("out_of_catalog_wrong_locks" in reason for reason in rejected.reasons))
        self.assertTrue(any("requires_vocab_expansion" in reason for reason in rejected.reasons))
        self.assertTrue(any("worker_p95_ms" in reason for reason in rejected.reasons))
        self.assertTrue(any("worker_peak_rss_mb" in reason for reason in rejected.reasons))
        self.assertEqual(registry.snapshot()["active_version"], "v1")
        self.assertEqual(target.read_bytes(), b"v1-model")

        registry.stage_candidate(b"v2-good", {"font": "b"}, version="v2-good")
        promoted = registry.promote(
            "v2-good",
            _promotion_metrics(ordinary_accuracy=0.93),
            target_model_path=target,
            baseline=_promotion_metrics(ordinary_accuracy=0.92),
        )
        self.assertTrue(promoted.accepted)
        self.assertEqual(target.read_bytes(), b"v2-good")
        rolled_back = registry.rollback(target_model_path=target)
        self.assertTrue(rolled_back.accepted)
        self.assertEqual(target.read_bytes(), b"v1-model")

    def test_registry_publishes_manifest_and_restores_it_on_failure_and_rollback(self) -> None:
        root = self.base / "manifest-bundle"
        resources = root / "resources"
        manifest_path = resources / "ocr" / "skill_refiner_manifest.json"
        target = resources / "ocr" / "models" / "symbol" / "symbol-cnn.onnx"
        rapid = resources / "ocr" / "models" / "rapid" / "test-rapid.onnx"
        rapid.parent.mkdir(parents=True)
        target.parent.mkdir(parents=True)
        rapid.write_bytes(b"rapid-model")
        target.write_bytes(b"old-model")

        def digest(payload: bytes) -> str:
            return hashlib.sha256(payload).hexdigest()

        manifest = {
            "schema": 1,
            "protocol_version": 1,
            "model_version": "base+rapid-test-rapid",
            "runtime": {
                "intra_op_num_threads": 2,
                "inter_op_num_threads": 1,
            },
            "min_text_confidence": 0.35,
            "rapid": {
                "model_id": "test-rapid",
                "path": "models/rapid/test-rapid.onnx",
                "sha256": digest(b"rapid-model"),
                "size": len(b"rapid-model"),
            },
            "symbol": {
                "model_id": "base",
                "path": "models/symbol/symbol-cnn.onnx",
                "sha256": digest(b"old-model"),
                "size": len(b"old-model"),
                "input_size": 28,
                "classes": ["none", "○", "◎", "×"],
                "min_confidence": 0.80,
            },
        }
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        registry = ModelRegistry(root / "registry")
        registry.stage_candidate(b"v1-model", {"font": "a"}, version="v1")

        promoted = registry.promote(
            "v1",
            _promotion_metrics(),
            target_model_path=target,
            manifest_path=manifest_path,
        )
        self.assertTrue(promoted.accepted)
        updated = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(updated["model_version"], "v1+rapid-test-rapid")
        self.assertEqual(updated["symbol"]["sha256"], digest(b"v1-model"))
        self.assertEqual(updated["symbol"]["model_id"], "v1")
        self.assertTrue(promoted.previous_version.startswith("baseline-"))
        load_skill_ocr_manifest(manifest_path)

        rolled_back = registry.rollback(
            target_model_path=target,
            manifest_path=manifest_path,
        )
        self.assertTrue(rolled_back.accepted)
        restored = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(restored["model_version"], "base+rapid-test-rapid")
        self.assertEqual(restored["symbol"]["sha256"], digest(b"old-model"))
        self.assertEqual(target.read_bytes(), b"old-model")

        registry.promote(
            "v1",
            _promotion_metrics(),
            target_model_path=target,
            manifest_path=manifest_path,
        )
        registry.stage_candidate(b"v2-bad-write", {"font": "b"}, version="v2")
        before_model = target.read_bytes()
        before_manifest = manifest_path.read_bytes()
        with patch.object(
            registry,
            "_write_registry",
            side_effect=OSError("registry disk full"),
        ):
            with self.assertRaises(OSError):
                registry.promote(
                    "v2",
                    _promotion_metrics(),
                    target_model_path=target,
                    manifest_path=manifest_path,
                )
        self.assertEqual(target.read_bytes(), before_model)
        self.assertEqual(manifest_path.read_bytes(), before_manifest)
        self.assertEqual(registry.snapshot()["active_version"], "v1")

        real_atomic_write = registry_module.atomic_write_bytes
        registry.stage_candidate(b"v4-model-fail", {"font": "d"}, version="v4")

        def fail_model_replace(path, payload):
            if Path(path) == target.resolve() and payload == b"v4-model-fail":
                raise OSError("model replace failed")
            return real_atomic_write(path, payload)

        with patch.object(
            registry_module,
            "atomic_write_bytes",
            side_effect=fail_model_replace,
        ):
            with self.assertRaises(OSError):
                registry.promote(
                    "v4",
                    _promotion_metrics(),
                    target_model_path=target,
                    manifest_path=manifest_path,
                )
        self.assertEqual(target.read_bytes(), before_model)
        self.assertEqual(manifest_path.read_bytes(), before_manifest)
        self.assertEqual(registry.snapshot()["active_version"], "v1")

        registry.stage_candidate(b"v3-manifest-fail", {"font": "c"}, version="v3")

        def fail_manifest_replace(path, payload):
            if Path(path) == manifest_path.resolve() and payload != before_manifest:
                raise OSError("manifest replace failed")
            return real_atomic_write(path, payload)

        with patch.object(
            registry_module,
            "atomic_write_bytes",
            side_effect=fail_manifest_replace,
        ):
            with self.assertRaises(OSError):
                registry.promote(
                    "v3",
                    _promotion_metrics(),
                    target_model_path=target,
                    manifest_path=manifest_path,
                )
        self.assertEqual(target.read_bytes(), before_model)
        self.assertEqual(manifest_path.read_bytes(), before_manifest)
        self.assertEqual(registry.snapshot()["active_version"], "v1")

    def test_registry_requires_complete_worker_metrics_before_promotion(self) -> None:
        registry = ModelRegistry(self.base / "incomplete-registry")
        accepted, reasons = registry.evaluate_promotion(
            {
                "ordinary_accuracy": 0.95,
                "wrong_locks": 0,
                "out_of_catalog_wrong_locks": 0,
                "circle_swaps": 0,
                "circle_symbol_accuracy": 0.99,
            }
        )
        self.assertFalse(accepted)
        self.assertIn("worker_cold_start_ms missing", reasons)
        self.assertIn("worker_p95_ms missing", reasons)
        self.assertIn("worker_peak_rss_mb missing", reasons)

    @unittest.skipUnless(
        (Path(__file__).resolve().parents[1] / "runtime" / "ocr-bench" / "rapid" / "Scripts" / "python.exe").is_file(),
        "development Worker environment is unavailable",
    )
    def test_worker_selfcheck_passes_for_promoted_manifest_and_rollback(self) -> None:
        project_root = Path(__file__).resolve().parents[1]
        root = self.base / "worker-bundle"
        manifest_path = root / "resources" / "ocr" / "skill_refiner_manifest.json"
        target = root / "resources" / "ocr" / "models" / "symbol" / "symbol-cnn.onnx"
        rapid_target = (
            root
            / "resources"
            / "ocr"
            / "models"
            / "rapid"
            / "japan_PP-OCRv4_rec_mobile.onnx"
        )
        manifest_path.parent.mkdir(parents=True)
        target.parent.mkdir(parents=True)
        rapid_target.parent.mkdir(parents=True)
        shutil.copyfile(project_root / "resources" / "ocr" / "skill_refiner_manifest.json", manifest_path)
        shutil.copyfile(
            project_root / "resources" / "ocr" / "models" / "rapid" / "japan_PP-OCRv4_rec_mobile.onnx",
            rapid_target,
        )
        real_symbol = (
            project_root / "resources" / "ocr" / "models" / "symbol" / "symbol-cnn.onnx"
        ).read_bytes()
        target.write_bytes(real_symbol)
        original_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        registry = ModelRegistry(root / "registry")
        registry.stage_candidate(real_symbol, {"kind": "p0-test"}, version="p0-worker-v1")
        promoted = registry.promote(
            "p0-worker-v1",
            _promotion_metrics(),
            target_model_path=target,
            manifest_path=manifest_path,
        )
        self.assertTrue(promoted.accepted)

        def selfcheck() -> dict[str, object]:
            completed = subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    str(project_root / "scripts" / "skill_ocr_worker_selfcheck.py"),
                    "--manifest",
                    str(manifest_path),
                    "--crop",
                    str(project_root / "reports" / "ocr-benchmark" / "rows_tight" / "r00048.png"),
                ],
                cwd=str(project_root),
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            return json.loads(completed.stdout)

        promoted_check = selfcheck()
        self.assertTrue(promoted_check["ok"])
        self.assertTrue(promoted_check["network_disabled"])
        self.assertTrue(str(promoted_check["model_version"]).startswith("p0-worker-v1+rapid-"))

        rolled_back = registry.rollback(
            target_model_path=target,
            manifest_path=manifest_path,
        )
        self.assertTrue(rolled_back.accepted)
        rollback_check = selfcheck()
        self.assertTrue(rollback_check["ok"])
        self.assertEqual(rollback_check["model_version"], original_manifest["model_version"])

    @unittest.skipUnless(
        (Path(__file__).resolve().parents[1] / "runtime" / "ocr-bench" / "rapid" / "Scripts" / "python.exe").is_file(),
        "development Worker environment is unavailable",
    )
    def test_worker_benchmark_runs_candidate_chain_on_frozen_rows(self) -> None:
        project_root = Path(__file__).resolve().parents[1]
        source_manifest = json.loads(
            (project_root / "reports" / "ocr-benchmark" / "rows_tight_manifest.json").read_text(
                encoding="utf-8"
            )
        )
        selected = [
            row
            for row in source_manifest["rows"]
            if row["row_id"] in {"r00005", "r00048"}
        ]
        self.assertEqual(len(selected), 2)
        subset = self.base / "rows-subset.json"
        subset.write_text(
            json.dumps({"schema": "test.subset", "rows": selected}, ensure_ascii=False),
            encoding="utf-8",
        )
        output = self.base / "worker-benchmark.json"
        completed = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                str(project_root / "scripts" / "skill_ocr_worker_benchmark.py"),
                "--rows-manifest",
                str(subset),
                "--candidate-model",
                str(project_root / "resources" / "ocr" / "models" / "symbol" / "symbol-cnn.onnx"),
                "--candidate-version",
                "p0-smoke",
                "--work-root",
                str(self.base / "worker-bench"),
                "--output",
                str(output),
            ],
            cwd=str(project_root),
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        report = json.loads(output.read_text(encoding="utf-8"))
        summary = report["summary"]
        self.assertEqual(summary["rows"], 2)
        self.assertEqual(summary["worker_errors"], 0)
        self.assertEqual(summary["wrong_locks"], 0)
        self.assertGreater(summary["worker_cold_start_ms"], 0.0)
        self.assertGreater(summary["worker_p95_ms"], 0.0)
        self.assertGreater(summary["worker_peak_rss_mb"], 0.0)
        self.assertTrue(summary["model_version"].startswith("p0-smoke+rapid-"))

    def test_catalog_sync_detects_new_character_requiring_vocab_expansion(self) -> None:
        root = self.base / "catalog-case"
        root.mkdir(parents=True)
        catalog = root / "catalog.json"
        font = root / "font.otf"
        font.write_bytes(b"font-v1")
        catalog.write_text(
            json.dumps(
                {
                    "version": "1",
                    "source": "unit",
                    "items": [
                        {"category": "skill", "canonical_japanese_name": "先行のコツ○"}
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        previous = build_catalog_snapshot(catalog, font)
        baseline_diff = diff_catalog_snapshots(
            None,
            previous,
            supported_characters=set(),
        )
        self.assertFalse(baseline_diff.requires_vocab_expansion)
        catalog.write_text(
            json.dumps(
                {
                    "version": "2",
                    "source": "unit",
                    "items": [
                        {"category": "skill", "canonical_japanese_name": "先行のコツ○"},
                        {"category": "skill", "canonical_japanese_name": "新規×"},
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        current = build_catalog_snapshot(catalog, font)
        diff = diff_catalog_snapshots(
            previous,
            current,
            supported_characters=set("先行のコツ○"),
        )
        self.assertEqual(diff.added_skills, ("新規×",))
        self.assertTrue(diff.catalog_changed)
        self.assertTrue(diff.requires_vocab_expansion)


if __name__ == "__main__":
    unittest.main()
