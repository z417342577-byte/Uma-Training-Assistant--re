from __future__ import annotations

import shutil
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from uma_assistant.devices.base import ViewportGeometry
from uma_assistant.domain.enums import DeviceKind
from uma_assistant.domain.models import DeviceDescriptor
from uma_assistant.runtime.paths import AppPaths
from uma_assistant.service import AppService
from uma_assistant.windowing import ClientSizeChoice, GameWindowManager, WindowPlacement, WindowRect, WindowState


class FakeWindowAdapter:
    def __init__(self) -> None:
        self.hwnd = 101
        self.visible = True
        self.hung = False
        self.frame_width = 16
        self.frame_height = 39
        self.outer = WindowRect(100, 120, 1016, 639)
        self.client_width = 1000
        self.client_height = 600
        self.work_area = WindowRect(0, 0, 1920, 1040)
        self.monitor_rect = WindowRect(0, 0, 1920, 1080)
        self.minimized = False
        self.maximized = False
        self.show_command = 1
        self.placed_rects: list[WindowRect] = []
        self.first_resize_bias = (0, 0)
        self._persistent_resize_bias = (0, 0)
        self.fail_after_mutation = False
        self._resize_attempts = 0

    def is_window(self, hwnd: int) -> bool:
        return hwnd == self.hwnd

    def is_visible(self, hwnd: int) -> bool:
        return self.visible

    def is_hung(self, hwnd: int) -> bool:
        return self.hung

    def _placement(self) -> WindowPlacement:
        return WindowPlacement(
            flags=0,
            show_command=self.show_command,
            min_x=-32000,
            min_y=-32000,
            max_x=100,
            max_y=100,
            normal_rect=self.outer,
        )

    def read_state(self, hwnd: int) -> WindowState:
        outer = self.outer
        client_width = self.client_width
        client_height = self.client_height
        if self.maximized:
            outer = self.work_area
            client_width = outer.width - self.frame_width
            client_height = outer.height - self.frame_height
        return WindowState(
            outer_rect=outer,
            client_width=client_width,
            client_height=client_height,
            client_x=outer.left + 8,
            client_y=outer.top + 31,
            dpi_scale=1.0,
            minimized=self.minimized,
            maximized=self.maximized,
            placement=self._placement(),
            monitor_rect=self.monitor_rect,
            work_area=self.work_area,
        )

    def show_normal(self, hwnd: int) -> None:
        self.minimized = False
        self.maximized = False
        self.show_command = 1

    def set_window_rect(self, hwnd: int, rect: WindowRect) -> None:
        self._resize_attempts += 1
        self.placed_rects.append(rect)
        if self._resize_attempts == 1 and self.first_resize_bias != (0, 0):
            self._persistent_resize_bias = self.first_resize_bias
        bias_x, bias_y = self._persistent_resize_bias
        self.outer = rect
        self.client_width = max(1, rect.width - self.frame_width - bias_x)
        self.client_height = max(1, rect.height - self.frame_height - bias_y)
        if self.fail_after_mutation:
            self.fail_after_mutation = False
            raise OSError("simulated SetWindowPos failure")

    def restore_placement(self, hwnd: int, placement: WindowPlacement) -> None:
        self.outer = placement.normal_rect
        self.client_width = max(1, self.outer.width - self.frame_width)
        self.client_height = max(1, self.outer.height - self.frame_height)
        self.show_command = placement.show_command
        self.minimized = placement.show_command == 2
        self.maximized = placement.show_command == 3
        if self.maximized:
            self.outer = self.work_area


class GameWindowManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.adapter = FakeWindowAdapter()
        self.manager = GameWindowManager(self.adapter)
        self.target = ClientSizeChoice("1600x900", "1600 × 900", 1600, 900)

    def test_apply_sets_client_area_and_restore_returns_to_original_rect(self) -> None:
        original = self.adapter.outer
        result = self.manager.apply(self.adapter.hwnd, self.target)

        self.assertTrue(result.ok)
        self.assertTrue(result.changed)
        self.assertEqual((result.state.client_width, result.state.client_height), (1600, 900))
        self.assertEqual(self.adapter.outer, WindowRect(100, 120, 1616, 939))
        self.assertTrue(self.manager.has_saved_state)

        restored = self.manager.restore()
        self.assertTrue(restored.ok)
        self.assertTrue(restored.restored)
        self.assertEqual(self.adapter.outer, original)
        self.assertFalse(self.manager.has_saved_state)

    def test_existing_target_size_is_noop_without_creating_restore_state(self) -> None:
        self.adapter.client_width = 1600
        self.adapter.client_height = 900
        self.adapter.outer = WindowRect(100, 120, 1616, 939)

        result = self.manager.apply(self.adapter.hwnd, self.target)

        self.assertTrue(result.ok)
        self.assertFalse(result.changed)
        self.assertTrue(result.already_target)
        self.assertEqual(self.adapter.placed_rects, [])
        self.assertFalse(self.manager.has_saved_state)

    def test_client_size_mismatch_is_corrected_once(self) -> None:
        self.adapter.first_resize_bias = (1, 1)

        result = self.manager.apply(self.adapter.hwnd, self.target)

        self.assertTrue(result.ok)
        self.assertEqual((result.state.client_width, result.state.client_height), (1600, 900))
        self.assertEqual(len(self.adapter.placed_rects), 2)

    def test_target_outer_window_larger_than_work_area_is_rejected(self) -> None:
        oversized = ClientSizeChoice("1920x1080", "1920 × 1080", 1920, 1080)
        original = self.adapter.outer

        result = self.manager.apply(self.adapter.hwnd, oversized)

        self.assertFalse(result.ok)
        self.assertEqual(self.adapter.outer, original)
        self.assertEqual(self.adapter.placed_rects, [])
        self.assertFalse(self.manager.has_saved_state)

    def test_fullscreen_like_window_is_rejected(self) -> None:
        self.adapter.outer = WindowRect(0, 0, 1920, 1080)
        self.adapter.client_width = 1920
        self.adapter.client_height = 1080
        self.adapter.frame_width = 0
        self.adapter.frame_height = 0

        result = self.manager.apply(self.adapter.hwnd, self.target)

        self.assertFalse(result.ok)
        self.assertIn("全屏", result.message)
        self.assertEqual(self.adapter.placed_rects, [])

    def test_maximized_window_is_restored_to_normal_before_resize_and_maximized_on_restore(self) -> None:
        self.adapter.maximized = True
        self.adapter.show_command = 3

        result = self.manager.apply(self.adapter.hwnd, self.target)

        self.assertTrue(result.ok)
        self.assertFalse(self.adapter.maximized)
        self.assertEqual((self.adapter.client_width, self.adapter.client_height), (1600, 900))

        restored = self.manager.restore()
        self.assertTrue(restored.ok)
        self.assertTrue(self.adapter.maximized)
        self.assertEqual(self.adapter.show_command, 3)

    def test_minimized_window_is_restored_to_minimized_state_after_resize(self) -> None:
        self.adapter.minimized = True
        self.adapter.show_command = 2

        result = self.manager.apply(self.adapter.hwnd, self.target)

        self.assertTrue(result.ok)
        self.assertFalse(self.adapter.minimized)
        restored = self.manager.restore()
        self.assertTrue(restored.ok)
        self.assertTrue(self.adapter.minimized)
        self.assertEqual(self.adapter.show_command, 2)

    def test_failed_resize_rolls_back_window_rect(self) -> None:
        original = self.adapter.outer
        self.adapter.fail_after_mutation = True

        result = self.manager.apply(self.adapter.hwnd, self.target)

        self.assertFalse(result.ok)
        self.assertEqual(self.adapter.outer, original)
        self.assertFalse(self.manager.has_saved_state)

    def test_reapply_preserves_original_snapshot_and_failed_attempt_rolls_back_to_previous_target(self) -> None:
        original = self.adapter.outer
        self.assertTrue(self.manager.apply(self.adapter.hwnd, self.target).ok)
        next_target = ClientSizeChoice("1366x768", "1366 × 768", 1366, 768)
        self.assertTrue(self.manager.apply(self.adapter.hwnd, next_target).ok)
        previous_target_rect = self.adapter.outer
        self.adapter.fail_after_mutation = True

        result = self.manager.apply(
            self.adapter.hwnd,
            ClientSizeChoice("1500x850", "1500 × 850", 1500, 850),
        )

        self.assertFalse(result.ok)
        self.assertEqual(self.adapter.outer, previous_target_rect)
        self.assertTrue(self.manager.restore().ok)
        self.assertEqual(self.adapter.outer, original)


class GameWindowServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        self.root.mkdir(parents=True)
        self.adapter = FakeWindowAdapter()
        self.manager = GameWindowManager(self.adapter)
        self.service = AppService(AppPaths(self.root), window_manager=self.manager)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _device(self) -> DeviceDescriptor:
        return DeviceDescriptor(
            device_id="steam:10:101",
            backend_id="steam_pc",
            display_name="UmamusumePrettyDerby_Jpn",
            kind=DeviceKind.WINDOWS_WINDOW,
            serial_reference="10",
            connected=True,
            details={"hwnd": self.adapter.hwnd, "pid": 10},
        )

    def _backend_with_geometry(self, width: int, height: int) -> SimpleNamespace:
        return SimpleNamespace(get_viewport_geometry=lambda: ViewportGeometry(width, height))

    def test_preference_is_persisted_and_manual_apply_and_restore_use_real_geometry(self) -> None:
        settings = self.service.settings()
        self.assertEqual(settings.target_game_client_size, "keep_current")
        settings.target_game_client_size = "1600x900"
        self.service.save_settings(settings)
        self.assertEqual(self.service.settings().target_game_client_size, "1600x900")

        with patch.object(self.service, "connect_startup_backend", return_value=(object(), self._device())):
            applied = self.service.apply_game_window_size()
        self.assertTrue(applied["ok"])
        self.assertEqual(applied["actual"], "1600x900")
        self.assertTrue(self.service.game_window_status()["can_restore"])

        restored = self.service.restore_game_window_size()
        self.assertTrue(restored["ok"])
        self.assertTrue(restored["restored"])
        self.assertFalse(self.service.game_window_status()["can_restore"])

    def test_save_current_size_adds_custom_option_without_resizing_window(self) -> None:
        backend = self._backend_with_geometry(1440, 810)
        with patch.object(self.service, "connect_startup_backend", return_value=(backend, self._device())):
            saved = self.service.save_current_game_window_size()

        self.assertTrue(saved["ok"])
        self.assertTrue(saved["added"])
        self.assertEqual(saved["size_key"], "1440x810")
        self.assertEqual(self.adapter.placed_rects, [])
        settings = self.service.settings()
        self.assertEqual(settings.target_game_client_size, "1440x810")
        self.assertEqual(settings.saved_game_client_sizes, ["1440x810"])
        choices = {item["key"]: item["label"] for item in self.service.game_window_size_choices()}
        self.assertEqual(choices["1440x810"], "1440 × 810（客户端区）")

        reloaded = AppService(AppPaths(self.root), window_manager=GameWindowManager(FakeWindowAdapter()))
        self.assertEqual(reloaded.settings().saved_game_client_sizes, ["1440x810"])
        self.assertEqual(reloaded.settings().target_game_client_size, "1440x810")

    def test_save_current_size_reuses_builtin_option_without_duplicate(self) -> None:
        backend = self._backend_with_geometry(1600, 900)
        with patch.object(self.service, "connect_startup_backend", return_value=(backend, self._device())):
            saved = self.service.save_current_game_window_size()

        self.assertTrue(saved["ok"])
        self.assertFalse(saved["added"])
        settings = self.service.settings()
        self.assertEqual(settings.target_game_client_size, "1600x900")
        self.assertEqual(settings.saved_game_client_sizes, [])

    def test_resize_is_blocked_while_scan_or_task_control_is_active(self) -> None:
        settings = self.service.settings()
        settings.target_game_client_size = "1600x900"
        self.service.save_settings(settings)
        control = self.service.begin_scan_control("window-resize-test")
        try:
            with self.assertRaisesRegex(RuntimeError, "不能调整游戏窗口"):
                self.service.apply_game_window_size()
        finally:
            self.service._finish_scan_control(control, "stopped")

    def test_invalid_target_size_cannot_be_saved(self) -> None:
        settings = self.service.settings()
        settings.target_game_client_size = "3840x2160"
        with self.assertRaisesRegex(ValueError, "不支持"):
            self.service.save_settings(settings)

    def test_close_restores_any_session_window_adjustment(self) -> None:
        settings = self.service.settings()
        settings.target_game_client_size = "1600x900"
        self.service.save_settings(settings)
        with patch.object(self.service, "connect_startup_backend", return_value=(object(), self._device())):
            self.assertTrue(self.service.apply_game_window_size()["ok"])
        adjusted = self.adapter.outer

        self.service.close()

        self.assertNotEqual(self.adapter.outer, adjusted)
        self.assertFalse(self.service.game_window_status()["can_restore"])


if __name__ == "__main__":
    unittest.main()
