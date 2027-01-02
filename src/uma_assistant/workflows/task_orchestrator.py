from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

from uma_assistant.domain.enums import TaskEntryMode, TaskExecutionPhase, TaskSessionStatus
from uma_assistant.domain.models import (
    AlarmSkillPreset,
    EndingSkillPreset,
    InheritanceFactorPreset,
    MultiRoundTask,
)
from uma_assistant.runtime.control import RunStopped
from uma_assistant.workflows.alarm_retry import AlarmRetryHandler
from uma_assistant.workflows.awakening_evolution import AwakeningEvolutionHandler
from uma_assistant.workflows.ending_skill import EndingSkillHandler
from uma_assistant.workflows.ongoing_training import OngoingTrainingAttachHandler
from uma_assistant.workflows.page_contracts import (
    CompletionConfirmPage,
    PageActionError,
    PageKind,
    TaskPage,
    TaskPageSource,
)
from uma_assistant.workflows.regained_factor import RegainedFactorHandler
from uma_assistant.workflows.round_transition import RoundTransitionHandler
from uma_assistant.workflows.rounds import RoundOutcome
from uma_assistant.workflows.settlement_advance import SettlementAdvanceHandler
from uma_assistant.workflows.specified_factor import SpecifiedFactorHandler
from uma_assistant.workflows.task_module import TaskModuleResult
from uma_assistant.workflows.task_viewport import ViewportGuardError
from uma_assistant.workflows.training_start import TrainingPreparationHandler


class TaskRunStore(Protocol):
    def create_pending(
        self,
        task: MultiRoundTask,
        round_number: int,
        payload: dict,
        run_id: str | None = None,
        *,
        account_id: str | None = None,
    ) -> str:
        ...

    def commit(self, run_id: str, result_payload: dict) -> bool:
        ...

    def abort(self, run_id: str, reason: str) -> None:
        ...


class TaskSessionStore(Protocol):
    def create(self, task_id: str, **values: Any) -> str:
        ...

    def save(self, session_id: str, **values: Any) -> None:
        ...

    def get(self, session_id: str) -> dict[str, Any] | None:
        ...


class TaskStartupRunner(Protocol):
    def run(self) -> Any:
        ...


def _outcome_to_dict(outcome: RoundOutcome) -> dict[str, Any]:
    return {
        "round_number": outcome.round_number,
        "factor_meets_target": bool(outcome.factor_meets_target),
        "saved_safely": bool(outcome.saved_safely),
        "alarms_used": int(outcome.alarms_used),
        "status": outcome.status,
        "reason": outcome.reason,
        "details": dict(outcome.details),
    }


def _outcome_from_dict(value: dict[str, Any]) -> RoundOutcome:
    return RoundOutcome(
        round_number=int(value.get("round_number", 1) or 1),
        factor_meets_target=bool(value.get("factor_meets_target", False)),
        saved_safely=bool(value.get("saved_safely", False)),
        alarms_used=max(0, int(value.get("alarms_used", 0) or 0)),
        status=str(value.get("status", "completed") or "completed"),
        reason=str(value.get("reason", "") or ""),
        details=dict(value.get("details") or {}),
    )


