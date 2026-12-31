from __future__ import annotations

from typing import Any, cast

from uma_assistant.workflows.page_contracts import (
    AutoEntryAdvancePage,
    AutoPlanDialogPage,
    PageActionError,
    PageKind,
    TaskPage,
    TrainingMainPage,
)
from uma_assistant.workflows.task_module import TaskModuleResult


class OngoingTrainingAttachHandler:
    """Attach the task to an already-running game training session.

    The handler only uses strongly typed page actions. It never guesses from
    OCR text or clicks an arbitrary button: pages must either expose the Auto
    entry or explicitly implement :class:`AutoEntryAdvancePage`.
    """

    ACTIVE_PAGES = {PageKind.TRAINING_ACTIVE, PageKind.TRAINING_OBSERVING}

    def __init__(
        self,
        *,
        control=None,
        event_log=None,
        max_steps: int = 12,
    ) -> None:
        self.control = control
        self.event_log = event_log
        self.max_steps = max(1, int(max_steps))

    def _checkpoint(self, name: str) -> None:
        if self.control is not None:
            self.control.checkpoint(name)

    def _event(self, message: str, **details: Any) -> None:
        if self.event_log is not None:
            self.event_log.write("task.ongoing_training", message, **details)

    @staticmethod
    def _signature(page: TaskPage) -> tuple[Any, ...]:
        classification = getattr(page, "classification", None)
        return (
            str(getattr(page, "page_kind", "") or ""),
            str(getattr(classification, "substate", "") or ""),
            getattr(page, "auto_entry_visible", None),
            getattr(page, "auto_running", None),
        )

    def _completed(
        self,
        reason: str,
        steps: list[str],
        *,
        initial_page_kind: str,
        auto_already_running: bool,
        auto_plan_started: bool,
    ) -> TaskModuleResult:
        details = {
            "initial_page_kind": initial_page_kind,
            "auto_already_running": auto_already_running,
            "auto_plan_started": auto_plan_started,
            "auto_running": True,
        }
        self._event("已接入游戏内正在进行的育成并确认 Auto 运行", steps=steps, **details)
        return TaskModuleResult(
            "completed",
            reason,
            steps=steps,
            details=details,
        )

    def _paused(
        self,
        reason: str,
        steps: list[str],
        *,
        page_kind: str,
        details: dict[str, Any] | None = None,
    ) -> TaskModuleResult:
        payload = {"page_kind": page_kind, **dict(details or {})}
        self._event(reason, steps=steps, **payload)
        return TaskModuleResult("paused", reason, steps=steps, details=payload)

    def run(self, initial_page: TaskPage) -> TaskModuleResult:
        page = initial_page
        initial_page_kind = str(page.page_kind or "")
        steps: list[str] = []
        auto_plan_started = False
        auto_already_running = False
        seen: dict[tuple[Any, ...], int] = {}

        try:
            for step_number in range(1, self.max_steps + 1):
                self._checkpoint(f"ongoing_training_attach:step:{step_number}")
                signature = self._signature(page)
                seen[signature] = seen.get(signature, 0) + 1
                if seen[signature] > 2:
                    return self._paused(
                        "接续流程重复停留在同一页面，已安全暂停",
                        steps,
                        page_kind=str(page.page_kind or ""),
                        details={"step_number": step_number, "repeated_signature": list(signature)},
                    )

                if page.page_kind in self.ACTIVE_PAGES:
                    started_by_attach = auto_plan_started
                    return self._completed(
                        (
                            "ongoing_training_auto_started"
                            if started_by_attach
                            else "ongoing_training_auto_active"
                        ),
                        steps,
                        initial_page_kind=initial_page_kind,
                        auto_already_running=not started_by_attach,
                        auto_plan_started=auto_plan_started,
                    )

                if page.page_kind == PageKind.TRAINING_MAIN:
                    training_main = cast(TrainingMainPage, page)
                    running = getattr(training_main, "auto_running", None)
                    entry_visible = getattr(training_main, "auto_entry_visible", None)
                    if running is True:
                        started_by_attach = auto_plan_started
                        auto_already_running = not started_by_attach
                        return self._completed(
                            (
                                "ongoing_training_auto_started"
                                if started_by_attach
                                else "ongoing_training_auto_already_running"
                            ),
                            steps,
                            initial_page_kind=initial_page_kind,
                            auto_already_running=auto_already_running,
                            auto_plan_started=auto_plan_started,
                        )
                    if running is None:
                        return self._paused(
                            "无法确认育成主画面当前的 Auto 运行状态",
                            steps,
                            page_kind=page.page_kind,
                            details={"auto_entry_visible": entry_visible},
                        )
                    if entry_visible is None or entry_visible is False:
                        return self._paused(
                            "育成主画面未检测到 Auto／おまかせ按钮",
                            steps,
                            page_kind=page.page_kind,
                            details={"auto_entry_visible": entry_visible, "auto_running": running},
                        )
                    self._checkpoint("ongoing_training_attach:open_auto_plan")
                    page = training_main.open_auto_plan()
                    steps.append("open_auto_plan")
                    continue

                if page.page_kind == PageKind.AUTO_PLAN_DIALOG:
                    self._checkpoint("ongoing_training_attach:start_default_auto_plan")
                    page = cast(AutoPlanDialogPage, page).start_default_auto_plan()
                    auto_plan_started = True
                    steps.append("start_default_auto_plan")
                    continue

                advance = getattr(page, "advance_toward_auto_entry", None)
                if callable(advance):
                    self._checkpoint("ongoing_training_attach:advance_page")
                    page = cast(AutoEntryAdvancePage, page).advance_toward_auto_entry()
                    steps.append(f"advance_from_{signature[0]}")
                    continue

                return self._paused(
                    f"接续育成遇到没有 Auto 入口且未实现安全推进的页面：{page.page_kind}",
                    steps,
                    page_kind=str(page.page_kind or ""),
                    details={"step_number": step_number},
                )
        except PageActionError as exc:
            reason = str(exc) or "接续育成页面动作失败"
            return self._paused(
                reason,
                steps,
                page_kind=str(page.page_kind or ""),
            )

        return self._paused(
            f"接续育成超过安全步骤上限 {self.max_steps}",
            steps,
            page_kind=str(page.page_kind or ""),
        )
