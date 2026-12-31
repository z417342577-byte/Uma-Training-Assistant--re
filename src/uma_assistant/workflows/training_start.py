from __future__ import annotations

from typing import Any, cast

from uma_assistant.domain.models import MultiRoundTask
from uma_assistant.workflows.page_contracts import (
    AutoPlanDialogPage,
    FinalConfirmPage,
    HomePage,
    InheritanceFormationPage,
    PageActionError,
    PageKind,
    PreparationStepPage,
    RaceScheduleRecallConfirmPage,
    TaskPage,
    TrainingMainPage,
    TrainingOpeningSkipPage,
)
from uma_assistant.workflows.task_module import TaskModuleResult
from uma_assistant.workflows.task_trainer_ability import TrainerAbilityPreparationHandler
from uma_assistant.workflows.training_tp_recovery import TrainingTpRecoveryHandler


class TrainingPreparationHandler:
    """Advance existing in-game presets through preparation and start training."""

    HOME_PAGES = {PageKind.HOME, PageKind.HOME_MENU}
    ACTIVE_PAGES = {
        PageKind.TRAINING_ACTIVE,
        PageKind.TRAINING_OBSERVING,
    }
    STARTUP_CHAIN_PAGES = {
        PageKind.TRAINING_OPENING_SKIP,
        PageKind.RACE_SCHEDULE_RECALL_CONFIRM,
        PageKind.TRAINING_MAIN,
        PageKind.AUTO_PLAN_DIALOG,
    }
    FINAL_PAGES = {PageKind.FINAL_CONFIRM, PageKind.TRAINING_START}
    PREPARATION_STEP_PAGES = {
        PageKind.TRAINING_PREPARATION,
        PageKind.SCENARIO_SELECT,
        PageKind.TRAINING_CHARACTER_SELECT,
        PageKind.SUPPORT_CONFIRMATION,
    }

    def __init__(
        self,
        task: MultiRoundTask,
        *,
        trainer_ability_enabled: bool = False,
        tp_recovery_item: str = "タフネス30",
        control=None,
        event_log=None,
        max_preparation_steps: int = 20,
    ) -> None:
        self.task = task
        self.trainer_ability_enabled = bool(trainer_ability_enabled)
        self.tp_recovery_item = tp_recovery_item.strip() or "タフネス30"
        self.control = control
        self.event_log = event_log
        self.max_preparation_steps = max(1, int(max_preparation_steps))
        self._trainer_ability_handler = TrainerAbilityPreparationHandler(
            control=control,
            event_log=event_log,
        )

    def _checkpoint(self, name: str) -> None:
        if self.control is not None:
            self.control.checkpoint(name)

    def _event(self, message: str, **details: Any) -> None:
        if self.event_log is not None:
            self.event_log.write("task.training_preparation", message, **details)

    def _completed(self, steps: list[str], *, tp_recovery_used: bool) -> TaskModuleResult:
        details = {
            "entered_training": True,
            "tp_recovery_used": tp_recovery_used,
        }
        self._event("训练准备、最终确认并进入育成主画面", steps=steps, **details)
        return TaskModuleResult(
            "completed",
            "training_started",
            steps=steps,
            details=details,
        )

    def _continue_inheritance(
        self,
        page: TaskPage,
        steps: list[str],
    ) -> TaskPage:
        inheritance_page = cast(InheritanceFormationPage, page)
        self._checkpoint("training_prepare:continue_inheritance")
        next_page = inheritance_page.continue_with_current()
        steps.append("continue_inheritance_with_current")
        return next_page

    def run(self, initial_page: TaskPage) -> TaskModuleResult:
        steps: list[str] = []
        page = initial_page
        if page.page_kind in self.ACTIVE_PAGES:
            return TaskModuleResult("not_required", "training_already_active")

        try:
            for step_number in range(1, self.max_preparation_steps + 1):
                self._checkpoint(f"training_prepare:step:{step_number}")
                if page.page_kind in self.ACTIVE_PAGES:
                    return self._completed(steps, tp_recovery_used=False)

                if page.page_kind in self.HOME_PAGES:
                    self._checkpoint("training_prepare:enter_training")
                    page = cast(HomePage, page).enter_training()
                    steps.append("enter_training")
                    continue

                if page.page_kind == PageKind.TRAINING_MAIN:
                    auto_running = getattr(page, "auto_running", None)
                    if auto_running is True:
                        return self._completed(steps, tp_recovery_used=False)
                    if auto_running is not False:
                        reason = "无法确认育成主画面的おまかせ育成状态"
                        self._event(reason, steps=steps)
                        return TaskModuleResult("paused", reason, steps=steps)
                    self._checkpoint("training_prepare:open_auto_plan")
                    page = cast(TrainingMainPage, page).open_auto_plan()
                    steps.append("open_auto_plan")
                    continue

                if page.page_kind == PageKind.TRAINING_OPENING_SKIP:
                    self._checkpoint("training_prepare:skip_opening")
                    step_kind = str(getattr(page, "stage", ""))
                    page = cast(TrainingOpeningSkipPage, page).skip_opening()
                    steps.append(f"skip_opening:{step_kind}" if step_kind else "skip_opening")
                    continue

                if page.page_kind == PageKind.RACE_SCHEDULE_RECALL_CONFIRM:
                    self._checkpoint("training_prepare:confirm_schedule_recall")
                    page = cast(RaceScheduleRecallConfirmPage, page).confirm_schedule_recall()
                    steps.append("confirm_schedule_recall")
                    continue

                if page.page_kind == PageKind.AUTO_PLAN_DIALOG:
                    self._checkpoint("training_prepare:start_auto_plan")
                    page = cast(AutoPlanDialogPage, page).start_default_auto_plan()
                    steps.append("start_default_auto_plan")
                    continue

                if page.page_kind in self.FINAL_PAGES:
                    final_page = cast(FinalConfirmPage, page)
                    if self.trainer_ability_enabled:
                        self._checkpoint("training_prepare:trainer_ability")
                        ability_result = self._trainer_ability_handler.run(final_page)
                        steps.extend(ability_result.steps)
                        if ability_result.pause:
                            reason = ability_result.reason or "训练员能力自动设定暂停"
                            self._event(reason, steps=steps, details=ability_result.details)
                            return TaskModuleResult(
                                "paused",
                                reason,
                                steps=steps,
                                details={"trainer_ability": dict(ability_result.details)},
                            )
                        if ability_result.page is not None:
                            if ability_result.page.page_kind not in self.FINAL_PAGES:
                                reason = "训练员能力处理完成后未返回最终确认页面"
                                self._event(
                                    reason,
                                    steps=steps,
                                    page_kind=ability_result.page.page_kind,
                                )
                                return TaskModuleResult("paused", reason, steps=steps)
                            final_page = cast(FinalConfirmPage, ability_result.page)

                    self._checkpoint("training_prepare:click_start")
                    page = final_page.click_start()
                    steps.append("click_start")
                    if page.page_kind == PageKind.TP_SHORTAGE_PROMPT:
                        recovery_handler = TrainingTpRecoveryHandler(
                            item_name=self.tp_recovery_item,
                            control=self.control,
                            event_log=self.event_log,
                        )
                        recovery = recovery_handler.run(page)
                        steps.extend(f"tp_recovery:{item}" for item in recovery.steps)
                        if recovery.pause:
                            reason = recovery.reason or "TP不足恢复暂停"
                            self._event(reason, steps=steps)
                            return TaskModuleResult("paused", reason, steps=steps)
                        resulting_kind = recovery.details.get("resulting_page_kind")
                        if resulting_kind not in self.ACTIVE_PAGES | self.STARTUP_CHAIN_PAGES:
                            reason = "TP恢复后重新开始育成，但未进入育成主画面"
                            self._event(
                                reason,
                                steps=steps,
                                resulting_page_kind=resulting_kind,
                            )
                            return TaskModuleResult("paused", reason, steps=steps)
                        if resulting_kind in self.ACTIVE_PAGES:
                            return self._completed(steps, tp_recovery_used=True)
                        if recovery_handler.last_page is None:
                            reason = "TP恢复后无法取得重新开始后的页面对象"
                            self._event(reason, steps=steps, resulting_page_kind=resulting_kind)
                            return TaskModuleResult("paused", reason, steps=steps)
                        page = recovery_handler.last_page
                        continue
                    if page.page_kind in self.ACTIVE_PAGES:
                        return self._completed(steps, tp_recovery_used=False)
                    if page.page_kind in self.STARTUP_CHAIN_PAGES:
                        continue
                    reason = f"点击育成開始后进入无法确认的页面：{page.page_kind}"
                    self._event(reason, steps=steps, page_kind=page.page_kind)
                    return TaskModuleResult("paused", reason, steps=steps)

                if page.page_kind == PageKind.INHERITANCE_FORMATION:
                    page = self._continue_inheritance(page, steps)
                    continue

                if page.page_kind in self.PREPARATION_STEP_PAGES:
                    self._checkpoint(f"training_prepare:continue:{page.page_kind}")
                    step_kind = page.page_kind
                    page = cast(PreparationStepPage, page).continue_with_current()
                    steps.append(f"continue_{step_kind}")
                    continue

                reason = f"训练准备遇到无法识别的页面：{page.page_kind}"
                self._event(reason, steps=steps)
                return TaskModuleResult("paused", reason, steps=steps)
        except PageActionError as exc:
            reason = str(exc) or "训练准备页面动作失败"
            self._event(reason, steps=steps)
            return TaskModuleResult("paused", reason, steps=steps)

        reason = f"训练准备超过安全步骤上限 {self.max_preparation_steps}"
        self._event(reason, steps=steps)
        return TaskModuleResult("paused", reason, steps=steps)
