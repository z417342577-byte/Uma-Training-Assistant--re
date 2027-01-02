from __future__ import annotations

import copy
import sqlite3
import shutil
import unittest
import uuid
from pathlib import Path

from uma_assistant.data.database import Database
from uma_assistant.data.repositories import (
    AccountRepository,
    RunRepository,
    TaskRepository,
    TaskSessionRepository,
)
from uma_assistant.domain.enums import TaskEntryMode, TaskSessionStatus
from uma_assistant.domain.models import MultiRoundTask
from uma_assistant.workflows.page_contracts import (
    CompletionActions,
    PageKind,
)
from uma_assistant.workflows.task_module import TaskModuleResult
from uma_assistant.workflows.task_orchestrator import (
    MultiRoundTaskOrchestrator,
    TaskDispatcherHandlers,
)
from uma_assistant.workflows.task_startup import TaskStartupResult
from uma_assistant.workflows.task_viewport import (
    ViewportCheck,
    ViewportGuardError,
    ViewportProfile,
)


class InMemorySessionStore:
    def __init__(self) -> None:
        self.sessions: dict[str, dict] = {}
        self._counter = 0

    @staticmethod
    def _value(value):
        return value.value if hasattr(value, "value") else value

    def create(self, task_id: str, **values) -> str:
        self._counter += 1
        session_id = str(values.get("session_id") or f"session_{self._counter}")
        session = {
            "session_id": session_id,
            "task_id": task_id,
            "account_id": values.get("account_id"),
            "status": self._value(values.get("status", TaskSessionStatus.RUNNING)),
            "phase": values.get("phase", "startup"),
            "round_number": int(values.get("round_number", 0)),
            "run_id": values.get("run_id"),
            "payload": copy.deepcopy(values.get("payload") or {}),
        }
        self.sessions[session_id] = session
        return session_id

    def save(self, session_id: str, **values) -> None:
        session = self.sessions[session_id]
        for key, value in values.items():
            session[key] = copy.deepcopy(self._value(value))

    def get(self, session_id: str):
        session = self.sessions.get(session_id)
        return copy.deepcopy(session) if session is not None else None


class InMemoryRunStore:
    def __init__(self) -> None:
        self.runs: dict[str, dict] = {}
        self._counter = 0

    def create_pending(
        self,
        task,
        round_number: int,
        payload: dict,
        run_id: str | None = None,
        *,
        account_id: str | None = None,
    ) -> str:
        if not account_id:
            raise ValueError("missing runtime account")
        self._counter += 1
        identifier = run_id or f"run_{self._counter}"
        self.runs[identifier] = {
            "run_id": identifier,
            "task_id": task.task_id,
            "account_id": account_id,
            "round_number": round_number,
            "status": "pending",
            "payload": copy.deepcopy(payload),
            "result_payload": None,
        }
        return identifier

    def commit(self, run_id: str, result_payload: dict) -> bool:
        if self.runs[run_id]["status"] != "pending":
            return False
        self.runs[run_id]["status"] = "committed"
        self.runs[run_id]["result_payload"] = copy.deepcopy(result_payload)
        return True

    def abort(self, run_id: str, reason: str) -> None:
        self.runs[run_id]["status"] = "aborted"
        self.runs[run_id]["result_payload"] = {"reason": reason}


class SimplePage:
    def __init__(self, page_kind: str) -> None:
        self.page_kind = page_kind


class StubHandler:
    def __init__(
        self,
        calls: list[str],
        name: str,
        *,
        status: str = "completed",
        details: dict | None = None,
        action=None,
    ) -> None:
        self.calls = calls
        self.name = name
        self.status = status
        self.details = dict(details or {})
        self.action = action

    def run(self, _page) -> TaskModuleResult:
        self.calls.append(self.name)
        if self.action is not None:
            self.action()
        return TaskModuleResult(
            self.status,
            f"{self.name}_{self.status}",
            steps=[self.name],
            details=dict(self.details),
        )


