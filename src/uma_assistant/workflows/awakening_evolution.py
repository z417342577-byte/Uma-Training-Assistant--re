from __future__ import annotations

from typing import Any, cast

from uma_assistant.workflows.page_contracts import (
    AwakeningConfirmPage,
    AwakeningSelectionPage,
    EvolutionResultAnimationPage,
    EvolutionOption,
    PageActionError,
    PageKind,
    TaskPage,
)
from uma_assistant.workflows.task_module import TaskModuleResult, normalize_task_text


class AwakeningEvolutionHandler:
    """Advance awakening-evolution pages using selection and button clicks only."""

    NEGATIVE_OPTION_MARKERS = ("進化しない", "進化なし", "进化不")
    DISABLED_STATES = {"disabled", "inactive", "unavailable"}
    SELECTED_STATES = {"selected", "checked", "done"}

    def __init__(
        self,
        *,
        control=None,
        event_log=None,
        max_pages: int = 8,
    ) -> None:
        self.control = control
        self.event_log = event_log
        self.max_pages = max(1, int(max_pages))

    def _checkpoint(self, name: str) -> None:
        if self.control is not None:
            self.control.checkpoint(name)

    def _event(self, message: str, **details: Any) -> None:
        if self.event_log is not None:
            self.event_log.write("task.awakening_evolution", message, **details)

    @classmethod
    def _eligible_option(cls, option: EvolutionOption) -> bool:
        label = normalize_task_text(f"{option.label} {option.key}")
        if any(marker in label for marker in cls.NEGATIVE_OPTION_MARKERS):
            return False
        state = normalize_task_text(option.state)
        return state not in cls.DISABLED_STATES and state not in cls.SELECTED_STATES

    @classmethod
    def _is_negative_option(cls, option: EvolutionOption) -> bool:
        if bool(getattr(option, "is_negative", False)):
            return True
        label = normalize_task_text(f"{option.label} {option.key}")
        return any(marker in label for marker in cls.NEGATIVE_OPTION_MARKERS)

    def run(self, initial_page: TaskPage) -> TaskModuleResult:
        if initial_page.page_kind not in {
            PageKind.AWAKENING_SELECTION,
            PageKind.AWAKENING_CONFIRM,
            PageKind.EVOLUTION_RESULT_ANIMATION,
        }:
            return TaskModuleResult("not_required", "awakening_selection_not_present")

        steps: list[str] = []
        options_clicked: list[str] = []
        pages_handled = 0
        first_page_number = 1
        if initial_page.page_kind == PageKind.EVOLUTION_RESULT_ANIMATION:
            try:
                self._checkpoint("awakening:animation")
                result = cast(EvolutionResultAnimationPage, initial_page).advance()
                steps.append("advance_evolution_result_animation")
            except PageActionError as exc:
                reason = str(exc) or "技能进化结果动画推进失败"
                self._event(reason, steps=steps)
                return TaskModuleResult("paused", reason, steps=steps)
            return TaskModuleResult(
                "completed",
                "evolution_animation_advanced",
                steps=steps,
                details={"next_page_kind": result.page_kind},
            )
        if initial_page.page_kind == PageKind.AWAKENING_CONFIRM:
            pages_handled = 1
            try:
                self._checkpoint("awakening:confirm:resume")
                result = cast(AwakeningConfirmPage, initial_page).confirm()
                steps.append("confirm_evolution")
            except PageActionError as exc:
                reason = str(exc) or "觉醒技能进化确认失败"
                self._event(reason, steps=steps)
                return TaskModuleResult("paused", reason, steps=steps)
            if result.page_kind != PageKind.AWAKENING_SELECTION:
                self._event(
                    "从觉醒进化确认页继续处理完成",
                    steps=steps,
                    pages_handled=pages_handled,
                )
                return TaskModuleResult(
                    "completed",
                    "awakening_confirmation_completed",
                    steps=steps,
                    details={
                        "pages_handled": pages_handled,
                        "options_clicked": options_clicked,
                        "resumed_from_confirmation": True,
                    },
                )
            page = cast(AwakeningSelectionPage, result)
            first_page_number = 2
        else:
            page = cast(AwakeningSelectionPage, initial_page)

        for page_number in range(first_page_number, self.max_pages + 1):
            self._checkpoint(f"awakening:page:{page_number}")
            pages_handled += 1
            try:
                context = str(getattr(page, "context", "awakening") or "awakening")
                if context != "scenario":
                    selector = getattr(page, "select_no_evolution", None)
                    if callable(selector):
                        found_negative = bool(selector())
                    else:
                        negatives = [
                            option
                            for option in page.evolution_options
                            if self._is_negative_option(option)
                        ]
                        for option in negatives:
                            if normalize_task_text(option.state) in self.SELECTED_STATES:
                                continue
                            option_key = option.key or option.label
                            page.select_evolution_option(option_key)
                            options_clicked.append(option_key)
                        found_negative = bool(negatives)
                    if not found_negative:
                        reason = "觉醒技能进化页未找到任何進化しない选项"
                        self._event(reason, steps=steps)
                        return TaskModuleResult("paused", reason, steps=steps)
                    steps.append("select_no_evolution")
                else:
                    for option in page.evolution_options:
                        if not self._eligible_option(option):
                            continue
                        option_key = (
                            option.key
                            or option.label
                            or f"option_{len(options_clicked) + 1}"
                        )
                        self._checkpoint(f"awakening:select:{option_key}")
                        page.select_evolution_option(option_key)
                        steps.append(f"select_evolution_{option_key}")
                        options_clicked.append(option_key)

                self._checkpoint(f"awakening:submit:{page_number}")
                result = page.submit()
                steps.append("click_evolution_decide")

                if result.page_kind == PageKind.AWAKENING_CONFIRM:
                    self._checkpoint(f"awakening:confirm:{page_number}")
                    result = cast(AwakeningConfirmPage, result).confirm()
                    steps.append("confirm_evolution")
            except PageActionError as exc:
                reason = str(exc) or "觉醒技能进化页面动作失败"
                self._event(reason, steps=steps)
                return TaskModuleResult("paused", reason, steps=steps)

            if result.page_kind == PageKind.AWAKENING_SELECTION:
                page = cast(AwakeningSelectionPage, result)
                continue

            self._event(
                "觉醒技能进化处理完成",
                steps=steps,
                pages_handled=pages_handled,
                options_clicked=options_clicked,
            )
            return TaskModuleResult(
                "completed",
                "awakening_selection_completed",
                steps=steps,
                details={
                    "pages_handled": pages_handled,
                    "options_clicked": options_clicked,
                },
            )

        reason = f"觉醒技能进化页面超过安全上限 {self.max_pages} 页仍未结束"
        self._event(reason, steps=steps)
        return TaskModuleResult("paused", reason, steps=steps)