@dataclass(slots=True)
class TaskDispatcherHandlers:
    """Handler instances used by the single multi-round dispatch loop."""

    training_preparation: Any
    ending_skill: Any
    specified_factor: Any
    awakening_evolution: Any
    regained_factor: Any
    settlement_advance: Any
    alarm_retry_factory: Callable[[int], Any]
    hot_spring_event: Any | None = None
    ongoing_training_attach: Any | None = None

    @classmethod
    def from_task(
        cls,
        task: MultiRoundTask,
        *,
        ending_skill_preset: EndingSkillPreset | None = None,
        alarm_skill_preset: AlarmSkillPreset | None = None,
        inheritance_factor_preset: InheritanceFactorPreset | None = None,
        trainer_ability_enabled: bool = False,
        tp_recovery_item: str = "タフネス30",
        hot_spring_event_handler: Any | None = None,
        control=None,
        event_log=None,
    ) -> TaskDispatcherHandlers:
        def alarm_factory(alarms_used: int) -> AlarmRetryHandler:
            return AlarmRetryHandler(
                alarm_skill_preset,
                max_alarm_per_run=task.max_alarm_per_run,
                alarms_used=alarms_used,
                control=control,
                event_log=event_log,
            )

        return cls(
            training_preparation=TrainingPreparationHandler(
                task,
                trainer_ability_enabled=trainer_ability_enabled,
                tp_recovery_item=tp_recovery_item,
                control=control,
                event_log=event_log,
            ),
            ending_skill=EndingSkillHandler(
                ending_skill_preset,
                control=control,
                event_log=event_log,
                legacy_learning_enabled=False,
                preset_group_enabled=task.ending_skill_preset_group_enabled,
                preset_group_slot=task.ending_skill_preset_group,
            ),
            specified_factor=SpecifiedFactorHandler(
                inheritance_factor_preset,
                control=control,
                event_log=event_log,
            ),
            awakening_evolution=AwakeningEvolutionHandler(
                control=control,
                event_log=event_log,
            ),
            regained_factor=RegainedFactorHandler(
                inheritance_factor_preset,
                control=control,
                event_log=event_log,
            ),
            settlement_advance=SettlementAdvanceHandler(
                control=control,
                event_log=event_log,
            ),
            alarm_retry_factory=alarm_factory,
            hot_spring_event=hot_spring_event_handler,
            ongoing_training_attach=OngoingTrainingAttachHandler(
                control=control,
                event_log=event_log,
            ),
        )


@dataclass(slots=True)
class _RoundState:
    round_number: int
    run_id: str = ""
    alarms_used: int = 0
    factor_meets_target: bool = False
    completion_flags: set[str] = field(default_factory=set)
    outcome: RoundOutcome | None = None


