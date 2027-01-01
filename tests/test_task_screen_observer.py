from __future__ import annotations

import shutil
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from uma_assistant.assets.ui_pack import UiPack, UiTemplate
from uma_assistant.devices.base import CapturedViewport, ViewportGeometry
from uma_assistant.recognition.image_analysis import TemplateMatch, VisualPageHint
from uma_assistant.recognition.windows_ocr import OcrLine, OcrResult
from uma_assistant.workflows.page_contracts import PageKind
from uma_assistant.workflows.page_loading import is_loading_text
from uma_assistant.workflows.task_screen_observer import (
    AutoInterventionWatcher,
    StopPointRegistry,
    TaskScreenObserver,
    TaskScreenObserverError,
)
from uma_assistant.workflows.task_viewport import ViewportGuardError


class FakeBackend:
    def __init__(self, *, viewport_width: int = 16, viewport_height: int = 9) -> None:
        self.captures = 0
        self.geometry = ViewportGeometry(viewport_width, viewport_height)
        self.captured = CapturedViewport(
            width=16,
            height=9,
            stride=64,
            pixel_format="BGRA",
            data=bytes(16 * 9 * 4),
        )

    def capture_game_viewport(self) -> CapturedViewport:
        self.captures += 1
        return self.captured

    def get_viewport_geometry(self) -> ViewportGeometry:
        return self.geometry

    def set_viewport(self, width: int, height: int) -> None:
        self.geometry = ViewportGeometry(width, height)


class FakeTemplateMatcher:
    def __init__(
        self,
        templates: dict[str, UiTemplate],
        *,
        hits: set[str] | None = None,
        scores: dict[str, float] | None = None,
        visual_page: str = "",
    ) -> None:
        self.ui_pack = UiPack(
            root=Path("."),
            manifest={"display_mode": "landscape"},
            templates=dict(templates),
        )
        self.hits = set(hits or ())
        self.scores = dict(scores or {})
        self.visual_page = visual_page
        self.matched_names: list[str] = []

    def match(self, _screen, template: UiTemplate) -> TemplateMatch | None:
        self.matched_names.append(template.name)
        score = self.scores.get(template.name)
        if template.name in self.hits:
            score = 0.97
        if score is None:
            return None
        return TemplateMatch(
            name=template.name,
            page=template.page,
            score=score,
            threshold=template.threshold,
            bbox=(1, 1, 2, 2),
            center=(2.0, 2.0),
            normalized_center=(0.5, 0.5),
        )

    def best_page(self, _screen) -> VisualPageHint | None:
        if not self.visual_page:
            return None
        return VisualPageHint(self.visual_page, 0.95)


class FakeOcr:
    def __init__(self) -> None:
        self.calls: list[tuple[Path, bool]] = []

    def recognize(self, image_path: Path, *, language: str = "ja") -> OcrResult:
        path = Path(image_path)
        self.calls.append((path, path.exists()))
        return OcrResult(
            language=language,
            image_width=2,
            image_height=2,
            lines=[OcrLine("ホーム ストーリー レース ガチャ 育成")],
        )


class SequenceOcr:
    def __init__(self, texts: list[str]) -> None:
        self.texts = list(texts)
        self.calls = 0

    def recognize(self, _image_path: Path, *, language: str = "ja") -> OcrResult:
        self.calls += 1
        text = self.texts.pop(0) if self.texts else "ホーム"
        return OcrResult(language=language, image_width=2, image_height=2, lines=[OcrLine(text)])


class FakeEventLog:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict]] = []

    def write(self, kind: str, message: str, **details) -> None:
        self.events.append((kind, message, details))


class FakeControl:
    def __init__(self) -> None:
        self.checkpoints: list[str] = []

    def checkpoint(self, name: str = "") -> None:
        self.checkpoints.append(name)


def _templates() -> dict[str, UiTemplate]:
    return {
        "Task.Stop.AlarmFailure": UiTemplate(
            name="Task.Stop.AlarmFailure",
            file="alarm.png",
            page="alarm_failure",
            region=(0.1, 0.1, 0.2, 0.1),
        ),
        "Task.Stop.CompletionConfirm": UiTemplate(
            name="Task.Stop.CompletionConfirm",
            file="completion.png",
            page="completion_confirm",
            region=(0.1, 0.1, 0.2, 0.1),
        ),
        "Task.Stop.HotSpringEvent": UiTemplate(
            name="Task.Stop.HotSpringEvent",
            file="hot_spring.png",
            page=PageKind.HOT_SPRING_EVENT,
            region=(0.1, 0.1, 0.2, 0.1),
        ),
    }


