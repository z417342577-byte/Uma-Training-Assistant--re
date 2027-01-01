from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
import unittest
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from uma_assistant.recognition.windows_ocr import OcrLine, OcrResult
from uma_assistant.recognition.skill_learning import LearningCollector, LearningSample
from uma_assistant.replay import (
    replay_page_classification,
    replay_support_detail_recognition,
    replay_task_page_classification,
)
from uma_assistant.runtime.diagnostics import (
    DIAGNOSTIC_PROFILES,
    DiagnosticPackageBuilder,
    redact_text,
    sanitize_diagnostic_value,
)
from uma_assistant.runtime.artifacts import cleanup_skill_learning_samples
from uma_assistant.runtime.event_log import EventLog
from uma_assistant.runtime.paths import AppPaths
from uma_assistant.runtime.screenshots import save_bgra_png
from uma_assistant.service import AppService


class DiagnosticsAndReplayTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        self.root.mkdir(parents=True)
        self.service = AppService(AppPaths(self.root / "app"), bundled_catalog_path=self.root / "missing.json")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    @staticmethod
    def _png(path: Path) -> None:
        captured = SimpleNamespace(width=2, height=2, stride=8, data=bytes(16))
        save_bgra_png(path, captured)

    def test_diagnostic_bundle_redacts_secrets_and_includes_trace_and_screenshots(self) -> None:
        screenshot = self.service.paths.screenshots_dir / "scan-support-detail-0001.png"
        self._png(screenshot)
        self.service.event_log.write(
            "llm.trace",
            "Bearer abcdefghijklmnop sk-1234567890abcdef",
            api_key="hidden-value",
            total_tokens=123,
            response_snippet="sk-1234567890abcdef",
        )
        target = self.service.export_diagnostic_bundle()
        self.assertTrue(target.is_file())
        with zipfile.ZipFile(target) as archive:
            names = set(archive.namelist())
            self.assertIn("manifest.json", names)
            self.assertIn("events.jsonl", names)
            self.assertIn("settings.json", names)
            self.assertIn("screenshots/scan-support-detail-0001.png", names)
            events_text = archive.read("events.jsonl").decode("utf-8")
            settings = json.loads(archive.read("settings.json").decode("utf-8"))
        self.assertNotIn("sk-1234567890abcdef", events_text)
        self.assertNotIn("abcdefghijklmnop", events_text)
        self.assertIn("[REDACTED]", events_text)
        self.assertEqual(settings["llm_api_key_env"], "[REDACTED]")
        event = next(
            json.loads(line) for line in events_text.splitlines() if json.loads(line).get("kind") == "llm.trace"
        )
        self.assertEqual(event["details"]["total_tokens"], 123)
        self.assertEqual(event["details"]["api_key"], "[REDACTED]")

    def test_sanitize_diagnostic_value_keeps_non_secret_usage_counts(self) -> None:
        value = sanitize_diagnostic_value(
            {
                "prompt_tokens": 10,
                "total_tokens": 20,
                "access_token": "secret",
                "Authorization": "Bearer abcdefghijk",
                "trainer_id": "123 456 789",
                "path": r"C:\Users\ExampleUser\AppData\Local\UmaTrainingAssistant",
            }
        )
        self.assertEqual(value["prompt_tokens"], 10)
        self.assertEqual(value["total_tokens"], 20)
        self.assertEqual(value["access_token"], "[REDACTED]")
        self.assertEqual(value["Authorization"], "[REDACTED]")
        self.assertEqual(value["trainer_id"], "[REDACTED]")
        self.assertEqual(value["path"], r"C:\Users\[USER]\AppData\Local\UmaTrainingAssistant")
        self.assertEqual(redact_text("训练员 123-456-789 C:/Users/ExampleUser/game"), "训练员 [TRAINER_ID] C:/Users/[USER]/game")

    def test_default_diagnostic_bundle_is_standard_and_resizes_key_screenshot(self) -> None:
        screenshot = self.service.paths.screenshots_dir / "frame-123456789.png"
        Image.new("RGB", (2000, 1000), (80, 120, 160)).save(screenshot)
        self.service.event_log.write("scan.failed", "详情识别失败", screenshot=str(screenshot))

        target = self.service.export_diagnostic_bundle()
        with zipfile.ZipFile(target) as archive:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            bundled_name = next(name for name in archive.namelist() if name.startswith("screenshots/"))
            bundled = Image.open(io.BytesIO(archive.read(bundled_name)))
            self.assertEqual(bundled.size, (1280, 640))

        self.assertEqual(manifest["schema"], "uma.diagnostics.bundle.v2")
        self.assertEqual(manifest["profile"]["key"], "standard")
        self.assertEqual(manifest["event_window"]["limit"], 2000)
        self.assertEqual(manifest["screenshot_limit"], 15)
        self.assertEqual(manifest["size_limit_bytes"], 25 * 1024 * 1024)
        self.assertTrue(manifest["screenshot_details"][0]["resized"])
        self.assertEqual(manifest["screenshot_details"][0]["reason"], "scan.failed:screenshot")
        self.assertNotIn("123456789", bundled_name)
        self.assertNotIn("123456789", manifest["screenshot_details"][0]["source"])

    def test_minimal_profile_applies_time_and_event_limits_without_screenshots(self) -> None:
        screenshot = self.service.paths.screenshots_dir / "ignored.png"
        self._png(screenshot)
        now = datetime.now(timezone.utc)
        old_timestamp = (now - timedelta(hours=3)).isoformat()
        with self.service.event_log.path.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {"timestamp": old_timestamp, "kind": "scan.old_marker", "message": "old", "details": {}}
                )
                + "\n"
            )
        for index in range(510):
            self.service.event_log.write("scan.page", f"page-{index}")

        target = self.service.export_diagnostic_bundle(profile="minimal", include_screenshots=False)
        with zipfile.ZipFile(target) as archive:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            events = [json.loads(line) for line in archive.read("events.jsonl").decode("utf-8").splitlines()]
            names = archive.namelist()

        self.assertEqual(manifest["profile"]["key"], "minimal")
        self.assertEqual(manifest["event_window"]["limit"], 500)
        self.assertEqual(len(events), 500)
        self.assertTrue(manifest["event_window"]["truncated"])
        self.assertGreater(manifest["event_window"]["window_events"], 500)
        self.assertNotIn("scan.old_marker", {item["kind"] for item in events})
        self.assertFalse(manifest["screenshots_sent"])
        self.assertFalse(any(name.startswith("screenshots/") for name in names))

    def test_error_event_screenshot_takes_priority_over_newer_unreferenced_frame(self) -> None:
        recent = self.service.paths.screenshots_dir / "recent.png"
        error = self.service.paths.screenshots_dir / "error.png"
        self._png(recent)
        self._png(error)
        now = datetime.now(timezone.utc)
        os.utime(error, ((now - timedelta(hours=1)).timestamp(), (now - timedelta(hours=1)).timestamp()))
        self.service.event_log.write("task.failed", "任务失败", screenshot=str(error))

        builder = DiagnosticPackageBuilder(self.service.paths, self.service.event_log)
        target = builder.build(
            settings=self.service.settings(),
            dashboard=self.service.dashboard(),
            max_screenshots=1,
            now=now,
        )
        with zipfile.ZipFile(target) as archive:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        self.assertEqual([item["source"] for item in manifest["screenshot_details"]], ["error.png"])

    def test_archive_byte_budget_drops_oldest_oversized_events_and_skips_screenshots(self) -> None:
        screenshot = self.service.paths.screenshots_dir / "budget.png"
        Image.new("RGB", (100, 100), (10, 20, 30)).save(screenshot)
        self.service.event_log.write("scan.failed", "large", payload="x" * 100_000, screenshot=str(screenshot))
        builder = DiagnosticPackageBuilder(self.service.paths, self.service.event_log)
        target = builder.build(
            settings=self.service.settings(),
            dashboard=self.service.dashboard(),
            max_total_bytes=64 * 1024,
            now=datetime.now(timezone.utc),
        )
        self.assertLessEqual(target.stat().st_size, 64 * 1024)
        with zipfile.ZipFile(target) as archive:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            names = archive.namelist()
        self.assertEqual(manifest["event_window"]["events"], 0)
        self.assertTrue(manifest["event_window"]["truncated"])
        self.assertFalse(any(name.startswith("screenshots/") for name in names))

    def test_retention_cleanup_removes_expired_screenshots_and_log_events_only(self) -> None:
        old_shot = self.service.paths.screenshots_dir / "old.png"
        new_shot = self.service.paths.screenshots_dir / "new.png"
        self._png(old_shot)
        self._png(new_shot)
        now = datetime.now(timezone.utc)
        old_timestamp = now - timedelta(days=8)
        os.utime(old_shot, (old_timestamp.timestamp(), old_timestamp.timestamp()))
        with self.service.event_log.path.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {"timestamp": old_timestamp.isoformat(), "kind": "scan.expired_marker", "message": "old", "details": {}}
                )
                + "\n"
            )
        self.service.event_log.write("scan.current_marker", "current")

        removed = self.service.cleanup_expired_artifacts(now=now)
        kinds = [item["kind"] for item in self.service.event_log.tail(200)]
        self.assertEqual(removed["screenshots_removed"], 1)
        self.assertGreaterEqual(removed["log_events_removed"], 1)
        self.assertFalse(old_shot.exists())
        self.assertTrue(new_shot.exists())
        self.assertNotIn("scan.expired_marker", kinds)
        self.assertIn("scan.current_marker", kinds)
        self.assertIn("maintenance.retention_cleanup", kinds)

    def test_startup_retention_cleanup_runs_with_configured_defaults(self) -> None:
        paths = AppPaths(self.root / "startup-retention")
        paths.ensure()
        old_shot = paths.screenshots_dir / "expired-at-startup.png"
        self._png(old_shot)
        old_timestamp = (datetime.now(timezone.utc) - timedelta(days=8)).timestamp()
        os.utime(old_shot, (old_timestamp, old_timestamp))

        AppService(paths, bundled_catalog_path=self.root / "missing.json")
        self.assertFalse(old_shot.exists())

    def test_learning_samples_use_independent_retention_policy(self) -> None:
        learning_root = self.service.paths.skill_ocr_learning_dir
        collector = LearningCollector(learning_root)
        self.assertTrue(
            collector.enqueue(
                LearningSample(
                    crop_png=b"within-retention-window",
                    source_hash="within",
                    image_width=40,
                    image_height=20,
                    candidate_text="within",
                )
            )
        )
        self.assertTrue(
            collector.enqueue(
                LearningSample(
                    crop_png=b"expired-learning-sample",
                    source_hash="expired",
                    image_width=40,
                    image_height=20,
                    candidate_text="expired",
                )
            )
        )
        self.assertTrue(collector.flush())
        collector.close()
        now = datetime.now(timezone.utc)
        with sqlite3.connect(learning_root / "samples.sqlite3") as connection:
            connection.execute(
                "UPDATE learning_samples SET created_at = ? WHERE candidate_text = ?",
                ((now - timedelta(days=30)).isoformat(), "within"),
            )
            connection.execute(
                "UPDATE learning_samples SET created_at = ? WHERE candidate_text = ?",
                ((now - timedelta(days=200)).isoformat(), "expired"),
            )
            rows = connection.execute(
                "SELECT candidate_text, image_path FROM learning_samples"
            ).fetchall()
        image_paths = {candidate: learning_root / image_path for candidate, image_path in rows}
        old_shot = self.service.paths.screenshots_dir / "expired.png"
        self._png(old_shot)
        old_timestamp = (now - timedelta(days=8)).timestamp()
        os.utime(old_shot, (old_timestamp, old_timestamp))

        removed = self.service.cleanup_expired_artifacts(now=now)

        self.assertFalse(old_shot.exists())
        self.assertTrue(image_paths["within"].is_file())
        self.assertFalse(image_paths["expired"].exists())
        self.assertEqual(removed["screenshots_removed"], 1)
        self.assertEqual(removed["skill_learning_images_removed"], 1)
        self.assertEqual(removed["skill_learning_records_removed"], 1)
        with sqlite3.connect(learning_root / "samples.sqlite3") as connection:
            remaining = connection.execute(
                "SELECT candidate_text FROM learning_samples"
            ).fetchall()
        self.assertEqual(remaining, [("within",)])

    def test_periodic_cleanup_uses_independent_six_hour_and_daily_intervals(self) -> None:
        now = datetime.now(timezone.utc)
        learning_root = self.service.paths.skill_ocr_learning_dir
        collector = LearningCollector(learning_root)
        collector.enqueue(
            LearningSample(
                crop_png=b"old-learning-sample",
                source_hash="old",
                image_width=40,
                image_height=20,
                candidate_text="old",
            )
        )
        self.assertTrue(collector.flush())
        collector.close()
        with sqlite3.connect(learning_root / "samples.sqlite3") as connection:
            connection.execute(
                "UPDATE learning_samples SET created_at = ?",
                ((now - timedelta(days=200)).isoformat(),),
            )
            image_path = learning_root / connection.execute(
                "SELECT image_path FROM learning_samples"
            ).fetchone()[0]
        old_shot = self.service.paths.screenshots_dir / "expired-scheduled.png"
        self._png(old_shot)
        old_timestamp = (now - timedelta(days=8)).timestamp()
        os.utime(old_shot, (old_timestamp, old_timestamp))
        self.service._last_screenshot_cleanup_at = now - timedelta(hours=5)
        self.service._last_skill_learning_cleanup_at = now - timedelta(hours=20)

        throttled = self.service.maybe_cleanup_expired_artifacts(now=now)

        self.assertTrue(old_shot.exists())
        self.assertTrue(image_path.exists())
        self.assertEqual(sum(throttled.values()), 0)

        after_six_hours = now + timedelta(hours=2)
        screenshot_cleanup = self.service.maybe_cleanup_expired_artifacts(now=after_six_hours)

        self.assertFalse(old_shot.exists())
        self.assertTrue(image_path.exists())
        self.assertEqual(screenshot_cleanup["screenshots_removed"], 1)
        self.assertEqual(screenshot_cleanup["skill_learning_images_removed"], 0)

        after_daily_policy = now + timedelta(hours=5)
        learning_cleanup = self.service.maybe_cleanup_expired_artifacts(now=after_daily_policy)

        self.assertFalse(image_path.exists())
        self.assertEqual(learning_cleanup["skill_learning_images_removed"], 1)
        self.assertEqual(learning_cleanup["skill_learning_records_removed"], 1)

    def test_learning_sample_cleanup_enforces_total_size_limit(self) -> None:
        learning_root = self.service.paths.skill_ocr_learning_dir
        collector = LearningCollector(learning_root)
        for index in range(3):
            collector.enqueue(
                LearningSample(
                    crop_png=f"sample-{index:02d}".encode("ascii"),
                    source_hash=str(index),
                    image_width=40,
                    image_height=20,
                    candidate_text=str(index),
                )
            )
        self.assertTrue(collector.flush())
        collector.close()
        now = datetime.now(timezone.utc)
        with sqlite3.connect(learning_root / "samples.sqlite3") as connection:
            for index in range(3):
                connection.execute(
                    "UPDATE learning_samples SET created_at = ? WHERE candidate_text = ?",
                    ((now - timedelta(days=3 - index)).isoformat(), str(index)),
                )
            rows = connection.execute(
                "SELECT created_at, image_path FROM learning_samples ORDER BY created_at"
            ).fetchall()
        oldest_image = learning_root / rows[0][1]

        result = cleanup_skill_learning_samples(
            learning_root,
            retention_days=180,
            max_total_bytes=20,
            now=now,
        )

        self.assertFalse(oldest_image.exists())
        self.assertEqual(result, {"images_removed": 1, "records_removed": 1})

    def test_event_log_rotates_and_prunes_all_shards(self) -> None:
        log = EventLog(self.root / "rotated" / "events.jsonl", max_bytes=300, backup_count=2)
        for index in range(8):
            log.write("test.event", f"event-{index}", payload="x" * 120)
        self.assertTrue(log._archive_path(1).is_file())
        messages = [item["message"] for item in log.tail(20)]
        self.assertEqual(messages[-1], "event-7")
        self.assertEqual(messages, sorted(messages, key=lambda item: int(item.split("-")[-1])))
        self.assertLessEqual(len(list(log.path.parent.glob("events.jsonl*"))), 3)

        cutoff = datetime.now(timezone.utc) - timedelta(hours=1)
        old = {"timestamp": (cutoff - timedelta(hours=2)).isoformat(), "kind": "old", "message": "old", "details": {}}
        fresh = {"timestamp": (cutoff + timedelta(minutes=30)).isoformat(), "kind": "new", "message": "new", "details": {}}
        for path in (log._archive_path(1), log.path):
            path.write_text(json.dumps(old) + "\n" + json.dumps(fresh) + "\n", encoding="utf-8")
        removed = log.prune_before(cutoff)
        self.assertGreaterEqual(removed, 2)
        remaining = [item["kind"] for item in log.tail(20)]
        self.assertNotIn("old", remaining)
        self.assertIn("new", remaining)

    def test_offline_page_replay_classifies_saved_frames(self) -> None:
        directory = self.root / "frames"
        directory.mkdir()
        self._png(directory / "navigation-001.png")
        self._png(directory / "navigation-002.png")

        class FakeOcr:
            def recognize(self, image_path, *, language="ja", crop=None, scale=1.0):
                texts = {
                    1: ["固有ホーナス", "サポト効果", "閉じる"],
                    2: ["プロフィール", "トレーナーID", "123 456 789"],
                }
                return OcrResult(language, 1881, 1058, [OcrLine(text) for text in texts[1 if image_path.name.endswith("001.png") else 2]])

        output = directory / "report.json"
        report = replay_page_classification(directory, ocr_engine=FakeOcr(), output_path=output)
        self.assertEqual([item["page"] for item in report["frames"]], ["support_card_detail", "profile"])
        self.assertEqual(report["counts"], {"profile": 1, "support_card_detail": 1})
        self.assertTrue(output.is_file())

    def test_offline_page_replay_uses_visual_template_evidence(self) -> None:
        directory = self.root / "frames"
        directory.mkdir()
        self._png(directory / "navigation-001.png")

        class FakeOcr:
            def recognize(self, image_path, *, language="ja", crop=None, scale=1.0):
                return OcrResult(language, 1881, 1058, [OcrLine("育成ウマ娘 一覧")])

        class FakeMatcher:
            def best_page(self, source):
                return SimpleNamespace(page="support_card_list", score=0.98)

        report = replay_page_classification(
            directory,
            ocr_engine=FakeOcr(),
            template_matcher=FakeMatcher(),
        )
        frame = report["frames"][0]
        self.assertEqual(frame["page"], "support_card_list")
        self.assertEqual(frame["visual_page"], "support_card_list")
        self.assertEqual(frame["visual_score"], 0.98)

    def test_offline_task_page_replay_reports_manifest_expectations(self) -> None:
        directory = self.root / "task-frames"
        directory.mkdir()
        self._png(directory / "final-confirm.png")
        self._png(directory / "unexpected.png")
        (directory / "capture-manifest.json").write_text(
            json.dumps(
                {
                    "schema": "uma.task-captures.v1",
                    "captures": [
                        {"file": "final-confirm.png", "page_kinds": ["final_confirm"]},
                        {"file": "unexpected.png", "page_kinds": ["completion_confirm"]},
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        class FakeOcr:
            def recognize(self, image_path, *, language="ja", crop=None, scale=1.0):
                text = (
                    ["最終確認", "トレーナーアビリティ自動設定ON", "育成開始"]
                    if Path(image_path).stem == "final-confirm"
                    else ["未知の画面"]
                )
                return OcrResult(language, 2, 2, [OcrLine(item) for item in text])

        output = directory / "report.json"
        report = replay_task_page_classification(
            directory,
            ocr_engine=FakeOcr(),
            output_path=output,
        )

        self.assertEqual(report["schema"], "uma.replay.task_pages.v1")
        self.assertEqual([frame["page_kind"] for frame in report["frames"]], ["final_confirm", ""])
        self.assertEqual([frame["expectation"] for frame in report["frames"]], ["matched", "mismatch"])
        self.assertEqual(report["summary"]["matched"], 1)
        self.assertEqual(report["summary"]["mismatched"], 1)
        self.assertEqual(report["counts"], {"final_confirm": 1, "unknown": 1})
        self.assertTrue(output.is_file())

    def test_offline_task_page_replay_crops_reference_capture_to_runtime_client(self) -> None:
        directory = self.root / "reference-task-frames"
        directory.mkdir()
        Image.new("RGB", (20, 10), color="white").save(directory / "capture.png")

        class FakeOcr:
            def __init__(self) -> None:
                self.sizes: list[tuple[int, int]] = []

            def recognize(self, image_path, *, language="ja", crop=None, scale=1.0):
                with Image.open(image_path) as image:
                    self.sizes.append(image.size)
                return OcrResult(language, 8, 5, [OcrLine("最終確認 育成開始")])

        class FakeMatcher:
            def __init__(self) -> None:
                self.shapes: list[tuple[int, int]] = []

            def best_page(self, source):
                self.shapes.append(tuple(source.shape[:2]))
                return SimpleNamespace(page="final_confirm", score=0.97)

        ocr = FakeOcr()
        matcher = FakeMatcher()
        pack = SimpleNamespace(
            version="test-task-pack",
            manifest={
                "source_capture_size": [20, 10],
                "runtime_client_crop": [1, 2, 8, 5],
            },
        )

        report = replay_task_page_classification(
            directory,
            ui_pack=pack,
            ocr_engine=ocr,
            template_matcher=matcher,
        )

        frame = report["frames"][0]
        self.assertTrue(frame["client_cropped"])
        self.assertEqual(frame["page_kind"], "final_confirm")
        self.assertEqual(frame["source"], "visual")
        self.assertEqual(ocr.sizes, [(8, 5)])
        self.assertEqual(matcher.shapes, [(5, 8)])

    def test_service_exposes_task_page_replay_with_the_dedicated_pack(self) -> None:
        from unittest.mock import patch

        pack_root = self.service.paths.shared_assets_dir / "uma-task-ui-test"
        pack_root.mkdir(parents=True)
        (pack_root / "manifest.json").write_text(
            json.dumps(
                {
                    "pack_version": "test-task-pack",
                    "display_mode": "landscape",
                    "calibrated": True,
                }
            ),
            encoding="utf-8",
        )
        (pack_root / "templates.json").write_text(
            json.dumps({"templates": {}, "points": {}, "boxes": {}}),
            encoding="utf-8",
        )
        directory = self.root / "service-task-replay"
        directory.mkdir()
        self._png(directory / "frame.png")
        report = {
            "summary": {"frames": 1, "matched": 1, "mismatched": 0, "unknown": 0},
            "counts": {"final_confirm": 1},
        }
        with patch(
            "uma_assistant.replay.offline.replay_task_page_classification",
            return_value=report,
        ) as replay:
            actual, output = self.service.replay_task_page_directory(directory)

        self.assertIs(actual, report)
        self.assertIn("replay-task-pages-", output.name)
        self.assertEqual(replay.call_args.kwargs["ui_pack"].version, "test-task-pack")
        events = self.service.event_log.tail(5)
        self.assertIn("replay.task_pages.completed", [event["kind"] for event in events])

    def test_offline_support_detail_replay_uses_saved_screenshots_without_game(self) -> None:
        directory = self.root / "details"
        directory.mkdir()
        self._png(directory / "scan-support-detail-0001.png")

        class FakeOcr:
            def recognize(self, image_path, *, language="ja", crop=None, scale=1.0):
                return OcrResult(language, 1881, 1058, [OcrLine("固有ボーナス"), OcrLine("閉じる")])

        class FakeLlm:
            def complete_json(self, image_path, *, system_prompt, user_prompt, **kwargs):
                return {
                    "page_type": "support_card_detail",
                    "support_card": {
                        "display_name": "[离线卡] チーム",
                        "rarity": "SSR",
                        "card_type": "速度",
                        "limit_break": 4,
                    },
                }

        output = directory / "replay.json"
        report = replay_support_detail_recognition(
            directory,
            FakeLlm(),
            ocr_engine=FakeOcr(),
            output_path=output,
            parse_attempts=1,
        )
        self.assertEqual(report["frames"], 1)
        self.assertEqual(report["parsed"], 1)
        self.assertEqual(report["failed"], 0)
        self.assertEqual(report["records"][0]["display_name"], "[离线卡]チーム")
        self.assertEqual(report["records"][0]["metadata"]["replay_file"], "scan-support-detail-0001.png")
        self.assertTrue(output.is_file())


if __name__ == "__main__":
    unittest.main()