class MultiRoundTaskOrchestrator:
    """Single dispatch loop for startup, rounds, settlement and round transitions.

    The orchestrator only consumes strongly typed :class:`TaskPage` objects. It
    persists coarse phases at meaningful boundaries so a restarted process can
    re-observe the current page and continue dispatching.
    """

    ACTIVE_WAIT_PAGES = {
        PageKind.TRAINING_ACTIVE,
        PageKind.TRAINING_MAIN,
        PageKind.TRAINING_OBSERVING,
        PageKind.ALARM_REMATCH_FIRST,
    }
    ALARM_PAGES = {
        PageKind.ALARM_FAILURE,
        PageKind.ALARM_DIALOG,
    }
    SETTLEMENT_PAGES = {
        PageKind.COMPLETION_CONFIRM,
        PageKind.AWAKENING_SELECTION,
        PageKind.AWAKENING_CONFIRM,
        PageKind.FACTOR_CONFIRM,
        PageKind.FACTOR_SELECTION,
        PageKind.REGAINED_FACTOR_SELECTION,
        PageKind.UMA_DETAIL,
        PageKind.TITLE_POPUP,
        PageKind.RESULT_REWARD,
        PageKind.EVENT_REWARD,
        PageKind.COMPLETION_POPUP,
        PageKind.SKILL_SET_SELECTION,
        PageKind.SKILL_SET_ACQUIRE_CONFIRM,
    }
    ADVANCE_SETTLEMENT_PAGES = {
        PageKind.UMA_DETAIL,
        PageKind.TITLE_POPUP,
        PageKind.RESULT_REWARD,
        PageKind.EVENT_REWARD,
    }
    SUCCESS_STATUSES = {"completed", "not_required"}

    def __init__(
        self,
        task: MultiRoundTask,
        page_source: TaskPageSource,
        startup: Callable[[], Any] | TaskStartupRunner | None,
        *,
        sessions: TaskSessionStore,
        runs: TaskRunStore,
        handlers: TaskDispatcherHandlers | None = None,
        finalize_round: Callable[[str, RoundOutcome], Any] | None = None,
        resume_session_id: str | None = None,
        phase_callback: Callable[[str], None] | None = None,
        control=None,
        event_log=None,
    ) -> None:
        self.task = task
        self.page_source = page_source
        self.startup = startup
        self.sessions = sessions
        self.runs = runs
        self.handlers = handlers or TaskDispatcherHandlers.from_task(
            task,
            control=control,
            event_log=event_log,
        )
        self.finalize_round = finalize_round
        self.resume_session_id = str(resume_session_id or "").strip() or None
        self.control = control
        self.event_log = event_log
        self.phase_callback = phase_callback

        self._session_id = ""
        self._phase = TaskExecutionPhase.STARTUP
        self._account_id = ""
        self._round_state = _RoundState(round_number=0)
        self._completed_run_ids: list[str] = []
        self._steps: list[str] = []
        self._session_data: dict[str, Any] = {}
        self._started = False
        self._reobserve_after_resume = bool(self.resume_session_id)

    def _checkpoint(self, name: str) -> None:
        if self.control is not None:
            self.control.checkpoint(name)

    def _event(self, message: str, **details: Any) -> None:
        if self.event_log is not None:
            self.event_log.write("task.orchestrator", message, **details)

    def _base_details(self) -> dict[str, Any]:
        return {
            "session_id": self._session_id,
            "phase": self._phase.value,
            "round_number": self._round_state.round_number,
            "run_id": self._round_state.run_id,
            "rounds_completed": len(self._completed_run_ids),
            "completed_run_ids": list(self._completed_run_ids),
            "alarms_used": self._round_state.alarms_used,
            "factor_meets_target": self._round_state.factor_meets_target,
        }

    def _persist(
        self,
        *,
        status: TaskSessionStatus = TaskSessionStatus.RUNNING,
        extra: dict[str, Any] | None = None,
    ) -> None:
        payload = dict(self._session_data)
        payload.update(
            {
                "rounds_completed": len(self._completed_run_ids),
                "completed_run_ids": list(self._completed_run_ids),
                "alarms_used": self._round_state.alarms_used,
                "factor_meets_target": self._round_state.factor_meets_target,
                "steps": list(self._steps),
            }
        )
        if self._round_state.outcome is not None:
            payload["outcome"] = _outcome_to_dict(self._round_state.outcome)
        else:
            payload.pop("outcome", None)
        if extra:
            payload.update(extra)
        self._session_data = payload
        self.sessions.save(
            self._session_id,
            account_id=self._account_id or None,
            status=status,
            phase=self._phase.value,
            round_number=self._round_state.round_number,
            run_id=self._round_state.run_id or None,
            payload=payload,
        )
        if self.phase_callback is not None:
            self.phase_callback(self._phase.value)

    def _load_session(self, session: dict[str, Any]) -> None:
        if session.get("task_id") != self.task.task_id:
            raise ValueError("任务会话不属于当前多轮任务")
        if str(session.get("status")) not in {
            TaskSessionStatus.RUNNING.value,
            TaskSessionStatus.PAUSED.value,
        }:
            raise ValueError("已结束的任务会话不能恢复")

        self._session_id = str(session["session_id"])
        try:
            self._phase = TaskExecutionPhase(str(session.get("phase") or "startup"))
        except ValueError:
            self._phase = TaskExecutionPhase.STARTUP
        self._account_id = str(session.get("account_id") or "")
        payload = dict(session.get("payload") or {})
        self._session_data = payload
        self._steps = [str(item) for item in payload.get("steps", [])]
        self._completed_run_ids = [
            str(item) for item in payload.get("completed_run_ids", []) if str(item)
        ]
        stored_round = max(0, int(session.get("round_number") or 0))
        round_number = stored_round if stored_round else (
            0 if self._phase is TaskExecutionPhase.STARTUP else 1
        )
        outcome_data = payload.get("outcome")
        outcome = _outcome_from_dict(outcome_data) if isinstance(outcome_data, dict) else None
        if outcome is not None and outcome.round_number != round_number:
            outcome = None
        self._round_state = _RoundState(
            round_number=round_number,
            run_id=str(session.get("run_id") or ""),
            alarms_used=max(0, int(payload.get("alarms_used", 0) or 0)),
            factor_meets_target=bool(payload.get("factor_meets_target", False)),
            outcome=outcome,
        )

    def _begin_session(self) -> None:
        if self.resume_session_id is None:
            self._session_id = self.sessions.create(
                self.task.task_id,
                account_id=None,
                status=TaskSessionStatus.RUNNING,
                phase=TaskExecutionPhase.STARTUP.value,
                round_number=0,
                payload={},
            )
            self._event("任务会话已创建", session_id=self._session_id)
            return

        session = self.sessions.get(self.resume_session_id)
        if session is None:
            raise KeyError(self.resume_session_id)
        self._load_session(session)
        self._persist(status=TaskSessionStatus.RUNNING)
        self._event(
            "任务会话已恢复，将重新观察当前页面",
            session_id=self._session_id,
            phase=self._phase.value,
            round_number=self._round_state.round_number,
        )

    def _invoke_startup(self) -> Any:
        if self.startup is None:
            return None
        if callable(self.startup):
            return self.startup()
        return self.startup.run()

    def _confirm_account_once(self) -> TaskModuleResult | None:
        if self._account_id and self._phase is not TaskExecutionPhase.STARTUP:
            return None
        self._checkpoint("task_orchestrator:startup")
        result = self._invoke_startup()
        if result is None:
            return self._pause("缺少任务启动账号确认流程")
        startup_details = (
            result.as_dict() if hasattr(result, "as_dict") else {"status": str(result)}
        )
        if not bool(getattr(result, "completed", False)):
            paused_account = str(getattr(result, "account_id", "") or "").strip()
            if paused_account:
                self._account_id = paused_account
            reason = str(getattr(result, "reason", "") or "启动账号确认失败")
            return self._pause(reason, extra={"startup": startup_details})

        account_id = str(getattr(result, "account_id", "") or "").strip()
        if not account_id:
            return self._pause(
                "启动账号确认完成但未返回运行账号",
                extra={"startup": startup_details},
            )
        self._account_id = account_id
        self._round_state = _RoundState(round_number=1)
        entry_mode = str(
            getattr(self.task, "entry_mode", TaskEntryMode.NEW_TRAINING.value)
            or TaskEntryMode.NEW_TRAINING.value
        ).strip()
        self._phase = (
            TaskExecutionPhase.ATTACHING_TRAINING
            if entry_mode == TaskEntryMode.ATTACH_ONGOING_TRAINING.value
            else TaskExecutionPhase.TRAINING_PREPARATION
        )
        self._persist(
            extra={
                "startup": startup_details,
                "runtime_account_id": account_id,
            }
        )
        self._event(
            "启动账号确认完成，进入第 1 轮准备或接续阶段",
            session_id=self._session_id,
            account_id=account_id,
            entry_mode=entry_mode,
            phase=self._phase.value,
        )
        return None

    def _merge_result(self, result: Any) -> TaskModuleResult:
        normalized = result if isinstance(result, TaskModuleResult) else TaskModuleResult(
            str(getattr(result, "status", "paused") or "paused"),
            str(getattr(result, "reason", "") or ""),
            list(getattr(result, "steps", []) or []),
            dict(getattr(result, "details", {}) or {}),
        )
        if normalized.steps:
            self._steps.extend(str(step) for step in normalized.steps)
        return normalized

    def _result_payload(self, result: TaskModuleResult) -> dict[str, Any]:
        return {
            "status": result.status,
            "reason": result.reason,
            "steps": list(result.steps),
            "details": dict(result.details),
        }

    def _pause(
        self,
        reason: str,
        *,
        extra: dict[str, Any] | None = None,
    ) -> TaskModuleResult:
        normalized_reason = str(reason or "多轮任务暂停")
        persist_extra = dict(extra or {})
        persist_extra["pause_reason"] = normalized_reason
        self._persist(status=TaskSessionStatus.PAUSED, extra=persist_extra)
        if self.control is not None and not self.control.stop_requested and not self.control.terminal:
            self.control.request_pause(normalized_reason)
        self._event(
            "多轮任务暂停",
            reason=normalized_reason,
            **self._base_details(),
        )
        return TaskModuleResult(
            "paused",
            normalized_reason,
            steps=list(self._steps),
            details=self._base_details(),
        )

    def _complete(
        self,
        reason: str,
        transition_details: dict[str, Any],
    ) -> TaskModuleResult:
        self._phase = TaskExecutionPhase.COMPLETED
        self._persist(
            status=TaskSessionStatus.COMPLETED,
            extra={"last_transition": dict(transition_details)},
        )
        self._event(
            "多轮任务完成",
            reason=reason,
            **self._base_details(),
        )
        details = self._base_details()
        details["last_transition"] = dict(transition_details)
        return TaskModuleResult(
            "completed",
            reason,
            steps=list(self._steps),
            details=details,
        )

    def _ensure_pending_run(self) -> TaskModuleResult | None:
        if self._round_state.run_id:
            return None
        if self._phase not in {
            TaskExecutionPhase.TRAINING_PREPARATION,
            TaskExecutionPhase.ATTACHING_TRAINING,
            TaskExecutionPhase.TRAINING_ACTIVE,
        }:
            return self._pause(
                f"当前阶段 {self._phase.value} 缺少本轮 run_id，无法继续",
            )
        if not self._account_id:
            return self._pause("本轮缺少已确认的运行时账号，无法创建 pending run")
        payload = {
            "session_id": self._session_id,
            "account_id": self._account_id,
            "round_number": self._round_state.round_number,
            "resumed": self.resume_session_id is not None,
        }
        try:
            run_id = self.runs.create_pending(
                self.task,
                self._round_state.round_number,
                payload,
                account_id=self._account_id,
            )
        except Exception as exc:
            return self._pause(str(exc) or "创建本轮 pending run 失败")
        self._round_state.run_id = str(run_id)
        self._persist(extra={"round_started": True})
        self._event(
            "本轮 pending run 已创建",
            **self._base_details(),
            account_id=self._account_id,
        )
        return None

    def _handle_training_preparation(self, page: TaskPage) -> TaskModuleResult | None:
        result = self._merge_result(self.handlers.training_preparation.run(page))
        if result.pause:
            return self._pause(
                result.reason or "训练准备暂停",
                extra={"last_handler": self._result_payload(result)},
            )
        if result.status not in self.SUCCESS_STATUSES:
            return self._pause(
                f"训练准备返回未知状态：{result.status}",
                extra={"last_handler": self._result_payload(result)},
            )
        self._phase = TaskExecutionPhase.TRAINING_ACTIVE
        self._persist(extra={"last_preparation": self._result_payload(result)})
        self._event(
            "训练准备完成，进入育成等待阶段",
            **self._base_details(),
        )
        return None

    def _handle_ongoing_training_attach(self, page: TaskPage) -> TaskModuleResult | None:
        if self.handlers.ongoing_training_attach is None:
            return self._pause("接续育成处理器尚未配置")
        result = self._merge_result(self.handlers.ongoing_training_attach.run(page))
        if result.pause:
            return self._pause(
                result.reason or "接续游戏内育成暂停",
                extra={"last_handler": self._result_payload(result)},
            )
        if result.status not in self.SUCCESS_STATUSES:
            return self._pause(
                f"接续育成返回未知状态：{result.status}",
                extra={"last_handler": self._result_payload(result)},
            )
        self._phase = TaskExecutionPhase.TRAINING_ACTIVE
        self._persist(extra={"last_attach": self._result_payload(result)})
        self._event(
            "已接续游戏内育成并进入 Auto 等待阶段",
            **self._base_details(),
        )
        return None

    def _enter_settlement(self, page_kind: str) -> None:
        if self._phase is TaskExecutionPhase.SETTLEMENT:
            return
        self._phase = TaskExecutionPhase.SETTLEMENT
        self._persist(extra={"settlement_entry_page": page_kind})
        self._event(
            "已进入结算阶段",
            page_kind=page_kind,
            **self._base_details(),
        )

    def _observe_expected_completion_confirm(self) -> CompletionConfirmPage | TaskModuleResult:
        self._checkpoint("task_orchestrator:observe_completion_confirm")
        current = self.page_source.current_page()
        if current.page_kind != PageKind.COMPLETION_CONFIRM:
            return self._pause(
                "育成完了確認处理结束后未重新观察到同一页面",
                extra={"observed_page_kind": current.page_kind},
            )
        return cast(CompletionConfirmPage, current)

    def _handle_completion_confirm(self, page: TaskPage) -> TaskModuleResult | None:
        current = cast(CompletionConfirmPage, page)
        substeps = (
            ("ending_skill", self.handlers.ending_skill, "结局技能"),
            ("specified_factor", self.handlers.specified_factor, "指定因子"),
        )
        for key, handler, label in substeps:
            if key in self._round_state.completion_flags:
                continue
            result = self._merge_result(handler.run(current))
            if result.pause:
                return self._pause(
                    result.reason or f"{label}处理暂停",
                    extra={"last_handler": self._result_payload(result)},
                )
            if result.status not in self.SUCCESS_STATUSES:
                return self._pause(
                    f"{label}处理器返回未知状态：{result.status}",
                    extra={"last_handler": self._result_payload(result)},
                )
            self._round_state.completion_flags.add(key)
            if result.status == "completed":
                observed = self._observe_expected_completion_confirm()
                if isinstance(observed, TaskModuleResult):
                    return observed
                current = observed

        self._checkpoint("task_orchestrator:confirm_completion")
        try:
            next_page = current.confirm_completion()
        except ViewportGuardError as exc:
            return self._pause(
                str(exc) or "游戏视口发生变化",
                extra={"viewport_guard": dict(exc.details)},
            )
        except PageActionError as exc:
            return self._pause(str(exc) or "离开育成完了確認页面失败")
        self._steps.append("confirm_completion")
        next_kind = str(getattr(next_page, "page_kind", "") or "")
        if not next_kind or next_kind == PageKind.COMPLETION_CONFIRM:
            return self._pause(
                "点击育成完了確認后仍停留在原页面或无法判断下一页",
                extra={"next_page_kind": next_kind},
            )
        self._event(
            "已离开育成完了確認页面",
            next_page_kind=next_kind,
            **self._base_details(),
        )
        return None

    def _run_alarm_retry(self, page: TaskPage) -> TaskModuleResult | None:
        before = self._round_state.alarms_used
        handler = self.handlers.alarm_retry_factory(before)
        def update_alarm_count(result: TaskModuleResult) -> None:
            reported = result.details.get("alarms_used")
            if reported is not None:
                self._round_state.alarms_used = max(before, int(reported or 0))

        return self._execute_handler(
            handler,
            page,
            "闹钟重赛",
            on_result=update_alarm_count,
        )

    def _execute_handler(
        self,
        handler: Any,
        page: TaskPage,
        label: str,
        *,
        on_result: Callable[[TaskModuleResult], None] | None = None,
        completion_flag: str = "",
        persisted_key: str = "",
    ) -> TaskModuleResult | None:
        result = self._merge_result(handler.run(page))
        if on_result is not None:
            on_result(result)
        if result.pause:
            return self._pause(
                result.reason or f"{label}暂停",
                extra={"last_handler": self._result_payload(result)},
            )
        if result.status not in self.SUCCESS_STATUSES:
            return self._pause(
                f"{label}处理器返回未知状态：{result.status}",
                extra={"last_handler": self._result_payload(result)},
            )
        if completion_flag:
            self._round_state.completion_flags.add(completion_flag)
        if persisted_key:
            self._persist(extra={persisted_key: self._result_payload(result)})
        return None

    def _build_outcome(self) -> RoundOutcome:
        if self._round_state.outcome is not None:
            return self._round_state.outcome
        return RoundOutcome(
            round_number=self._round_state.round_number,
            factor_meets_target=bool(self._round_state.factor_meets_target),
            saved_safely=True,
            alarms_used=max(0, int(self._round_state.alarms_used)),
            status="completed",
            reason="reached_completion_popup",
            details={
                "session_id": self._session_id,
                "run_id": self._round_state.run_id,
                "alarms_used": max(0, int(self._round_state.alarms_used)),
                "factor_meets_target": bool(self._round_state.factor_meets_target),
                "completion_popup_reached": True,
            },
        )

    def _finalize_outcome(self, outcome: RoundOutcome) -> Any:
        if not outcome.saved_safely or outcome.status != "completed":
            self.runs.abort(self._round_state.run_id, outcome.reason or "round_not_completed")
            return {"status": "aborted", "reason": outcome.reason}
        if self.finalize_round is not None:
            return self.finalize_round(self._round_state.run_id, outcome)
        self.runs.commit(self._round_state.run_id, dict(outcome.details))
        return {"status": "committed"}

    def _handle_completion_popup(self, page: TaskPage) -> TaskModuleResult | None:
        if not self._round_state.run_id:
            return self._pause("到达育成完了弹窗时缺少本轮 run_id")
        self._phase = TaskExecutionPhase.ROUND_TRANSITION
        outcome = self._build_outcome()
        self._round_state.outcome = outcome
        self._checkpoint("task_orchestrator:persist_outcome")
        self._persist(extra={"outcome_recorded": True})

        self._checkpoint("task_orchestrator:finalize_round")
        try:
            finalization = self._finalize_outcome(outcome)
        except Exception as exc:
            return self._pause(
                str(exc) or "本轮结果提交失败",
                extra={"outcome": _outcome_to_dict(outcome)},
            )

        if outcome.saved_safely and outcome.status == "completed":
            if self._round_state.run_id not in self._completed_run_ids:
                self._completed_run_ids.append(self._round_state.run_id)
        finalization_payload = (
            dict(finalization)
            if isinstance(finalization, dict)
            else {"result": str(finalization or "ok")}
        )
        self._persist(extra={"run_completion": finalization_payload})

        transition = RoundTransitionHandler(
            self.task,
            outcome,
            control=self.control,
            event_log=self.event_log,
        ).run(page)
        transition = self._merge_result(transition)
        if not transition.completed:
            return self._pause(
                transition.reason or "回合转换暂停",
                extra={"transition": self._result_payload(transition)},
            )

        transition_details = dict(transition.details)
        if transition_details.get("termination") in {"success", "stopped"}:
            reason = str(
                transition_details.get("decision_reason")
                or "multi_round_finished"
            )
            return self._complete(reason, transition_details)

        next_page = str(transition_details.get("next_page") or "")
        if next_page == "training_preparation":
            next_phase = TaskExecutionPhase.TRAINING_PREPARATION
        elif next_page == "training_active":
            next_phase = TaskExecutionPhase.TRAINING_ACTIVE
        else:
            return self._pause(
                "继续育成后无法确定下一轮所处阶段",
                extra={"transition": self._result_payload(transition)},
            )

        next_round = self._round_state.round_number + 1
        self._round_state = _RoundState(round_number=next_round)
        self._phase = next_phase
        self._session_data.pop("run_completion", None)
        self._session_data.pop("regained_factor", None)
        self._persist(extra={"last_transition": transition_details})
        self._event(
            "已进入下一轮",
            next_round=next_round,
            next_phase=next_phase.value,
            **self._base_details(),
        )
        return None

    def _dispatch_settlement(self, page: TaskPage) -> TaskModuleResult | None:
        kind = page.page_kind
        if kind == PageKind.COMPLETION_CONFIRM:
            return self._handle_completion_confirm(page)
        if kind in {
            PageKind.SKILL_SELECTION,
            PageKind.SKILL_SET_SELECTION,
            PageKind.SKILL_SET_ACQUIRE_CONFIRM,
        }:
            return self._execute_handler(
                self.handlers.ending_skill,
                page,
                "结局技能",
                completion_flag="ending_skill",
            )
        if kind in {PageKind.FACTOR_CONFIRM, PageKind.FACTOR_SELECTION}:
            return self._execute_handler(
                self.handlers.specified_factor,
                page,
                "指定因子",
                completion_flag="specified_factor",
            )
        if kind in {PageKind.AWAKENING_SELECTION, PageKind.AWAKENING_CONFIRM}:
            return self._execute_handler(
                self.handlers.awakening_evolution,
                page,
                "觉醒技能进化",
            )
        if kind == PageKind.EVOLUTION_RESULT_ANIMATION:
            return self._execute_handler(
                self.handlers.awakening_evolution,
                page,
                "觉醒技能进化结果动画",
            )
        if kind == PageKind.REGAINED_FACTOR_SELECTION:
            def record_factor_target(result: TaskModuleResult) -> None:
                if "factor_meets_target" in result.details:
                    self._round_state.factor_meets_target = bool(
                        result.details.get("factor_meets_target")
                    )

            return self._execute_handler(
                self.handlers.regained_factor,
                page,
                "再获得因子选择",
                on_result=record_factor_target,
                persisted_key="regained_factor",
            )
        if kind in self.ADVANCE_SETTLEMENT_PAGES:
            return self._execute_handler(
                self.handlers.settlement_advance,
                page,
                "结算推进",
            )
        if kind == PageKind.COMPLETION_POPUP:
            return self._handle_completion_popup(page)
        return self._pause(f"结算阶段遇到无法识别的页面：{kind}")

    def run(self) -> TaskModuleResult:
        if self._started:
            raise RuntimeError("同一个任务调度器实例不能重复运行")
        self._started = True
        try:
            self._begin_session()
            startup_pause = self._confirm_account_once()
            if startup_pause is not None:
                return startup_pause

            while True:
                self._checkpoint("task_orchestrator:loop")
                if self._phase in {
                    TaskExecutionPhase.COMPLETED,
                    TaskExecutionPhase.STOPPED,
                }:
                    return self._complete("session_already_terminal", {})

                pending_pause = self._ensure_pending_run()
                if pending_pause is not None:
                    return pending_pause

                if self._phase is TaskExecutionPhase.ATTACHING_TRAINING:
                    self._checkpoint("task_orchestrator:observe_attach")
                    page = self.page_source.current_page()
                    result = self._handle_ongoing_training_attach(page)
                    if result is not None:
                        return result
                    continue

                if self._phase is TaskExecutionPhase.TRAINING_PREPARATION:
                    self._checkpoint("task_orchestrator:observe")
                    page = self.page_source.current_page()
                    result = self._handle_training_preparation(page)
                    if result is not None:
                        return result
                    continue

                if self._phase is TaskExecutionPhase.TRAINING_ACTIVE:
                    active_kinds = frozenset(self.ACTIVE_WAIT_PAGES)
                    self._event(
                        "等待 Auto 停止点或可介入页面",
                        active_page_kinds=sorted(active_kinds),
                        **self._base_details(),
                    )
                    if self._reobserve_after_resume:
                        self._reobserve_after_resume = False
                        self._checkpoint("task_orchestrator:resume_observe")
                        current = self.page_source.current_page()
                        if current.page_kind in active_kinds:
                            self._checkpoint("task_orchestrator:wait_actionable")
                            page = self.page_source.wait_for_actionable_page(active_kinds)
                        else:
                            page = current
                    else:
                        self._checkpoint("task_orchestrator:wait_actionable")
                        page = self.page_source.wait_for_actionable_page(active_kinds)
                    self._checkpoint("task_orchestrator:actionable_observed")
                    kind = str(page.page_kind or "")
                    if kind in self.ACTIVE_WAIT_PAGES:
                        return self._pause(
                            f"等待接口在仍需 Auto 推进时返回了等待页面：{kind}",
                        )
                    if kind in self.ALARM_PAGES or kind == PageKind.SKILL_SELECTION:
                        result = self._run_alarm_retry(page)
                        if result is not None:
                            return result
                        continue
                    if kind == PageKind.HOT_SPRING_EVENT:
                        if self.handlers.hot_spring_event is None:
                            return self._pause(
                                "已识别到温泉事件停止点，但温泉事件处理器尚未配置",
                                extra={
                                    "stop_point": "hot_spring_event",
                                    "page_kind": kind,
                                },
                            )
                        result = self._execute_handler(
                            self.handlers.hot_spring_event,
                            page,
                            "温泉事件",
                        )
                        if result is not None:
                            return result
                        continue
                    if kind in self.SETTLEMENT_PAGES:
                        self._enter_settlement(kind)
                        result = self._dispatch_settlement(page)
                        if result is not None:
                            return result
                        continue
                    return self._pause(f"育成等待阶段遇到无法识别的页面：{kind}")

                if self._phase is TaskExecutionPhase.SETTLEMENT:
                    self._checkpoint("task_orchestrator:observe")
                    page = self.page_source.current_page()
                    result = self._dispatch_settlement(page)
                    if result is not None:
                        return result
                    continue

                if self._phase is TaskExecutionPhase.ROUND_TRANSITION:
                    self._checkpoint("task_orchestrator:observe")
                    page = self.page_source.current_page()
                    kind = str(page.page_kind or "")
                    if kind != PageKind.COMPLETION_POPUP:
                        return self._pause(
                            f"回合转换阶段重新观察到非育成完了弹窗页面：{kind}",
                        )
                    result = self._handle_completion_popup(page)
                    if result is not None:
                        return result
                    continue

                return self._pause(f"任务处于无法调度的阶段：{self._phase.value}")
        except RunStopped as exc:
            self._phase = TaskExecutionPhase.STOPPED
            self._persist(
                status=TaskSessionStatus.STOPPED,
                extra={"stop_reason": exc.reason},
            )
            self._event(
                "多轮任务已被停止",
                reason=exc.reason,
                **self._base_details(),
            )
            raise
        except ViewportGuardError as exc:
            return self._pause(
                str(exc) or "游戏视口发生变化",
                extra={"viewport_guard": dict(exc.details)},
            )
        except PageActionError as exc:
            return self._pause(str(exc) or "任务页面动作失败")
