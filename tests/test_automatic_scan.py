from __future__ import annotations

import shutil
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from uma_assistant.recognition.inventory_scanner import InventoryScanResult
from uma_assistant.recognition.profile import ProfileReadResult
from uma_assistant.devices.base import ViewportGeometry
from uma_assistant.runtime.paths import AppPaths
from uma_assistant.service import AppService
from uma_assistant.workflows.game_navigation import ObservedPage


class AutomaticSupportScanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        self.root.mkdir(parents=True)
        self.service = AppService(AppPaths(self.root), bundled_catalog_path=self.root / "missing.json")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_automatic_scan_confirms_profile_account_before_support_list(self) -> None:
        settings = self.service.settings()
        settings.llm_scan_enabled = True
        settings.llm_use_library_scan = True
        settings.llm_base_url = "https://llm.example.invalid/v1"
        settings.llm_model = "vision-test"
        self.service.save_settings(settings)

        backend = SimpleNamespace(
            capabilities=SimpleNamespace(min_action_interval_ms=0),
            get_viewport_geometry=lambda: ViewportGeometry(1881, 1058),
        )
        events: list[str] = []
        scanned: list[str] = []
        self.service.accounts.create(
            "テストトレーナー",
            account_id="trainer_123456789",
            trainer_id="123456789",
            trainer_name="テストトレーナー",
        )

        class FakeNavigator:
            def __init__(self, *args, **kwargs):
                pass

            def goto_profile(self):
                events.append("profile")
                return ObservedPage("profile", "プロフィール 123456789", "profile.png")

            def goto_support_list(self):
                events.append("support_list")
                return ObservedPage("support_card_list", "持数 389/575 絞り込み", "list.png")

        class FakeReader:
            def read(self, image_path):
                return ProfileReadResult(
                    "profile",
                    "123456789",
                    "テスト",
                    0.99,
                    str(image_path),
                    [],
                    source="local_ocr",
                )

        class FakeScanner:
            def __init__(self, *args, **kwargs):
                pass

            def scan(self, scan_type, account_id, backend_arg, screenshots_dir):
                events.append("scan")
                scanned.append(account_id)
                return InventoryScanResult(
                    scan_type=scan_type,
                    account_id=account_id,
                    records=[],
                    screens=0,
                    stopped_reason="completed",
                )

        with (
            patch.object(self.service, "connect_startup_backend", return_value=(backend, SimpleNamespace())),
            patch.object(self.service, "account_profile_reader", return_value=FakeReader()),
            patch.object(self.service, "create_llm_client", return_value=SimpleNamespace()),
            patch.object(
                self.service,
                "active_task",
                side_effect=AssertionError("自动库存扫描不应读取活动任务"),
            ),
            patch.object(
                self.service,
                "identify_and_bind_task",
                side_effect=AssertionError("自动库存扫描不应写回任务账号"),
            ),
            patch("uma_assistant.workflows.game_navigation.GamePageNavigator", FakeNavigator),
            patch("uma_assistant.recognition.inventory_scanner.VisionInventoryScanner", FakeScanner),
        ):
            result = self.service.run_automatic_library_scan(
                "support_cards",
                max_screens=600,
                expected_account_id="trainer_123456789",
            )

        self.assertEqual(events, ["profile", "support_list", "scan"])
        self.assertEqual(scanned, ["trainer_123456789"])
        self.assertEqual(result.account_id, "trainer_123456789")
        self.assertEqual(self.service.current_account()["trainer_id"], "123456789")
        stored = self.service.accounts.find_by_trainer_id("123456789")
        self.assertEqual(stored["trainer_name"], "テストトレーナー")

    def test_automatic_scan_rejects_account_id_mismatch_even_when_nickname_matches(self) -> None:
        settings = self.service.settings()
        settings.llm_scan_enabled = True
        settings.llm_use_library_scan = True
        settings.llm_base_url = "https://llm.example.invalid/v1"
        settings.llm_model = "vision-test"
        self.service.save_settings(settings)
        expected_id = self.service.accounts.create(
            "预期账号",
            account_id="trainer_111111111",
            trainer_id="111111111",
            trainer_name="共享昵称",
        )
        self.service.accounts.create(
            "资料页账号",
            account_id="trainer_123456789",
            trainer_id="123456789",
            trainer_name="共享昵称",
        )

        backend = SimpleNamespace(
            capabilities=SimpleNamespace(min_action_interval_ms=0),
            get_viewport_geometry=lambda: ViewportGeometry(1881, 1058),
        )

        class FakeNavigator:
            def __init__(self, *args, **kwargs):
                pass

            def goto_profile(self):
                return ObservedPage("profile", "プロフィール 123456789", "profile.png")

            def goto_support_list(self):
                raise AssertionError("账号 ID 不一致时不应进入支援卡列表")

        class FakeReader:
            def read(self, image_path):
                return ProfileReadResult(
                    "profile",
                    "123456789",
                    "共享昵称",
                    0.99,
                    str(image_path),
                    [],
                    source="local_ocr",
                )

        with (
            patch.object(self.service, "connect_startup_backend", return_value=(backend, SimpleNamespace())),
            patch.object(self.service, "account_profile_reader", return_value=FakeReader()),
            patch.object(self.service, "create_llm_client", return_value=SimpleNamespace()),
            patch("uma_assistant.workflows.game_navigation.GamePageNavigator", FakeNavigator),
        ):
            with self.assertRaisesRegex(RuntimeError, "账号不一致"):
                self.service.run_automatic_library_scan(
                    "support_cards",
                    max_screens=600,
                    expected_account_id=expected_id,
                )

    def _profile_reader(self):
        class FakeReader:
            def read(self, image_path):
                return ProfileReadResult(
                    "profile",
                    "123456789",
                    "测试训练员",
                    0.99,
                    str(image_path),
                    [],
                    source="local_ocr",
                )

        return FakeReader()

    def test_automatic_character_scan_confirms_account_and_skips_llm(self) -> None:
        backend = SimpleNamespace(
            capabilities=SimpleNamespace(min_action_interval_ms=0),
            get_viewport_geometry=lambda: ViewportGeometry(1883, 1090),
        )
        events: list[str] = []
        scanner_clients: list[object] = []
        scanner_matchers: list[object] = []
        synthetic_matcher = SimpleNamespace(available_count=278)

        class FakeNavigator:
            def __init__(self, *args, **kwargs):
                pass

            def goto_profile(self):
                events.append("profile")
                return ObservedPage("profile", "プロフィール 123456789", "profile.png")

            def goto_character_list(self):
                events.append("character_list")
                return ObservedPage("character_list", "育成ウマ娘一覧 絞り込み", "characters.png")

        class FakeScanner:
            def __init__(self, client, **kwargs):
                scanner_clients.append(client)
                scanner_matchers.append(kwargs.get("character_avatar_matcher"))

            def scan(self, scan_type, account_id, backend_arg, screenshots_dir):
                events.append(f"scan:{scan_type}")
                return InventoryScanResult(scan_type, account_id, [], 1, "no_new_avatars")

        with (
            patch.object(self.service, "connect_startup_backend", return_value=(backend, SimpleNamespace())),
            patch.object(self.service, "account_profile_reader", return_value=self._profile_reader()),
            patch.object(self.service, "character_avatar_matcher", return_value=synthetic_matcher),
            patch.object(self.service, "create_llm_client", side_effect=AssertionError("马娘头像扫描不应调用 LLM")),
            patch("uma_assistant.workflows.game_navigation.GamePageNavigator", FakeNavigator),
            patch("uma_assistant.recognition.inventory_scanner.VisionInventoryScanner", FakeScanner),
        ):
            result = self.service.run_automatic_library_scan("characters", max_screens=600)

        self.assertEqual(events, ["profile", "character_list", "scan:characters"])
        self.assertIsNone(scanner_clients[0])
        self.assertIs(scanner_matchers[0], synthetic_matcher)
        self.assertEqual(result.scan_type, "characters")

    def test_non_task_scan_entry_points_do_not_read_active_task(self) -> None:
        settings = self.service.settings()
        settings.llm_scan_enabled = True
        settings.llm_use_library_scan = True
        settings.llm_base_url = "https://llm.example.invalid/v1"
        settings.llm_model = "vision-test"
        self.service.save_settings(settings)
        account_id = self.service.accounts.create(
            "边界测试账号",
            account_id="trainer_123456789",
            trainer_id="123456789",
            trainer_name="边界测试训练员",
        )
        backend = SimpleNamespace(
            capabilities=SimpleNamespace(min_action_interval_ms=0),
            get_viewport_geometry=lambda: ViewportGeometry(1881, 1058),
        )
        executor_task_ids: list[str] = []

        class FakeScanner:
            def __init__(self, client, **kwargs):
                executor_task_ids.append(kwargs["click_executor"].task_id)

            def scan(self, scan_type, account_id, backend_arg, screenshots_dir):
                return InventoryScanResult(scan_type, account_id, [], 0, "completed")

            def scan_completed_training_horse(self, account_id, backend_arg, screenshots_dir):
                return InventoryScanResult("hall_of_fame", account_id, [], 1, "completed")

        class FakeIdentificationWorkflow:
            def __init__(self, *args, **kwargs):
                self.kwargs = kwargs

            def read_current_or_open_profile(self, backend_arg, screenshots_dir):
                executor_task_ids.append(self.kwargs["click_executor"].task_id)
                return object()

        with (
            patch.object(self.service, "connect_startup_backend", return_value=(backend, SimpleNamespace())),
            patch.object(self.service, "create_llm_client", return_value=SimpleNamespace()),
            patch.object(
                self.service,
                "active_task",
                side_effect=AssertionError("通用扫描不应读取活动任务"),
            ),
            patch.object(
                self.service,
                "identify_and_bind_task",
                side_effect=AssertionError("通用扫描不应写回任务账号"),
            ),
            patch("uma_assistant.recognition.inventory_scanner.VisionInventoryScanner", FakeScanner),
            patch(
                "uma_assistant.workflows.account_identification.AccountIdentificationWorkflow",
                FakeIdentificationWorkflow,
            ),
        ):
            self.service.run_inventory_scan("support_cards", account_id, max_screens=1)
            self.service.run_completed_training_hall_scan(account_id)
            self.service.open_profile_and_read()

        self.assertEqual(executor_task_ids, ["", "", ""])

    def test_existing_hall_library_auto_scan_is_disabled(self) -> None:
        with self.assertRaisesRegex(ValueError, "不支持的自动库存扫描类型：hall_of_fame"):
            self.service.run_automatic_library_scan("hall_of_fame", max_screens=600)


if __name__ == "__main__":
    unittest.main()
