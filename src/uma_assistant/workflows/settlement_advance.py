from __future__ import annotations

from typing import Any, cast

from uma_assistant.workflows.page_contracts import (
    AdvanceableSettlementPage,
    CompletionPopupPage,
    PageActionError,
    PageKind,
    TaskPage,
)
from uma_assistant.workflows.task_module import TaskModuleResult


class SettlementAdvanceHandler:
    """Click through known settlement pages without extracting or persisting data."""

    ACTION_IDS = {
        "close": "settlement_click_close",
        "decide": "settlement_click_decide",
        "next": "settlement_click_next",
    }
    KNOWN_PAGES = {
        PageKind.UMA_DETAIL,
        PageKind.TITLE_POPUP,
        PageKind.RESULT_REWARD,
        PageKind.EVENT_REWARD,
    }
    HANDOFF_PAGES = {
        PageKind.REGAINED_FACTOR_SELECTION,
        PageKind.COMPLETION_CONFIRM,
        PageKind.AWAKENING_SELECTION,
        PageKind.AWAKENING_CONFIRM,
        PageKind.EVOLUTION_RESULT_ANIMATION,
        PageKind.FACTOR_CONFIRM,
        PageKind.FACTOR_SELECTION,
        PageKind.SKILL_SELECTION,
    }

    def __init__(
        self,
        *,
        control=None,
        event_log=None,
        max_steps: int = 24,
    ) -> None:
        self.control = control
        self.event_log = event_log
        self.max_steps = max(1, int(max_steps))

    def _checkpoint(self, name: str) -> None:
        if self.control is not None:
            self.control.checkpoint(name)

    def _event(self, message: str, **details: Any) -> None:
        if self.event_log is not None:
            self.event_log.write("task.settlement_advance", message, **details)

    def _completion_result(
        self,
        page: TaskPage,
        *,
        steps: list[str],
        handled_pages: list[str],
    ) -> TaskModuleResult:
        actions = cast(CompletionPopupPage, page).completion_actions()
        self._event(
            "已到达育成完了弹窗，交由回合判定处理器",
            steps=steps,
            handled_pages=handled_pages,
        )
        return TaskModuleResult(
            "completed",
            "reached_completion_popup",
            steps=steps,
            details={
                "reached_completion_popup": True,
                "handled_pages": handled_pages,
                "continue_available": bool(actions.continue_available),
                "home_available": bool(actions.home_available),
            },
        )

    def run(self, initial_page: TaskPage) -> TaskModuleResult:
        steps: list[str] = []
        handled_pages: list[str] = []
        page = initial_page

        for step_number in range(1, self.max_steps + 1):
            self._checkpoint(f"settlement:step:{step_number}")
            if page.page_kind == PageKind.COMPLETION_POPUP:
                return self._completion_result(
                    page,
                    steps=steps,
                    handled_pages=handled_pages,
                )
            if page.page_kind in self.HANDOFF_PAGES:
                self._event(
                    "结算推进交还专用页面处理器",
                    steps=steps,
                    handled_pages=handled_pages,
                    next_page_kind=page.page_kind,
                )
                return TaskModuleResult(
                    "completed",
                    "settlement_handoff",
                    steps=steps,
                    details={
                        "settlement_handoff": True,
                        "handled_pages": handled_pages,
                        "next_page_kind": page.page_kind,
                    },
                )
            if page.page_kind not in self.KNOWN_PAGES:
                if not handled_pages:
                    return TaskModuleResult("not_required", "settlement_page_not_present")
                reason = f"结算推进遇到无法识别的页面，已完成 {len(handled_pages)} 页"
                self._event(
                    reason,
                    steps=steps,
                    handled_pages=handled_pages,
                    observed_page_kind=page.page_kind,
                )
                return TaskModuleResult(
                    "paused",
                    reason,
                    steps=steps,
                    details={
                        "handled_pages": handled_pages,
                        "observed_page_kind": page.page_kind,
                    },
                )

            settlement_page = cast(AdvanceableSettlementPage, page)
            try:
                action_kind = settlement_page.action_kind()
                if action_kind not in self.ACTION_IDS:
                    reason = f"结算页面返回了未知动作：{action_kind}"
                    self._event(reason, steps=steps, handled_pages=handled_pages)
                    return TaskModuleResult("paused", reason, steps=steps, details={"handled_pages": handled_pages})
                if not settlement_page.wait_until_action_ready():
                    reason = f"结算页面 {page.page_kind} 的推进动作尚未可用"
                    self._event(reason, steps=steps, handled_pages=handled_pages)
                    return TaskModuleResult("paused", reason, steps=steps, details={"handled_pages": handled_pages})
                handled_pages.append(page.page_kind)
                page = settlement_page.advance()
                steps.append(self.ACTION_IDS[action_kind])
            except PageActionError as exc:
                reason = str(exc) or f"结算页面 {page.page_kind} 推进失败"
                self._event(reason, steps=steps, handled_pages=handled_pages)
                return TaskModuleResult("paused", reason, steps=steps, details={"handled_pages": handled_pages})

        reason = f"结算页面推进超过安全步骤上限 {self.max_steps}"
        self._event(reason, steps=steps, handled_pages=handled_pages)
        return TaskModuleResult("paused", reason, steps=steps, details={"handled_pages": handled_pages})
