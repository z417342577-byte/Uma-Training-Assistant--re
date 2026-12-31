from __future__ import annotations

from typing import Any, cast

from uma_assistant.data.factor_options import canonical_specified_factor_id
from uma_assistant.domain.models import InheritanceFactorPreset
from uma_assistant.workflows.page_contracts import (
    CompletionConfirmPage,
    FactorConfirmPage,
    FactorSelectionPage,
    PageActionError,
    PageKind,
    TaskPage,
)
from uma_assistant.workflows.task_module import TaskModuleResult


def choose_specified_factor_id(
    primary_factor_id: object,
    secondary_factor_id: object = "",
    *,
    primary_disabled: bool = False,
) -> tuple[str, int, bool]:
    """Choose from UI availability without reading aptitude grades.

    The secondary option's disabled state is intentionally not checked.
    """

    primary = canonical_specified_factor_id(primary_factor_id)
    secondary = canonical_specified_factor_id(secondary_factor_id)
    if primary and not primary_disabled:
        return primary, 1, False
    if secondary:
        return secondary, 2, True
    return "", 0, False


class SpecifiedFactorHandler:
    """Handle the fixed completion-factor selection path through typed pages."""

    def __init__(
        self,
        preset: InheritanceFactorPreset | None,
        *,
        control=None,
        event_log=None,
    ) -> None:
        self.preset = preset
        self.control = control
        self.event_log = event_log
        self.primary_factor_id = canonical_specified_factor_id(
            getattr(preset, "specified_factor_id", "")
        )
        self.secondary_factor_id = canonical_specified_factor_id(
            getattr(preset, "specified_factor_id_secondary", "")
        )

    def _checkpoint(self, name: str) -> None:
        if self.control is not None:
            self.control.checkpoint(name)

    def _event(self, message: str, **details: Any) -> None:
        if self.event_log is not None:
            self.event_log.write("task.specified_factor", message, **details)

    def run(self, initial_page: TaskPage) -> TaskModuleResult:
        if not self.preset or not self.primary_factor_id:
            return TaskModuleResult("not_required", "specified_factor_not_configured")

        steps: list[str] = []
        try:
            confirm_page: FactorConfirmPage | None = None
            selection_page: FactorSelectionPage | None = None
            if initial_page.page_kind == PageKind.COMPLETION_CONFIRM:
                self._checkpoint("specified_factor:open")
                confirm_page = cast(CompletionConfirmPage, initial_page).open_specified_factor()
                steps.append("open_specified_factor")
            elif initial_page.page_kind == PageKind.FACTOR_CONFIRM:
                confirm_page = cast(FactorConfirmPage, initial_page)
            elif initial_page.page_kind == PageKind.FACTOR_SELECTION:
                selection_page = cast(FactorSelectionPage, initial_page)
            else:
                return TaskModuleResult("not_required", "specified_factor_page_not_present")

            if selection_page is None:
                assert confirm_page is not None
                self._checkpoint("specified_factor:change")
                selection_page = confirm_page.open_factor_selection()
                steps.append("change_specified_factor")

            primary_selectable = selection_page.is_factor_selectable(self.primary_factor_id)
            chosen_factor_id, priority, fallback_used = choose_specified_factor_id(
                self.primary_factor_id,
                self.secondary_factor_id,
                primary_disabled=not primary_selectable,
            )
            if not chosen_factor_id:
                reason = "第一顺位不可选，且未设置可用的第二顺位指定因子"
                self._event(reason, steps=steps)
                return TaskModuleResult("paused", reason, steps=steps)

            self._checkpoint("specified_factor:select")
            confirm_page = selection_page.select_factor(chosen_factor_id)
            steps.append(
                "select_secondary_factor" if fallback_used else "select_primary_factor"
            )

            self._checkpoint("specified_factor:confirm")
            confirm_page.confirm()
            steps.append("confirm_specified_factor")
        except PageActionError as exc:
            reason = str(exc) or "指定因子页面动作失败"
            self._event(reason, steps=steps)
            return TaskModuleResult("paused", reason, steps=steps)

        self._event(
            "指定因子确认完成",
            steps=steps,
            factor_id=chosen_factor_id,
            priority=priority,
            fallback_used=fallback_used,
        )
        return TaskModuleResult(
            "completed",
            "specified_factor_confirmed",
            steps=steps,
            details={
                "factor_id": chosen_factor_id,
                "priority": priority,
                "fallback_used": fallback_used,
            },
        )
