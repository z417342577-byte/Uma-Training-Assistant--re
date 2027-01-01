from __future__ import annotations

import os
import shutil
import threading
import time
import unittest
import uuid
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

from uma_assistant.assets.ui_pack import UiPack
from uma_assistant.devices.base import ViewportGeometry
from uma_assistant.domain.enums import TaskEntryMode, TaskSessionStatus
from uma_assistant.domain.models import AssistantSettings, ExecutionTarget, MultiRoundTask
from uma_assistant.runtime.paths import AppPaths
from uma_assistant.runtime.single_instance import SingleInstanceLock
from uma_assistant.service import AppService, PreflightResult
from uma_assistant.workflows.rounds import RoundOutcome
from uma_assistant.workflows.task_module import TaskModuleResult
from uma_assistant.workflows.task_startup import TaskStartupResult
from uma_assistant.workflows.task_startup import TaskAttachContextStartup


class FakeBackend:
    def connect(self, device_id: str):
        return type("Device", (), {"device_id": device_id, "display_name": "Steam 窗口"})()

    def get_viewport_geometry(self):
        return ViewportGeometry(1890, 1062)


@dataclass
class FakeRuntime:
    task: MultiRoundTask
    backend: object
    ui_pack: object
    click_executor: object
    ocr_engine: object
    page_source: object
    startup: object
    handlers: object


class FakeExecutor:
    def __init__(self):
        self.restored = 0

    def restore_window_position(self):
        self.restored += 1
        return True


class FakeStartup:
    def run(self):
        return TaskStartupResult(
            "completed",
            "account_confirmed_and_returned_home",
            account_id="trainer_runtime",
            trainer_id="123456789",
            trainer_name="运行训练员",
            display_name="运行训练员",
            steps=["return_home"],
        )


class TaskRuntimeServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        self.root.mkdir(parents=True)
        self.service = AppService(AppPaths(self.root), bundled_catalog_path=self.root / "missing.json")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_settings_normalize_and_validate_skill_ocr_mode(self) -> None:
        settings = AssistantSettings(skill_ocr_refinement_mode=" ENABLED ")
        self.service.save_settings(settings)
        self.assertEqual(self.service.settings().skill_ocr_refinement_mode, "enabled")
        settings.skill_ocr_refinement_mode = "unsafe"
        with self.assertRaises(ValueError):
            self.service.save_settings(settings)

    def test_single_instance_lock_allows_only_one_owner_for_data_directory(self) -> None:
        first = SingleInstanceLock(self.service.paths.database_file)
        second = SingleInstanceLock(self.service.paths.database_file)
        self.assertTrue(first.acquire())
        try:
            self.assertFalse(second.acquire())
        finally:
            first.release()
        self.assertTrue(second.acquire())
        second.release()

    def test_dashboard_counts_only_pending_runs_owned_by_paused_sessions(self) -> None:
        task = self.service.create_task("恢复统计任务")
        account_id = self.service.accounts.create("恢复统计账号")
        run_id = self.service.runs.create_pending(
            task,
            1,
            {},
            account_id=account_id,
        )
        session_id = self.service.task_sessions.create(
            task.task_id,
            account_id=account_id,
            status=TaskSessionStatus.RUNNING,
            phase="training_active",
            round_number=1,
            run_id=run_id,
        )

        self.assertEqual(self.service.dashboard()["pending_runs"], 0)
        self.service.task_sessions.save(session_id, status=TaskSessionStatus.PAUSED)
        self.assertEqual(self.service.dashboard()["pending_runs"], 1)
        self.service.task_sessions.save(session_id, status=TaskSessionStatus.RUNNING)
        self.assertEqual(self.service.dashboard()["pending_runs"], 0)

    def test_runtime_reconciliation_stops_open_sessions_and_aborts_pending_runs(self) -> None:
        task = self.service.create_task("重启对账任务")
        account_id = self.service.accounts.create("重启对账账号")
        cases = [
            (TaskSessionStatus.RUNNING, "run_running"),
            (TaskSessionStatus.PAUSED, "run_paused"),
        ]
        run_ids: list[str] = []
        session_ids: list[str] = []
        for status, run_id in cases:
            self.service.runs.create_pending(
                task,
                1,
                {},
                run_id=run_id,
                account_id=account_id,
            )
            run_ids.append(run_id)
            session_ids.append(
                self.service.task_sessions.create(
                    task.task_id,
                    account_id=account_id,
                    status=status,
                    phase="training_active",
                    round_number=1,
                    run_id=run_id,
                )
            )
        orphan_run_id = self.service.runs.create_pending(
            task,
            1,
            {},
            run_id="run_orphan",
            account_id=account_id,
        )
        run_ids.append(orphan_run_id)

        result = self.service.reconcile_orphaned_task_runtime(reason="application_started")

        self.assertEqual(set(result["runs_aborted"]), set(run_ids))
        self.assertEqual(set(result["sessions_stopped"]), set(session_ids))
        for run_id in run_ids:
            run = self.service.runs.get(run_id)
            assert run is not None
            self.assertEqual(run["status"], "aborted")
            self.assertEqual(run["result_payload"]["reason"], "runtime_reconciled:application_started")
        for session_id in session_ids:
            session = self.service.task_sessions.get(session_id)
            assert session is not None
            self.assertEqual(session["status"], "stopped")
            self.assertEqual(session["payload"]["runtime_reconciliation_reason"], "application_started")
        self.assertEqual(self.service.dashboard()["pending_runs"], 0)

    def test_stop_task_control_aborts_pending_run_and_closes_open_session(self) -> None:
        task = self.service.create_task("停止收尾任务")
        account_id = self.service.accounts.create("停止收尾账号")
        with patch.object(self.service, "preflight", return_value=PreflightResult(True)):
            self.assertTrue(self.service.start_task(task.task_id).ok)
        run_id = self.service.runs.create_pending(task, 1, {}, account_id=account_id)
        session_id = self.service.task_sessions.create(
            task.task_id,
            account_id=account_id,
            status=TaskSessionStatus.RUNNING,
            phase="training_active",
            round_number=1,
            run_id=run_id,
        )

        self.service.stop_task_control()

        run = self.service.runs.get(run_id)
        session = self.service.task_sessions.get(session_id)
        assert run is not None
        assert session is not None
        self.assertEqual(run["status"], "aborted")
        self.assertEqual(session["status"], "stopped")
        self.assertEqual(self.service.dashboard()["pending_runs"], 0)
        self.service.task_sessions.save(session_id, status=TaskSessionStatus.PAUSED)
        terminal = self.service.task_sessions.get(session_id)
        assert terminal is not None
        self.assertEqual(terminal["status"], "stopped")

    def test_close_aborts_pending_runs_left_by_an_interrupted_worker(self) -> None:
        task = self.service.create_task("关闭收尾任务")
        account_id = self.service.accounts.create("关闭收尾账号")
        run_id = self.service.runs.create_pending(task, 1, {}, account_id=account_id)
        session_id = self.service.task_sessions.create(
            task.task_id,
            account_id=account_id,
            status=TaskSessionStatus.RUNNING,
            phase="training_active",
            round_number=1,
            run_id=run_id,
        )

        self.service.close()

        run = self.service.runs.get(run_id)
        session = self.service.task_sessions.get(session_id)
        assert run is not None
        assert session is not None
        self.assertEqual(run["status"], "aborted")
        self.assertEqual(session["status"], "stopped")
        self.assertEqual(self.service.dashboard()["pending_runs"], 0)

    def test_build_task_runtime_assembles_pack_source_handlers_and_startup(self) -> None:
        task = self.service.create_task("运行组装任务")
        target = ExecutionTarget(backend_id="steam_pc", device_id="window", display_mode="landscape")
        pack = UiPack(root=self.root, manifest={"display_mode": "landscape"})
        source_args: dict[str, object] = {}
        navigator_args: dict[str, object] = {}

        class FakeSource:
            def __init__(self, backend, ui_pack, executor, **kwargs):
                source_args.update({"backend": backend, "ui_pack": ui_pack, "executor": executor, **kwargs})

        class FakeNavigator:
            def __init__(self, backend, executor, ocr, screenshots_dir, **kwargs):
                navigator_args.update({"backend": backend, "executor": executor, "ocr": ocr, **kwargs})

        class FakeStartupWorkflow:
            def __init__(self, navigator, reader, register, **kwargs):
                self.navigator = navigator
                self.reader = reader
                self.register = register
                self.kwargs = kwargs

        backend = FakeBackend()
        with (
            patch.object(self.service, "resolve_target", return_value=(target, [])),
            patch.object(self.service.registry, "get", return_value=backend),
            patch.object(self.service, "_sync_connected_device"),
            patch.object(self.service, "require_calibrated_task_ui_pack", return_value=pack),
            patch.object(self.service, "ui_pack", return_value=None),
            patch.object(self.service, "account_profile_reader", return_value=object()),
            patch("uma_assistant.recognition.windows_ocr.WindowsOcrEngine", return_value=object()),
            patch("uma_assistant.service.app_service.GameClickExecutor", return_value=FakeExecutor()),
            patch("uma_assistant.workflows.task_page_source.ObservedTaskPageSource", FakeSource),
            patch("uma_assistant.workflows.game_navigation.GamePageNavigator", FakeNavigator),
            patch("uma_assistant.workflows.task_startup.TaskStartupWorkflow", FakeStartupWorkflow),
        ):
            runtime = self.service.build_task_runtime(task)
            self.addCleanup(runtime.close)

        self.assertIs(runtime.ui_pack, pack)
        self.assertIsInstance(runtime.handlers, object)
        self.assertIn("skill_ids_by_name", source_args)
        self.assertIn("factor_ids_by_name", source_args)
        self.assertIs(source_args["ui_pack"], pack)
        self.assertEqual(navigator_args["display_mode"], "landscape")
        self.assertIsInstance(runtime.handlers.alarm_retry_factory(0).alarms_used, int)
        self.assertIsNotNone(runtime.handlers.hot_spring_event)
        self.assertTrue(runtime.handlers.training_preparation.trainer_ability_enabled)

    def test_build_task_runtime_injects_enabled_refiner_and_learning_collector(self) -> None:
        task = self.service.create_task("运行 OCR 细化任务")
        target = ExecutionTarget(
            backend_id="steam_pc",
            device_id="window",
            display_mode="landscape",
        )
        pack = UiPack(root=self.root, manifest={"display_mode": "landscape"})
        source_args: dict[str, object] = {}

        class FakeSource:
            def __init__(self, backend, ui_pack, executor, **kwargs):
                source_args.update(kwargs)

        class FakeRefiner:
            def __init__(self) -> None:
                self.closed = False

            def close(self) -> None:
                self.closed = True

        class FakeCollector:
            def __init__(self, path) -> None:
                self.path = path
                self.closed = False

            def close(self) -> None:
                self.closed = True

        refiner = FakeRefiner()
        collector = FakeCollector(self.root)
        with (
            patch.dict(os.environ, {"UMA_SKILL_OCR_MODE": "enabled"}),
            patch.object(self.service, "resolve_target", return_value=(target, [])),
            patch.object(self.service.registry, "get", return_value=FakeBackend()),
            patch.object(self.service, "_sync_connected_device"),
            patch.object(self.service, "require_calibrated_task_ui_pack", return_value=pack),
            patch.object(self.service, "ui_pack", return_value=None),
            patch.object(self.service, "account_profile_reader", return_value=object()),
            patch("uma_assistant.recognition.windows_ocr.WindowsOcrEngine", return_value=object()),
            patch("uma_assistant.service.app_service.GameClickExecutor", return_value=FakeExecutor()),
            patch("uma_assistant.workflows.task_page_source.ObservedTaskPageSource", FakeSource),
            patch(
                "uma_assistant.recognition.skill_refiner_client.create_skill_name_refiner",
                return_value=refiner,
            ),
            patch(
                "uma_assistant.recognition.skill_learning.LearningCollector",
                return_value=collector,
            ),
        ):
            runtime = self.service.build_task_runtime(task)

        self.assertIs(source_args["name_refiner"], refiner)
        self.assertFalse(source_args["name_refiner_shadow"])
        self.assertIs(source_args["learning_collector"], collector)
        self.assertIs(runtime.skill_refiner, refiner)
        self.assertIs(runtime.skill_learning_collector, collector)
        runtime.close()
        self.assertTrue(refiner.closed)
        self.assertTrue(collector.closed)

    def test_attach_runtime_reuses_account_without_navigating_home(self) -> None:
        task = self.service.create_task(
            "接续育成任务",
            entry_mode=TaskEntryMode.ATTACH_ONGOING_TRAINING.value,
        )
        account_id = self.service.accounts.create("接续账号")
        self.service.set_current_account(account_id)
        target = ExecutionTarget(backend_id="steam_pc", device_id="window", display_mode="landscape")
        pack = UiPack(root=self.root, manifest={"display_mode": "landscape"})

        class FakeSource:
            def __init__(self, *args, **kwargs):
                self.args = args
                self.kwargs = kwargs

        with (
            patch.object(self.service, "resolve_target", return_value=(target, [])),
            patch.object(self.service.registry, "get", return_value=FakeBackend()),
            patch.object(self.service, "_sync_connected_device"),
            patch.object(self.service, "require_calibrated_task_ui_pack", return_value=pack),
            patch.object(self.service, "ui_pack", return_value=None),
            patch("uma_assistant.service.app_service.GameClickExecutor", return_value=FakeExecutor()),
            patch("uma_assistant.recognition.windows_ocr.WindowsOcrEngine", return_value=object()),
            patch("uma_assistant.workflows.task_page_source.ObservedTaskPageSource", FakeSource),
        ):
            runtime = self.service.build_task_runtime(task)
            self.addCleanup(runtime.close)

        self.assertIsInstance(runtime.startup, TaskAttachContextStartup)
        result = runtime.startup.run()
        self.assertTrue(result.completed)
        self.assertEqual(result.steps, ["reuse_current_account_context"])
        self.assertEqual(result.account_id, account_id)

    def test_attach_single_round_preflight_does_not_require_new_training_config(self) -> None:
        account_id = self.service.accounts.create("接续账号")
        self.service.set_current_account(account_id)
        task = self.service.create_task(
            "无新开局配置接续",
            entry_mode=TaskEntryMode.ATTACH_ONGOING_TRAINING.value,
            max_rounds=1,
        )
        target = ExecutionTarget(backend_id="steam_pc", device_id="window", display_mode="landscape")
        with (
            patch.object(self.service, "resolve_target", return_value=(target, [])),
            patch.object(self.service.registry, "get", return_value=FakeBackend()),
            patch.object(self.service, "_sync_connected_device"),
        ):
            result = self.service.preflight(task)

        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.details["entry_mode"], TaskEntryMode.ATTACH_ONGOING_TRAINING.value)

    def test_launch_task_run_starts_single_background_orchestrator_and_finalizes(self) -> None:
        task = self.service.create_task("后台总控任务")
        with patch.object(self.service, "preflight", return_value=PreflightResult(True)):
            self.assertTrue(self.service.start_task(task.task_id).ok)
        runtime = FakeRuntime(
            task=task,
            backend=object(),
            ui_pack=object(),
            click_executor=FakeExecutor(),
            ocr_engine=object(),
            page_source=object(),
            startup=FakeStartup(),
            handlers=object(),
        )
        captured: dict[str, object] = {}
        finished = threading.Event()

        class FakeOrchestrator:
            def __init__(self, task, page_source, startup, **kwargs):
                captured.update({"task": task, "source": page_source, "startup": startup, **kwargs})
                self.startup = startup

            def run(self):
                startup_result = self.startup()
                captured["startup_result"] = startup_result
                outcome = RoundOutcome(
                    round_number=1,
                    factor_meets_target=True,
                    saved_safely=True,
                    status="completed",
                )
                captured["finalization"] = captured["finalize_round"]("run_1", outcome)
                finished.set()
                return TaskModuleResult(
                    "completed",
                    "background_completed",
                    details={"session_id": "session_1", "phase": "completed"},
                )

        with (
            patch.object(self.service, "build_task_runtime", return_value=runtime),
            patch.object(self.service, "finalize_training_round", return_value={"action": "stop_success"}) as finalize,
            patch("uma_assistant.workflows.task_orchestrator.MultiRoundTaskOrchestrator", FakeOrchestrator),
        ):
            self.assertTrue(self.service.launch_task_run(task.task_id))
            self.assertTrue(
                finished.wait(timeout=2),
                msg=f"background worker state: {self.service.task_startup_snapshot()}",
            )
            deadline = time.time() + 2
            while time.time() < deadline:
                if self.service.task_startup_snapshot().get("status") == "completed":
                    break
                time.sleep(0.01)

        finalize.assert_called_once()
        self.assertEqual(finalize.call_args.args[0], task.task_id)
        self.assertIs(captured["source"], runtime.page_source)
        self.assertEqual(captured["startup_result"].account_id, "trainer_runtime")
        self.assertEqual(runtime.click_executor.restored, 1)
        state = self.service.task_startup_snapshot()
        self.assertEqual(state["status"], "completed")
        self.assertEqual(state["session_id"], "session_1")
        self.assertIsNone(self.service.active_task())

    def test_resume_task_control_reuses_orchestrator_session_only_after_startup(self) -> None:
        task = self.service.create_task("暂停恢复任务")
        with patch.object(self.service, "preflight", return_value=PreflightResult(True)):
            self.assertTrue(self.service.start_task(task.task_id).ok)
        with self.service._task_control_lock:
            control = self.service._task_control
        assert control is not None
        control.request_pause("等待恢复")
        with self.service._task_startup_lock:
            self.service._task_startup_state = {
                "task_id": task.task_id,
                "mode": "orchestrator",
                "status": "paused",
                "phase": "training_active",
                "session_id": "session_resume",
            }

        with patch.object(self.service, "launch_task_run", return_value=True) as launch:
            snapshot = self.service.resume_task_control()

        launch.assert_called_once_with(task.task_id, resume_session_id="session_resume")
        self.assertEqual(snapshot["state"], "running")
        self.service.stop_task_control()

    def test_resume_task_control_restarts_full_run_when_startup_was_paused(self) -> None:
        task = self.service.create_task("启动阶段恢复任务")
        with patch.object(self.service, "preflight", return_value=PreflightResult(True)):
            self.assertTrue(self.service.start_task(task.task_id).ok)
        with self.service._task_control_lock:
            control = self.service._task_control
        assert control is not None
        control.request_pause("账号确认暂停")
        with self.service._task_startup_lock:
            self.service._task_startup_state = {
                "task_id": task.task_id,
                "mode": "orchestrator",
                "status": "paused",
                "phase": "startup",
                "session_id": "session_startup",
            }

        with patch.object(self.service, "launch_task_run", return_value=True) as launch:
            self.service.resume_task_control()

        launch.assert_called_once_with(task.task_id)
        self.service.stop_task_control()

    def test_background_exception_marks_control_session_and_run_failed(self) -> None:
        task = self.service.create_task("后台失败任务")
        account_id = self.service.accounts.create("失败账号")
        self.service.set_current_account(account_id)
        with patch.object(self.service, "preflight", return_value=PreflightResult(True)):
            self.assertTrue(self.service.start_task(task.task_id).ok)
        run_id = self.service.runs.create_pending(task, 1, {}, account_id=account_id)
        session_id = self.service.task_sessions.create(
            task.task_id,
            account_id=account_id,
            status=TaskSessionStatus.RUNNING,
            phase="training_active",
            round_number=1,
            run_id=run_id,
        )
        runtime = FakeRuntime(
            task=task,
            backend=object(),
            ui_pack=object(),
            click_executor=FakeExecutor(),
            ocr_engine=object(),
            page_source=object(),
            startup=FakeStartup(),
            handlers=object(),
        )

        class FailingOrchestrator:
            def __init__(self, *args, **kwargs):
                self.control = kwargs.get("control")

            def run(self):
                if self.control is not None:
                    self.control.checkpoint("task_orchestrator:loop")
                raise AttributeError(
                    "'TrainingMainPageAdapter' object has no attribute 'rematch'"
                )

        with (
            patch.object(self.service, "build_task_runtime", return_value=runtime),
            patch(
                "uma_assistant.workflows.task_orchestrator.MultiRoundTaskOrchestrator",
                FailingOrchestrator,
            ),
        ):
            self.assertTrue(self.service.launch_task_run(task.task_id))
            deadline = time.time() + 2
            while time.time() < deadline:
                if self.service.task_startup_snapshot().get("status") == "failed":
                    break
                time.sleep(0.01)

        state = self.service.task_startup_snapshot()
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["phase"], "runtime_error")
        self.assertIn("has no attribute 'rematch'", state["reason"])
        operation = self.service.current_operation_snapshot()
        self.assertIsNotNone(operation)
        assert operation is not None
        self.assertEqual(operation["state"], "failed")
        self.assertIn("has no attribute 'rematch'", operation["reason"])
        session = self.service.task_sessions.get(session_id)
        self.assertIsNotNone(session)
        assert session is not None
        self.assertEqual(session["status"], "failed")
        self.assertEqual(session["payload"]["failure_type"], "AttributeError")
        self.assertEqual(session["payload"]["failure_checkpoint"], "task_orchestrator:loop")
        run = self.service.runs.get(run_id)
        self.assertIsNotNone(run)
        assert run is not None
        self.assertEqual(run["status"], "aborted")
        self.assertIn("has no attribute 'rematch'", run["result_payload"]["reason"])


if __name__ == "__main__":
    unittest.main()
