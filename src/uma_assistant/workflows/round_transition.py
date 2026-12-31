from __future__ import annotations

from typing import Any

from uma_assistant.domain.models import MultiRoundTask
from uma_assistant.workflows.page_contracts import (
    PageActionError,
    PageKind,
    TaskPage,
)
from uma_assistant.workflows.rounds import NextAction, RoundOutcome, decide_next_action
from uma_assistant.workflows.task_module import TaskModuleResult


class RoundTransitionHandler:
    """Click continue-training or home on the final completion popup."""

    TRAINING_ACTIVE_PAGES = {
        PageKind.TRAINING_ACTIVE,
        PageKind.TRAINING_MAIN,
        PageKind.TRAINING_OBSERVING,
    }
    TRAINING_PREPARATION_PAGES = {
        PageKind.TRAINING_PREPARATION,
        PageKind.SCENARIO_SELECT,
        PageKind.TRAINING_CHARACTER_SELECT,
        PageKind.INHERITANCE_FORMATION,
        PageKind.FINAL_CONFIRM,
        PageKind.TRAINING_START,
    }

    def __init__(
        self,
        task: MultiRoundTask,
        outcome: RoundOutcome,
        *,
        control=None,
        event_log=None,
    ) -> None:
        self.task = task
        self.outcome = outcome
        self.control = control
        self.event_log = event_log

    def _checkpoint(self, name: str) -> None:
        if self.control is not None:
            self.control.checkpoint(name)

    def _event(self, message: str, **details: Any) -> None:
        if self.event_log is not None:
            self.event_log.write("task.round_transition", message, **details)

    @classmethod
    def _next_page_kind(cls, page: TaskPage) -> str:
        if page.page_kind in cls.TRAINING_ACTIVE_PAGES:
            return "training_active"
        if page.page_kind in cls.TRAINING_PREPARATION_PAGES:
            return "training_preparation"
        return "unknown"

    def run(self, completion_page: TaskPage) -> TaskModuleResult:
        action, decision_reason = decide_next_action(self.task, self.outcome)
        details: dict[str, Any] = {
            "action": action.value,
            "decision_reason": decision_reason,
            "round_number": self.outcome.round_number,
        }
        if completion_page.page_kind != PageKind.COMPLETION_POPUP:
            reason = "回合转换处理器未收到育成完了弹窗"
            self._event(reason, **details, page_kind=completion_page.page_kind)
            return TaskModuleResult("paused", reason, details=details)
        if action is NextAction.PAUSE:
            self._event("回合判定为暂停，不执行最终弹窗点击", **details)
            return TaskModuleResult("paused", decision_reason, details=details)

        popup = completion_page
        actions = popup.completion_actions()
        try:
            if action is NextAction.RUN_AGAIN:
                if not actions.continue_available:
                    reason = "育成完了弹窗的继续育成按钮当前不可用"
                    self._event(reason, **details)
                    return TaskModuleResult("paused", reason, details=details)
                self._checkpoint("round_transition:continue")
                next_page = popup.continue_training()
                next_page_kind = self._next_page_kind(next_page)
                if next_page_kind == "unknown":
                    reason = "点击继续育成后无法判断进入训练还是训练准备页面"
                    self._event(reason, **details, page_kind=next_page.page_kind)
                    return TaskModuleResult("paused", reason, details=details)
                details["next_page"] = next_page_kind
                details["target_page_kind"] = next_page.page_kind
                self._event("已点击继续育成", **details)
                return TaskModuleResult(
                    "completed",
                    "continue_training_clicked",
                    steps=["continue_training_round"],
                    details=details,
                )

            if not actions.home_available:
                reason = "育成完了弹窗的回主页按钮当前不可用"
                self._event(reason, **details)
                return TaskModuleResult("paused", reason, details=details)
            self._checkpoint("round_transition:home")
            home_page = popup.return_home()
            if home_page.page_kind not in {PageKind.HOME, PageKind.HOME_MENU}:
                reason = "点击回主页后未确认返回主页"
                self._event(reason, **details, page_kind=home_page.page_kind)
                return TaskModuleResult("paused", reason, details=details)
            details["termination"] = (
                "success" if action is NextAction.GO_HOME_SUCCESS else "stopped"
            )
            details["target_page_kind"] = home_page.page_kind
            self._event("已返回主页并结束多轮任务", **details)
            return TaskModuleResult(
                "completed",
                "returned_home",
                steps=["return_home_after_round"],
                details=details,
            )
        except PageActionError as exc:
            reason = str(exc) or "最终弹窗动作失败"
            self._event(reason, **details)
            return TaskModuleResult("paused", reason, details=details)