class ScriptedPageSource:
    ACTIVE_PAGES = {
        PageKind.TRAINING_ACTIVE,
        PageKind.TRAINING_MAIN,
        PageKind.TRAINING_OBSERVING,
        PageKind.ALARM_REMATCH_FIRST,
    }

    def __init__(self, calls: list[str]) -> None:
        self.calls = calls
        self.current_kind = PageKind.HOME
        self.active_successor = ""
        self.popup_continues = 0
        self.observations: list[str] = []
        self.wait_calls = 0

    def set_page(self, page_kind: str, *, active_successor: str = "") -> None:
        self.current_kind = page_kind
        self.active_successor = active_successor

    def _page(self, page_kind: str):
        if page_kind == PageKind.COMPLETION_CONFIRM:
            source = self

            class CompletionConfirmPage:
                page_kind = PageKind.COMPLETION_CONFIRM

                def confirm_completion(self):
                    source.calls.append("confirm_completion")
                    source.set_page(PageKind.AWAKENING_SELECTION)
                    return SimplePage(PageKind.AWAKENING_SELECTION)

            return CompletionConfirmPage()
        if page_kind == PageKind.COMPLETION_POPUP:
            source = self

            class CompletionPopupPage:
                page_kind = PageKind.COMPLETION_POPUP

                def completion_actions(self):
                    return CompletionActions(True, True)

                def continue_training(self):
                    source.calls.append("continue_popup")
                    source.popup_continues += 1
                    # Final-popup “もう一度育成する” returns to scenario select,
                    # so the next round must rerun the full preparation flow.
                    source.set_page(PageKind.SCENARIO_SELECT)
                    return SimplePage(PageKind.SCENARIO_SELECT)

                def return_home(self):
                    source.calls.append("home_popup")
                    source.set_page(PageKind.HOME)
                    return SimplePage(PageKind.HOME)

            return CompletionPopupPage()
        return SimplePage(page_kind)

    def current_page(self):
        kind = self.current_kind
        if kind in self.ACTIVE_PAGES:
            raise AssertionError("Auto 等待页不应通过 current_page() 高频观察")
        self.observations.append(kind)
        return self._page(kind)

    def wait_for_actionable_page(self, active_page_kinds):
        self.wait_calls += 1
        while self.current_kind in active_page_kinds:
            self.observations.append(self.current_kind)
            if not self.active_successor:
                raise AssertionError("测试页面源缺少 Auto 停止点后继页面")
            self.current_kind = self.active_successor
            self.active_successor = ""
        return self.current_page()


