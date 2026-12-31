from __future__ import annotations

import shutil
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from uma_assistant.recognition.profile import ProfileReadResult
from uma_assistant.runtime.control import ExecutionControl
from uma_assistant.runtime.paths import AppPaths
from uma_assistant.service import AppService, PreflightResult
from uma_assistant.workflows.game_navigation import ObservedPage
from uma_assistant.workflows.task_startup import TaskAttachContextStartup, TaskStartupResult


class FakeNavigator:
    def __init__(self) -> None:
        self.events: list[str] = []

    def goto_home(self) -> ObservedPage:
        self.events.append("home")
        return ObservedPage("home", "ホーム", "home.png")

    def goto_profile(self) -> ObservedPage:
        self.events.append("profile")
        return ObservedPage("profile", "プロフィール", "profile.png")


class FakeProfileReader:
    def __init__(self, result: ProfileReadResult) -> None:
        self.result = result
        self.calls = 0

    def read(self, _image_path: str | Path) -> ProfileReadResult:
        self.calls += 1
        return self.result


class TaskStartupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        self.root.mkdir(parents=True)
        self.service = AppService(AppPaths(self.root))
        self.task = self.service.create_task("账号启动任务")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_startup_confirms_current_account_and_returns_home_without_binding_task(self) -> None:
        navigator = FakeNavigator()
        reader = FakeProfileReader(
            ProfileReadResult(
                "profile",
                trainer_id="123456789",
                trainer_name="启动训练员",
                confidence=0.99,
                image_path="profile.png",
            )
        )
        result = self.service.run_task_startup(
            self.task.task_id,
            control=ExecutionControl(f"task:{self.task.task_id}"),
            navigator=navigator,
            profile_reader=reader,
        )
        self.assertTrue(result.completed)
        self.assertEqual(
            result.steps,
            [
                "return_home",
                "open_profile",
                "read_profile",
                "confirm_account",
                "return_home_after_confirm",
            ],
        )
        self.assertEqual(navigator.events, ["home", "profile", "home"])
        current = self.service.current_account()
        self.assertIsNotNone(current)
        assert current is not None
        self.assertEqual(current["trainer_id"], "123456789")
        loaded = self.service.tasks.get(self.task.task_id)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertIsNone(loaded.account_id)

    def test_startup_confirms_account_when_profile_nickname_is_empty(self) -> None:
        navigator = FakeNavigator()
        reader = FakeProfileReader(
            ProfileReadResult(
                "profile",
                trainer_id="123456789",
                trainer_name="",
                image_path="profile.png",
            )
        )
        result = self.service.run_task_startup(
            self.task.task_id,
            control=ExecutionControl(f"task:{self.task.task_id}"),
            navigator=navigator,
            profile_reader=reader,
        )
        self.assertTrue(result.completed)
        self.assertEqual(reader.calls, 1)
        self.assertEqual(navigator.events, ["home", "profile", "home"])
        current = self.service.current_account()
        self.assertIsNotNone(current)
        assert current is not None
        self.assertEqual(current["trainer_id"], "123456789")
        self.assertEqual(current["display_name"], "训练员 6789")

    def test_startup_pauses_and_retries_when_trainer_id_is_invalid(self) -> None:
        navigator = FakeNavigator()
        reader = FakeProfileReader(
            ProfileReadResult(
                "profile",
                trainer_id="12345",
                trainer_name="",
                image_path="profile.png",
            )
        )
        result = self.service.run_task_startup(
            self.task.task_id,
            control=ExecutionControl(f"task:{self.task.task_id}"),
            navigator=navigator,
            profile_reader=reader,
        )

        self.assertEqual(result.status, "paused")
        self.assertIn("训练员 ID", result.reason)
        self.assertEqual(reader.calls, 2)
        self.assertEqual(navigator.events, ["home", "profile", "profile"])
        self.assertIsNone(self.service.current_account())

    def test_background_startup_keeps_task_running_ready_at_home(self) -> None:
        task = self.service.create_task("后台启动任务")
        with patch.object(self.service, "preflight", return_value=PreflightResult(True)):
            self.assertTrue(self.service.start_task(task.task_id).ok)
        startup_result = TaskStartupResult(
            "completed",
            "account_confirmed_and_returned_home",
            account_id="trainer_123456789",
            trainer_id="123456789",
            trainer_name="启动训练员",
            display_name="启动训练员",
            steps=["return_home", "open_profile", "return_home_after_confirm"],
        )
        with patch.object(self.service, "run_task_startup", return_value=startup_result):
            self.assertTrue(self.service.launch_task_startup(task.task_id))
            deadline = time.time() + 2
            while time.time() < deadline:
                state = self.service.task_startup_snapshot()
                if state.get("status") == "ready":
                    break
                time.sleep(0.01)
        state = self.service.task_startup_snapshot()
        self.assertEqual(state["status"], "ready")
        self.assertEqual(state["phase"], "account_confirmed_home")
        self.assertEqual(state["account_id"], "trainer_123456789")
        self.assertEqual(self.service.current_operation_snapshot()["state"], "running")
        self.assertEqual(self.service.active_task().task_id, task.task_id)
        loaded = self.service.tasks.get(task.task_id)
        self.assertIsNone(loaded.account_id)
        self.service.stop_task_control()

    def test_startup_uses_unique_trainer_id_when_profile_nickname_is_truncated(self) -> None:
        created = self.service.accounts.create(
            "テストトレーナー",
            account_id="trainer_456730148",
            trainer_id="456730148",
            trainer_name="テストトレーナー",
        )
        navigator = FakeNavigator()
        reader = FakeProfileReader(
            ProfileReadResult(
                "profile",
                trainer_id="456730148",
                trainer_name="テスト",
                confidence=0.99,
                image_path="profile.png",
            )
        )

        result = self.service.run_task_startup(
            self.task.task_id,
            control=ExecutionControl(f"task:{self.task.task_id}"),
            navigator=navigator,
            profile_reader=reader,
        )

        self.assertTrue(result.completed)
        self.assertEqual(result.account_id, created)
        stored = self.service.accounts.find_by_trainer_id("456730148")
        self.assertEqual(stored["trainer_name"], "テストトレーナー")

    def test_background_startup_exception_becomes_terminal_failure(self) -> None:
        task = self.service.create_task("后台启动异常任务")
        with patch.object(self.service, "preflight", return_value=PreflightResult(True)):
            self.assertTrue(self.service.start_task(task.task_id).ok)
        with patch.object(
            self.service,
            "run_task_startup",
            side_effect=RuntimeError("账号资料页解析器异常"),
        ):
            self.assertTrue(self.service.launch_task_startup(task.task_id))
            deadline = time.time() + 2
            while time.time() < deadline:
                if self.service.task_startup_snapshot().get("status") == "failed":
                    break
                time.sleep(0.01)

        state = self.service.task_startup_snapshot()
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["phase"], "runtime_error")
        self.assertIn("账号资料页解析器异常", state["reason"])
        operation = self.service.current_operation_snapshot()
        self.assertIsNotNone(operation)
        assert operation is not None
        self.assertEqual(operation["state"], "failed")

    def test_attach_context_reuses_registered_account_without_navigation(self) -> None:
        account_id = self.service.accounts.create("接续运行账号")
        account = next(
            item for item in self.service.accounts.list() if item["account_id"] == account_id
        )
        result = TaskAttachContextStartup(lambda: account).run()

        self.assertTrue(result.completed)
        self.assertEqual(result.account_id, account_id)
        self.assertEqual(result.steps, ["reuse_current_account_context"])

    def test_attach_context_pauses_when_no_registered_account_exists(self) -> None:
        result = TaskAttachContextStartup(lambda: None).run()

        self.assertEqual(result.status, "paused")
        self.assertIn("当前运行账号", result.reason)


if __name__ == "__main__":
    unittest.main()