class StopPointRegistryTests(unittest.TestCase):
    def test_default_registry_enables_hot_spring_stop_anchor(self) -> None:
        registry = StopPointRegistry.default()
        self.assertEqual(
            [anchor.key for anchor in registry.active],
            ["alarm_failure", "completion_confirm", "hot_spring_event"],
        )
        self.assertEqual(registry.reserved, ())

    def test_hot_spring_anchor_has_expected_template(self) -> None:
        anchor = StopPointRegistry.default().get("hot_spring_event")
        self.assertEqual(anchor.template_name, "Task.Stop.HotSpringEvent")
        self.assertFalse(anchor.reserved)


class AutoInterventionWatcherTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        self.root.mkdir(parents=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_probe_matches_only_active_stop_anchors_and_reuses_capture(self) -> None:
        backend = FakeBackend()
        matcher = FakeTemplateMatcher(
            _templates(),
            hits={"Task.Stop.AlarmFailure"},
        )
        events = FakeEventLog()
        watcher = AutoInterventionWatcher(
            backend,
            matcher,
            event_log=events,
            probe_interval_seconds=0,
        )

        result = watcher.probe_once()

        self.assertIsNotNone(result.hit)
        assert result.hit is not None
        self.assertEqual(result.hit.anchor.page_kind, PageKind.ALARM_FAILURE)
        self.assertEqual(backend.captures, 1)
        self.assertEqual(
            matcher.matched_names,
            [
                "Task.Stop.AlarmFailure",
                "Task.Stop.CompletionConfirm",
                "Task.Stop.HotSpringEvent",
            ],
        )
        self.assertEqual(result.active_anchor_count, 3)
        self.assertEqual(result.reserved_anchor_count, 0)
        self.assertEqual(result.bgr.shape[:2], (9, 16))
        self.assertEqual(events.events[0][0], "task.observer.anchor_probe")
        self.assertTrue(events.events[0][2]["hit"])

    def test_wait_limit_uses_configured_sleep_without_ocr_or_screenshots(self) -> None:
        backend = FakeBackend()
        matcher = FakeTemplateMatcher(_templates())
        sleeps: list[float] = []
        control = FakeControl()
        watcher = AutoInterventionWatcher(
            backend,
            matcher,
            probe_interval_seconds=4.5,
            control=control,
            sleep=sleeps.append,
        )

        result = watcher.wait_for_intervention(max_probes=2)

        self.assertIsNone(result)
        self.assertEqual(backend.captures, 2)
        self.assertEqual(sleeps, [4.5])
        self.assertIn("task_observer:anchor_probe", control.checkpoints)
        self.assertIn("task_observer:anchor_wait", control.checkpoints)

    def test_slow_anchor_captures_increase_next_probe_interval(self) -> None:
        backend = FakeBackend()
        matcher = FakeTemplateMatcher(_templates())
        sleeps: list[float] = []
        events = FakeEventLog()
        watcher = AutoInterventionWatcher(
            backend,
            matcher,
            event_log=events,
            probe_interval_seconds=3.0,
            max_probe_interval_seconds=15.0,
            sleep=sleeps.append,
        )

        with mock.patch(
            "uma_assistant.workflows.task_screen_observer.time.perf_counter",
            side_effect=[0.0, 0.01, 1.0, 2.2, 3.0, 4.1],
        ):
            result = watcher.wait_for_intervention(max_probes=3)

        self.assertIsNone(result)
        self.assertEqual(sleeps, [3.0, 4.5])
        backoff = [event for event in events.events if event[0] == "task.observer.anchor_probe_backoff"]
        self.assertEqual(len(backoff), 1)
        self.assertEqual(backoff[0][2]["slow_streak"], 1)
        self.assertEqual(backoff[0][2]["next_interval_seconds"], 4.5)

    def test_miss_logs_best_anchor_score_below_threshold(self) -> None:
        backend = FakeBackend()
        matcher = FakeTemplateMatcher(
            _templates(),
            scores={
                "Task.Stop.AlarmFailure": 0.79,
                "Task.Stop.CompletionConfirm": 0.12,
            },
        )
        events = FakeEventLog()
        watcher = AutoInterventionWatcher(
            backend,
            matcher,
            event_log=events,
            probe_interval_seconds=0,
        )

        result = watcher.probe_once()

        self.assertIsNone(result.hit)
        details = events.events[0][2]
        self.assertFalse(details["hit"])
        self.assertEqual(details["score"], 0.0)
        self.assertEqual(details["best_score"], 0.79)
        self.assertEqual(details["best_anchor_key"], "alarm_failure")
        self.assertEqual(details["best_matches"][0]["score"], 0.79)
        self.assertFalse(details["best_matches"][0]["matched"])

    def test_wait_fails_clearly_when_no_active_anchor_asset_exists(self) -> None:
        watcher = AutoInterventionWatcher(
            FakeBackend(),
            FakeTemplateMatcher({}),
            probe_interval_seconds=0,
        )
        with self.assertRaises(TaskScreenObserverError):
            watcher.wait_for_intervention(max_probes=1)

    def test_slight_viewport_resize_continues_anchor_probe(self) -> None:
        backend = FakeBackend(viewport_width=1920, viewport_height=1080)
        matcher = FakeTemplateMatcher(
            _templates(),
            hits={"Task.Stop.AlarmFailure"},
        )
        watcher = AutoInterventionWatcher(
            backend,
            matcher,
            screenshots_dir=self.root,
            probe_interval_seconds=0,
        )
        backend.set_viewport(1880, 1060)

        result = watcher.probe_once()

        self.assertIsNotNone(result.hit)
        assert result.hit is not None
        self.assertEqual(result.hit.anchor.key, "alarm_failure")
        self.assertEqual(list(self.root.glob("task-viewport-mismatch-*.png")), [])

    def test_aspect_ratio_change_pauses_before_anchor_match(self) -> None:
        backend = FakeBackend(viewport_width=1920, viewport_height=1080)
        matcher = FakeTemplateMatcher(
            _templates(),
            hits={"Task.Stop.AlarmFailure"},
        )
        events = FakeEventLog()
        watcher = AutoInterventionWatcher(
            backend,
            matcher,
            screenshots_dir=self.root,
            event_log=events,
            probe_interval_seconds=0,
        )
        backend.set_viewport(1280, 1024)

        with self.assertRaises(ViewportGuardError) as caught:
            watcher.probe_once()

        self.assertEqual(caught.exception.reason_code, "viewport_aspect_ratio_changed")
        self.assertEqual(matcher.matched_names, [])
        self.assertEqual(backend.captures, 1)
        screenshot = Path(caught.exception.details["screenshot_path"])
        self.assertTrue(screenshot.is_file())
        self.assertIn("task.observer.viewport_mismatch", [event[0] for event in events.events])

    def test_orientation_change_pauses_before_anchor_match(self) -> None:
        backend = FakeBackend(viewport_width=1920, viewport_height=1080)
        matcher = FakeTemplateMatcher(
            _templates(),
            hits={"Task.Stop.CompletionConfirm"},
        )
        watcher = AutoInterventionWatcher(
            backend,
            matcher,
            screenshots_dir=self.root,
            probe_interval_seconds=0,
        )
        backend.set_viewport(1080, 1920)

        with self.assertRaises(ViewportGuardError) as caught:
            watcher.probe_once()

        self.assertEqual(caught.exception.reason_code, "viewport_orientation_changed")
        self.assertEqual(matcher.matched_names, [])


class TaskScreenObserverTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        self.root.mkdir(parents=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_observer_reuses_anchor_capture_and_removes_working_png(self) -> None:
        backend = FakeBackend()
        matcher = FakeTemplateMatcher(
            _templates(),
            hits={"Task.Stop.AlarmFailure"},
            visual_page="home",
        )
        watcher = AutoInterventionWatcher(
            backend,
            matcher,
            probe_interval_seconds=0,
        )
        probe = watcher.probe_once()
        ocr = FakeOcr()
        events = FakeEventLog()
        observer = TaskScreenObserver(
            backend,
            self.root,
            ocr_engine=ocr,
            template_matcher=matcher,
            event_log=events,
        )

        observation = observer.observe(
            probe.captured,
            bgr=probe.bgr,
            anchor_hit=probe.hit,
            retain_image=False,
            run_ocr=True,
        )

        self.assertEqual(backend.captures, 1)
        self.assertTrue(ocr.calls and ocr.calls[0][1])
        self.assertEqual(list(self.root.glob("*.png")), [])
        self.assertEqual(observation.anchor_page_kind, PageKind.ALARM_FAILURE)
        self.assertEqual(observation.ocr_page_hint, "home")
        self.assertEqual(observation.visual.page, "home")
        self.assertFalse(observation.retained_image)
        self.assertEqual(observation.image_path, "")
        observation_event = [event for event in events.events if event[0] == "task.observer.observation"]
        self.assertEqual(len(observation_event), 1)
        self.assertTrue(observation_event[0][2]["capture_reused"])
        self.assertGreater(observation_event[0][2]["working_image_bytes"], 0)

    def test_observer_retains_diagnostic_image_only_when_requested(self) -> None:
        observer = TaskScreenObserver(
            FakeBackend(),
            self.root,
            ocr_engine=FakeOcr(),
        )

        observation = observer.observe(retain_image=True, run_ocr=False)

        self.assertTrue(observation.retained_image)
        self.assertTrue(Path(observation.image_path).is_file())
        self.assertGreater(Path(observation.image_path).stat().st_size, 0)

    def test_observer_waits_for_loading_text_to_clear_before_returning(self) -> None:
        backend = FakeBackend()
        ocr = SequenceOcr(["NOWLoading..", "ホーム ストーリー レース"])
        events = FakeEventLog()
        sleeps: list[float] = []
        observer = TaskScreenObserver(
            backend,
            self.root,
            ocr_engine=ocr,
            event_log=events,
            loading_timeout_seconds=1.0,
            loading_poll_interval_seconds=0.0,
            sleep=sleeps.append,
        )

        observation = observer.observe_stable(run_ocr=True)

        self.assertIn("ホーム", observation.ocr_text)
        self.assertEqual(backend.captures, 2)
        self.assertEqual(ocr.calls, 2)
        self.assertEqual(sleeps, [0.0])
        kinds = [event[0] for event in events.events]
        self.assertIn("task.observer.loading_wait", kinds)
        self.assertIn("task.observer.loading_cleared", kinds)

    def test_observer_pauses_when_loading_never_clears(self) -> None:
        events = FakeEventLog()
        observer = TaskScreenObserver(
            FakeBackend(),
            self.root,
            ocr_engine=SequenceOcr(["読み込み中"]),
            event_log=events,
            loading_timeout_seconds=0.0,
            loading_poll_interval_seconds=0.0,
        )

        with self.assertRaises(TaskScreenObserverError):
            observer.observe_stable(run_ocr=True)

        self.assertIn("task.observer.loading_timeout", [event[0] for event in events.events])

    def test_loading_timeout_excludes_time_spent_paused(self) -> None:
        paused = [0.0]

        class PausingControl:
            def __init__(self) -> None:
                self.paused_once = False

            def checkpoint(self, name: str = "") -> None:
                if name != "task_observer:loading_wait" or self.paused_once:
                    return
                self.paused_once = True
                started = time.monotonic()
                time.sleep(0.2)
                paused[0] += time.monotonic() - started

            def snapshot(self):
                return type("Snapshot", (), {"paused_seconds": paused[0]})()

        observer = TaskScreenObserver(
            FakeBackend(),
            self.root,
            ocr_engine=SequenceOcr(["読み込み中", "NOWLoading..", "ホーム"]),
            control=PausingControl(),
            loading_timeout_seconds=0.05,
            loading_poll_interval_seconds=0.0,
            sleep=lambda _seconds: None,
        )

        observation = observer.observe_stable(run_ocr=True)

        self.assertEqual(observation.ocr_text, "ホーム")
        self.assertGreaterEqual(paused[0], 0.15)

    def test_connecting_overlay_is_treated_as_loading(self) -> None:
        self.assertTrue(is_loading_text("Connecting..."))
        self.assertTrue(is_loading_text("通信中"))


if __name__ == "__main__":
    unittest.main()