class OrchestratorDispatchTests(unittest.TestCase):
    def _task(self, max_rounds: int = 2) -> MultiRoundTask:
        return MultiRoundTask(
            task_id="task_orchestrator",
            name="总调度器",
            max_rounds=max_rounds,
            max_alarm_per_run=5,
        )

    def _handlers(
        self,
        calls: list[str],
        source: ScriptedPageSource,
    ) -> TaskDispatcherHandlers:
        def prepare() -> None:
            source.set_page(
                PageKind.TRAINING_ACTIVE,
                active_successor=PageKind.ALARM_FAILURE,
            )

        def alarm_factory(used: int) -> StubHandler:
            return StubHandler(
                calls,
                "alarm_retry",
                details={"alarms_used": used + 2},
                action=lambda: source.set_page(
                    PageKind.TRAINING_ACTIVE,
                    active_successor=PageKind.COMPLETION_CONFIRM,
                ),
            )

        return TaskDispatcherHandlers(
            training_preparation=StubHandler(
                calls,
                "training_preparation",
                action=prepare,
            ),
            ending_skill=StubHandler(calls, "ending_skill"),
            specified_factor=StubHandler(calls, "specified_factor"),
            awakening_evolution=StubHandler(
                calls,
                "awakening_evolution",
                action=lambda: source.set_page(PageKind.REGAINED_FACTOR_SELECTION),
            ),
            regained_factor=StubHandler(
                calls,
                "regained_factor",
                details={"factor_meets_target": False},
                action=lambda: source.set_page(PageKind.UMA_DETAIL),
            ),
            settlement_advance=StubHandler(
                calls,
                "settlement_advance",
                action=lambda: source.set_page(PageKind.COMPLETION_POPUP),
            ),
            alarm_retry_factory=alarm_factory,
        )

    def test_two_round_dispatch_aggregates_outcomes_and_persists_session(self) -> None:
        task = self._task(max_rounds=2)
        calls: list[str] = []
        source = ScriptedPageSource(calls)
        sessions = InMemorySessionStore()
        runs = InMemoryRunStore()
        finalizations: list[tuple[str, object]] = []
        startup_calls: list[str] = []

        def startup() -> TaskStartupResult:
            startup_calls.append("startup")
            return TaskStartupResult(
                "completed",
                "account_confirmed",
                account_id="account_runtime",
                trainer_id="123456789",
                trainer_name="调度训练员",
            )

        def finalize(run_id: str, outcome) -> dict:
            finalizations.append((run_id, outcome))
            runs.commit(run_id, dict(outcome.details))
            return {"action": "committed", "run_id": run_id}

        result = MultiRoundTaskOrchestrator(
            task,
            source,
            startup,
            sessions=sessions,
            runs=runs,
            handlers=self._handlers(calls, source),
            finalize_round=finalize,
        ).run()

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "max_rounds_reached")
        self.assertEqual(result.details["rounds_completed"], 2)
        self.assertEqual(startup_calls, ["startup"])
        self.assertGreaterEqual(source.wait_calls, 3)
        self.assertIsNone(task.account_id)
        self.assertEqual(len(runs.runs), 2)
        self.assertTrue(all(item["status"] == "committed" for item in runs.runs.values()))
        self.assertTrue(
            all(item["account_id"] == "account_runtime" for item in runs.runs.values())
        )
        self.assertEqual([outcome.round_number for _, outcome in finalizations], [1, 2])
        self.assertEqual([outcome.alarms_used for _, outcome in finalizations], [2, 2])
        self.assertTrue(all(outcome.saved_safely for _, outcome in finalizations))
        self.assertTrue(all(not outcome.factor_meets_target for _, outcome in finalizations))

        session = sessions.sessions[result.details["session_id"]]
        self.assertEqual(session["status"], "completed")
        self.assertEqual(session["phase"], "completed")
        self.assertEqual(session["round_number"], 2)
        self.assertEqual(session["payload"]["rounds_completed"], 2)
        self.assertEqual(session["account_id"], "account_runtime")

        self.assertEqual(
            [call for call in calls if not call.endswith("_popup")],
            [
                "training_preparation",
                "alarm_retry",
                "ending_skill",
                "specified_factor",
                "confirm_completion",
                "awakening_evolution",
                "regained_factor",
                "settlement_advance",
                "training_preparation",
                "alarm_retry",
                "ending_skill",
                "specified_factor",
                "confirm_completion",
                "awakening_evolution",
                "regained_factor",
                "settlement_advance",
            ],
        )
        self.assertIn("continue_popup", calls)
        self.assertIn("home_popup", calls)

    def test_attach_mode_dispatches_attach_handler_without_training_preparation(self) -> None:
        task = self._task(max_rounds=1)
        task.entry_mode = TaskEntryMode.ATTACH_ONGOING_TRAINING.value
        calls: list[str] = []
        source = ScriptedPageSource(calls)
        source.set_page(PageKind.AUTO_PLAN_DIALOG)
        handlers = self._handlers(calls, source)
        handlers.ongoing_training_attach = StubHandler(
            calls,
            "ongoing_training_attach",
            action=lambda: source.set_page(
                PageKind.TRAINING_ACTIVE,
                active_successor=PageKind.COMPLETION_POPUP,
            ),
        )
        sessions = InMemorySessionStore()
        runs = InMemoryRunStore()

        def startup() -> TaskStartupResult:
            return TaskStartupResult(
                "completed",
                "ongoing_training_account_context_ready",
                account_id="account_runtime",
                trainer_id="123456789",
                trainer_name="接续训练员",
            )

        result = MultiRoundTaskOrchestrator(
            task,
            source,
            startup,
            sessions=sessions,
            runs=runs,
            handlers=handlers,
            finalize_round=lambda run_id, outcome: runs.commit(run_id, dict(outcome.details)),
        ).run()

        self.assertEqual(result.status, "completed")
        self.assertIn("ongoing_training_attach", calls)
        self.assertNotIn("training_preparation", calls)
        self.assertEqual(calls[0], "ongoing_training_attach")
        session = sessions.sessions[result.details["session_id"]]
        self.assertEqual(session["account_id"], "account_runtime")

    def test_resume_reobserves_popup_without_repeating_startup(self) -> None:
        task = self._task(max_rounds=3)
        calls: list[str] = []
        source = ScriptedPageSource(calls)
        source.set_page(PageKind.COMPLETION_POPUP)
        sessions = InMemorySessionStore()
        runs = InMemoryRunStore()
        run_id = runs.create_pending(
            task,
            1,
            {"resume": True},
            run_id="run_existing",
            account_id="account_runtime",
        )
        session_id = sessions.create(
            task.task_id,
            account_id="account_runtime",
            status=TaskSessionStatus.PAUSED,
            phase="settlement",
            round_number=1,
            run_id=run_id,
            payload={
                "alarms_used": 2,
                "factor_meets_target": True,
                "steps": ["before_restart"],
            },
        )
        startup_calls: list[str] = []
        finalizations: list[object] = []

        def unexpected_startup():
            startup_calls.append("startup")
            raise AssertionError("恢复会话时不应重新确认账号")

        def finalize(selected_run_id: str, outcome) -> dict:
            finalizations.append((selected_run_id, outcome))
            runs.commit(selected_run_id, dict(outcome.details))
            return {"action": "committed"}

        result = MultiRoundTaskOrchestrator(
            task,
            source,
            unexpected_startup,
            sessions=sessions,
            runs=runs,
            handlers=self._handlers(calls, source),
            finalize_round=finalize,
            resume_session_id=session_id,
        ).run()

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "target_met_and_saved")
        self.assertEqual(startup_calls, [])
        self.assertEqual(len(finalizations), 1)
        selected_run_id, outcome = finalizations[0]
        self.assertEqual(selected_run_id, "run_existing")
        self.assertEqual(outcome.alarms_used, 2)
        self.assertTrue(outcome.factor_meets_target)
        self.assertEqual(runs.runs["run_existing"]["status"], "committed")
        self.assertEqual(sessions.sessions[session_id]["status"], "completed")
        self.assertEqual(sessions.sessions[session_id]["payload"]["steps"][0], "before_restart")

    def test_resume_in_training_active_dispatches_skill_selection_to_alarm_retry(self) -> None:
        task = self._task(max_rounds=1)
        calls: list[str] = []
        source = ScriptedPageSource(calls)
        source.set_page(PageKind.SKILL_SELECTION)
        sessions = InMemorySessionStore()
        runs = InMemoryRunStore()
        run_id = runs.create_pending(
            task,
            1,
            {},
            run_id="run_skill_selection",
            account_id="account_runtime",
        )
        session_id = sessions.create(
            task.task_id,
            account_id="account_runtime",
            status=TaskSessionStatus.PAUSED,
            phase="training_active",
            round_number=1,
            run_id=run_id,
            payload={"alarms_used": 1, "factor_meets_target": False},
        )
        handlers = self._handlers(calls, source)
        handlers.alarm_retry_factory = lambda _used: StubHandler(
            calls,
            "alarm_retry_resumed",
            status="paused",
        )

        result = MultiRoundTaskOrchestrator(
            task,
            source,
            None,
            sessions=sessions,
            runs=runs,
            handlers=handlers,
            resume_session_id=session_id,
        ).run()

        self.assertEqual(result.status, "paused")
        self.assertIn("alarm_retry_resumed", calls)
        self.assertEqual(source.observations, [PageKind.SKILL_SELECTION])
        self.assertEqual(source.wait_calls, 0)

    def test_unknown_page_pauses_and_persists_reason(self) -> None:
        task = self._task(max_rounds=1)
        calls: list[str] = []
        source = ScriptedPageSource(calls)
        sessions = InMemorySessionStore()
        runs = InMemoryRunStore()

        def prepare() -> None:
            source.set_page("unexpected_page")

        handlers = self._handlers(calls, source)
        handlers.training_preparation = StubHandler(
            calls,
            "training_preparation",
            action=prepare,
        )
        result = MultiRoundTaskOrchestrator(
            task,
            source,
            lambda: TaskStartupResult(
                "completed",
                account_id="account_runtime",
            ),
            sessions=sessions,
            runs=runs,
            handlers=handlers,
        ).run()

        self.assertEqual(result.status, "paused")
        self.assertIn("unexpected_page", result.reason)
        session = sessions.sessions[result.details["session_id"]]
        self.assertEqual(session["status"], "paused")
        self.assertEqual(session["phase"], "training_active")
        self.assertEqual(session["payload"]["pause_reason"], result.reason)
        self.assertEqual(next(iter(runs.runs.values()))["status"], "pending")

    def test_reserved_hot_spring_event_pauses_safely_without_handler(self) -> None:
        task = self._task(max_rounds=1)
        calls: list[str] = []
        source = ScriptedPageSource(calls)
        sessions = InMemorySessionStore()
        runs = InMemoryRunStore()

        handlers = self._handlers(calls, source)
        handlers.training_preparation = StubHandler(
            calls,
            "training_preparation",
            action=lambda: source.set_page(PageKind.HOT_SPRING_EVENT),
        )
        result = MultiRoundTaskOrchestrator(
            task,
            source,
            lambda: TaskStartupResult("completed", account_id="account_runtime"),
            sessions=sessions,
            runs=runs,
            handlers=handlers,
        ).run()

        self.assertEqual(result.status, "paused")
        self.assertIn("温泉事件", result.reason)
        session = sessions.sessions[result.details["session_id"]]
        self.assertEqual(session["status"], "paused")
        self.assertEqual(session["phase"], "training_active")
        self.assertEqual(
            session["payload"]["stop_point"],
            "hot_spring_event",
        )

    def test_viewport_guard_change_pauses_and_persists_geometry(self) -> None:
        task = self._task(max_rounds=1)
        calls: list[str] = []
        source = ScriptedPageSource(calls)
        sessions = InMemorySessionStore()
        runs = InMemoryRunStore()
        handlers = self._handlers(calls, source)
        handlers.training_preparation = StubHandler(
            calls,
            "training_preparation",
            action=lambda: source.set_page(PageKind.TRAINING_ACTIVE),
        )
        baseline = ViewportProfile(1920, 1080, "landscape", 1920 / 1080)
        current = ViewportProfile(1080, 1920, "portrait", 1080 / 1920)
        viewport_error = ViewportGuardError(
            ViewportCheck(
                False,
                "viewport_orientation_changed",
                "游戏画面方向已变化，任务已暂停",
                baseline,
                current,
                abs(current.aspect_ratio - baseline.aspect_ratio)
                / baseline.aspect_ratio,
            ),
            screenshot_path="/tmp/viewport-mismatch.png",
        )

        def reject_wait(_active_page_kinds):
            raise viewport_error

        source.wait_for_actionable_page = reject_wait
        result = MultiRoundTaskOrchestrator(
            task,
            source,
            lambda: TaskStartupResult("completed", account_id="account_runtime"),
            sessions=sessions,
            runs=runs,
            handlers=handlers,
        ).run()

        self.assertEqual(result.status, "paused")
        self.assertIn("方向已变化", result.reason)
        session = sessions.sessions[result.details["session_id"]]
        guard_details = session["payload"]["viewport_guard"]
        self.assertEqual(
            guard_details["reason_code"],
            "viewport_orientation_changed",
        )
        self.assertEqual(guard_details["baseline"]["width"], 1920)
        self.assertEqual(guard_details["current"]["orientation"], "portrait")
        self.assertEqual(
            guard_details["screenshot_path"],
            "/tmp/viewport-mismatch.png",
        )


class TaskSessionPersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        self.root.mkdir(parents=True)
        self.database = Database(self.root / "task-sessions.db")
        self.database.initialize()
        self.accounts = AccountRepository(self.database)
        self.tasks = TaskRepository(self.database)
        self.runs = RunRepository(self.database)
        self.sessions = TaskSessionRepository(self.database)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_pending_run_uses_runtime_account_without_binding_task(self) -> None:
        account_id = self.accounts.create("运行时账号", trainer_id="123456789")
        task = MultiRoundTask(task_id="task_unbound", name="未绑定任务")
        self.tasks.save(task)

        run_id = self.runs.create_pending(task, 1, {"round": 1}, account_id=account_id)

        run = self.runs.get(run_id)
        self.assertIsNotNone(run)
        assert run is not None
        self.assertEqual(run["account_id"], account_id)
        self.assertEqual(run["status"], "pending")
        loaded_task = self.tasks.get(task.task_id)
        self.assertIsNotNone(loaded_task)
        assert loaded_task is not None
        self.assertIsNone(loaded_task.account_id)

    def test_session_repository_persists_phase_payload_and_open_resume(self) -> None:
        account_id = self.accounts.create("会话账号", trainer_id="987654321")
        task = MultiRoundTask(task_id="task_session", name="会话任务")
        self.tasks.save(task)
        run_id = self.runs.create_pending(task, 1, {}, account_id=account_id)
        session_id = self.sessions.create(task.task_id, phase="startup", round_number=0)

        self.sessions.save(
            session_id,
            account_id=account_id,
            status=TaskSessionStatus.PAUSED,
            phase="training_active",
            round_number=1,
            run_id=run_id,
            payload={"alarms_used": 1, "factor_meets_target": False},
        )

        loaded = self.sessions.get(session_id)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded["status"], "paused")
        self.assertEqual(loaded["phase"], "training_active")
        self.assertEqual(loaded["run_id"], run_id)
        self.assertEqual(loaded["payload"]["alarms_used"], 1)
        latest = self.sessions.latest_open(task.task_id)
        self.assertIsNotNone(latest)
        assert latest is not None
        self.assertEqual(latest["session_id"], session_id)

        self.sessions.save(session_id, status=TaskSessionStatus.COMPLETED)
        completed = self.sessions.get(session_id)
        self.assertIsNotNone(completed)
        assert completed is not None
        self.assertEqual(completed["status"], "completed")
        self.assertIsNotNone(completed["finished_at"])
        self.assertIsNone(self.sessions.latest_open(task.task_id))

    def test_failed_session_is_terminal_and_has_finished_timestamp(self) -> None:
        account_id = self.accounts.create("失败会话账号", trainer_id="111111111")
        task = MultiRoundTask(task_id="task_failed_session", name="失败会话任务")
        self.tasks.save(task)
        run_id = self.runs.create_pending(task, 1, {}, account_id=account_id)
        session_id = self.sessions.create(
            task.task_id,
            account_id=account_id,
            status=TaskSessionStatus.RUNNING,
            phase="training_active",
            round_number=1,
            run_id=run_id,
        )

        self.sessions.save(
            session_id,
            status=TaskSessionStatus.FAILED,
            payload={"failure_reason": "runtime error"},
        )

        failed = self.sessions.get(session_id)
        self.assertIsNotNone(failed)
        assert failed is not None
        self.assertEqual(failed["status"], "failed")
        self.assertIsNotNone(failed["finished_at"])
        self.assertEqual(failed["payload"]["failure_reason"], "runtime error")
        self.assertIsNone(self.sessions.latest_open(task.task_id))

    def test_legacy_task_session_table_is_migrated_to_allow_failed_status(self) -> None:
        legacy_path = self.root / "legacy-sessions.db"
        connection = sqlite3.connect(legacy_path)
        connection.executescript(
            """
            CREATE TABLE task_sessions (
                session_id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                account_id TEXT,
                status TEXT NOT NULL CHECK (status IN ('running', 'paused', 'completed', 'stopped')),
                phase TEXT NOT NULL,
                round_number INTEGER NOT NULL DEFAULT 0,
                run_id TEXT,
                payload TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                finished_at TEXT
            );
            """
        )
        connection.commit()
        connection.close()

        database = Database(legacy_path)
        database.initialize()
        with database.connection() as migrated:
            table_sql = migrated.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='task_sessions'"
            ).fetchone()["sql"]
        self.assertIn("'failed'", table_sql)

        TaskRepository(database).save(MultiRoundTask(task_id="legacy_task", name="旧任务"))
        sessions = TaskSessionRepository(database)
        session_id = sessions.create("legacy_task", status=TaskSessionStatus.FAILED)
        loaded = sessions.get(session_id)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded["status"], "failed")


class TaskDispatcherWiringTests(unittest.TestCase):
    def test_from_task_wires_ending_skill_preset_group_options(self) -> None:
        task = MultiRoundTask(
            task_id="task_group",
            name="预设组任务",
            ending_skill_preset_group_enabled=True,
            ending_skill_preset_group=7,
        )

        handlers = TaskDispatcherHandlers.from_task(task)

        self.assertTrue(handlers.ending_skill.preset_group_enabled)
        self.assertEqual(handlers.ending_skill.preset_group_slot, 7)
        self.assertIn(
            PageKind.SKILL_SET_SELECTION,
            MultiRoundTaskOrchestrator.SETTLEMENT_PAGES,
        )
        self.assertIn(
            PageKind.SKILL_SET_ACQUIRE_CONFIRM,
            MultiRoundTaskOrchestrator.SETTLEMENT_PAGES,
        )


if __name__ == "__main__":
    unittest.main()
