from __future__ import annotations

import shutil
import unittest
import uuid
from pathlib import Path

from uma_assistant.devices.base import CapturedViewport, ViewportGeometry
from uma_assistant.workflows.task_viewport import ViewportGuard, ViewportGuardError


class FakeViewportBackend:
    def __init__(self, width: int, height: int) -> None:
        self.geometry = ViewportGeometry(width, height)
        self.captures = 0

    def get_viewport_geometry(self) -> ViewportGeometry:
        return self.geometry

    def set_viewport(self, width: int, height: int) -> None:
        self.geometry = ViewportGeometry(width, height)

    def capture_game_viewport(self) -> CapturedViewport:
        self.captures += 1
        return CapturedViewport(
            width=16,
            height=9,
            stride=64,
            pixel_format="BGRA",
            data=bytes(16 * 9 * 4),
        )


class FakeEventLog:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict]] = []

    def write(self, kind: str, message: str, **details) -> None:
        self.events.append((kind, message, details))


class ViewportGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        self.root.mkdir(parents=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_baseline_uses_current_actual_geometry(self) -> None:
        backend = FakeViewportBackend(1736, 982)
        guard = ViewportGuard(backend)

        self.assertEqual(guard.baseline.width, 1736)
        self.assertEqual(guard.baseline.height, 982)
        self.assertEqual(guard.baseline.orientation, "landscape")
        self.assertAlmostEqual(guard.baseline.aspect_ratio, 1736 / 982)

    def test_slight_size_change_with_similar_aspect_ratio_continues(self) -> None:
        backend = FakeViewportBackend(1920, 1080)
        guard = ViewportGuard(backend, aspect_ratio_tolerance=0.05)

        backend.set_viewport(1900, 1070)
        first = guard.ensure()
        backend.set_viewport(1600, 900)
        second = guard.ensure()

        self.assertTrue(first.ok)
        self.assertTrue(second.ok)
        self.assertLess(first.aspect_ratio_delta, 0.05)

    def test_aspect_ratio_change_pauses_and_records_geometry_and_screenshot(self) -> None:
        backend = FakeViewportBackend(1920, 1080)
        events = FakeEventLog()
        guard = ViewportGuard(
            backend,
            screenshots_dir=self.root,
            event_log=events,
        )
        backend.set_viewport(1280, 1024)

        with self.assertRaises(ViewportGuardError) as caught:
            guard.ensure()

        error = caught.exception
        self.assertEqual(error.reason_code, "viewport_aspect_ratio_changed")
        self.assertEqual(error.details["baseline"]["width"], 1920)
        self.assertEqual(error.details["current"]["width"], 1280)
        screenshot = Path(error.details["screenshot_path"])
        self.assertTrue(screenshot.is_file())
        self.assertEqual(backend.captures, 1)
        self.assertEqual(events.events[0][0], "task.observer.viewport_mismatch")

    def test_orientation_change_pauses_even_within_ratio_tolerance(self) -> None:
        backend = FakeViewportBackend(1920, 1080)
        guard = ViewportGuard(backend, aspect_ratio_tolerance=0.05)
        backend.set_viewport(1080, 1920)

        with self.assertRaises(ViewportGuardError) as caught:
            guard.ensure()

        self.assertEqual(caught.exception.reason_code, "viewport_orientation_changed")

    def test_explicit_layout_change_pauses(self) -> None:
        backend = FakeViewportBackend(1920, 1080)
        guard = ViewportGuard(backend, layout_key="landscape_standard")

        with self.assertRaises(ViewportGuardError) as caught:
            guard.ensure(observed_layout_key="landscape_compact")

        self.assertEqual(caught.exception.reason_code, "viewport_layout_changed")


if __name__ == "__main__":
    unittest.main()
