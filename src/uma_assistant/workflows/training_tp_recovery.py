from __future__ import annotations

from typing import Any, cast

from uma_assistant.workflows.page_contracts import (
    PageActionError,
    PageKind,
    TaskPage,
    TpQuantityConfirmPage,
    TpRecoveryListPage,
    TpShortagePromptPage,
    TrainingStartPage,
)
from uma_assistant.workflows.task_module import TaskModuleResult


class TrainingTpRecoveryHandler:
    """Handle the pre-training TP shortage dialog with one fixed recovery item."""

    def __init__(
        self,
        *,
        item_name: str = "タフネス30",
        control=None,
        event_log=None,
    ) -> None:
        self.item_name = item_name.strip() or "タフネス30"
        self.control = control
        self.event_log = event_log
        self.last_page: TaskPage | None = None

    def _checkpoint(self, name: str) -> None:
        if self.control is not None:
            self.control.checkpoint(name)

    def _event(self, message: str, **details: Any) -> None:
        if self.event_log is not None:
            self.event_log.write("task.tp_recovery", message, **details)

    def run(self, initial_page: TaskPage) -> TaskModuleResult:
        if initial_page.page_kind != PageKind.TP_SHORTAGE_PROMPT:
            return TaskModuleResult("not_required", "tp_shortage_prompt_not_present")
        self.last_page = None
        steps: list[str] = []
        page = cast(TpShortagePromptPage, initial_page)
        try:
            self._checkpoint("tp_recovery:open_list")
            recovery_list = page.open_recovery_list()
            steps.append("open_recovery_list")

            self._checkpoint("tp_recovery:use_item")
            quantity_page = cast(TpRecoveryListPage, recovery_list).use_item_once(
                self.item_name
            )
            steps.append("use_item_once")

            self._checkpoint("tp_recovery:confirm_one")
            recovery_list_again = cast(TpQuantityConfirmPage, quantity_page).confirm_one()
            steps.append("confirm_one")

            self._checkpoint("tp_recovery:close_list")
            preparation_page = cast(TpRecoveryListPage, recovery_list_again).close()
            steps.append("close_recovery_list")

            if preparation_page.page_kind not in {
                PageKind.TRAINING_START,
                PageKind.FINAL_CONFIRM,
                PageKind.TRAINING_PREPARATION,
            }:
                reason = "关闭TP回復列表后未返回育成开始页面"
                self._event(reason, steps=steps, page_kind=preparation_page.page_kind)
                return TaskModuleResult("paused", reason, steps=steps)

            self._checkpoint("tp_recovery:click_start_again")
            after_start = cast(TrainingStartPage, preparation_page).click_start()
            self.last_page = after_start
            steps.append("click_start_again")
        except PageActionError as exc:
            reason = str(exc) or "TP恢复页面动作失败"
            self._event(reason, steps=steps)
            return TaskModuleResult("paused", reason, steps=steps)

        if after_start.page_kind == PageKind.TP_SHORTAGE_PROMPT:
            reason = "使用一瓶恢复道具后仍提示TP不足"
            self._event(reason, steps=steps)
            return TaskModuleResult(
                "paused",
                reason,
                steps=steps,
                details={"resulting_page_kind": after_start.page_kind},
            )
        self._event("TP不足恢复完成", steps=steps, item_name=self.item_name)
        return TaskModuleResult(
            "completed",
            "tp_recovered_once",
            steps=steps,
            details={
                "item_name": self.item_name,
                "quantity": 1,
                "resulting_page_kind": after_start.page_kind,
            },
        )
