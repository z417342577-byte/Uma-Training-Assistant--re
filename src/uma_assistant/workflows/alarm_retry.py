from __future__ import annotations

from typing import Any, cast

from uma_assistant.domain.models import AlarmSkillPreset
from uma_assistant.engines.skills import plan_retry_purchases
from uma_assistant.workflows.page_contracts import (
    AlarmDialogPage,
    AlarmFailurePage,
    DescriptionOmissionState,
    PageActionError,
    PageKind,
    SkillSelectionPage,
    TaskPage,
)
from uma_assistant.workflows.task_module import TaskModuleResult, normalize_task_text


class AlarmRetryHandler:
    """Run one alarm-retry subflow with a single skill scan and batch purchase."""

    FIRST_PLACE_PAGES = {
        PageKind.ALARM_REMATCH_FIRST,
        PageKind.TRAINING_ACTIVE,
        PageKind.TRAINING_MAIN,
        PageKind.TRAINING_OBSERVING,
    }

    def __init__(
        self,
        preset: AlarmSkillPreset | None,
        *,
        max_alarm_per_run: int = 5,
        alarms_used: int = 0,
        control=None,
        event_log=None,
    ) -> None:
        self.preset = preset
        self.max_alarm_per_run = max(0, int(max_alarm_per_run))
        self.alarms_used = max(0, int(alarms_used))
        self.control = control
        self.event_log = event_log

    def _checkpoint(self, name: str) -> None:
        if self.control is not None:
            self.control.checkpoint(name)

    def _event(
        self,
        message: str,
        *,
        event_name: str = "",
        **details: Any,
    ) -> None:
        if self.event_log is not None:
            kind = (
                f"task.alarm_retry.{event_name}"
                if event_name
                else "task.alarm_retry"
            )
            self.event_log.write(kind, message, **details)

    @staticmethod
    def _description_omission_state(page: SkillSelectionPage) -> DescriptionOmissionState:
        raw = getattr(page, "description_omission", DescriptionOmissionState.UNKNOWN)
        if isinstance(raw, DescriptionOmissionState):
            return raw
        normalized = normalize_task_text(raw)
        if normalized in {"on", "true", "1", "説明省略on", "有効"}:
            return DescriptionOmissionState.ON
        if normalized in {"off", "false", "0", "説明省略off", "無効"}:
            return DescriptionOmissionState.OFF
        return DescriptionOmissionState.UNKNOWN

    def _ensure_description_omission_on(
        self,
        skill_page: SkillSelectionPage,
        steps: list[str],
    ) -> tuple[SkillSelectionPage | None, TaskModuleResult | None]:
        state = self._description_omission_state(skill_page)
        if state is DescriptionOmissionState.ON:
            self._event(
                "说明省略已经是 ON，不重复点击",
                event_name="description_omission_already_on",
                steps=steps,
            )
            return skill_page, None
        if state is DescriptionOmissionState.UNKNOWN:
            reason = "无法识别说明省略开关状态"
            self._event(
                reason,
                event_name="description_omission_failed",
                failure_reason="state_unknown",
                steps=steps,
            )
            return None, TaskModuleResult("paused", reason, steps=steps)

        self._checkpoint("alarm_retry:enable_description_omission")
        steps.append("enable_description_omission")
        try:
            refreshed = skill_page.enable_description_omission()
        except (AttributeError, PageActionError) as exc:
            reason = str(exc) or "开启说明省略失败"
            self._event(
                reason,
                event_name="description_omission_failed",
                failure_reason="toggle_action_failed",
                steps=steps,
            )
            return None, TaskModuleResult("paused", reason, steps=steps)

        if refreshed is None:
            reason = "点击说明省略开关后未返回稳定技能页面"
            self._event(
                reason,
                event_name="description_omission_failed",
                failure_reason="missing_refreshed_page",
                steps=steps,
            )
            return None, TaskModuleResult("paused", reason, steps=steps)
        refreshed_page = cast(SkillSelectionPage, refreshed)
        refreshed_state = self._description_omission_state(refreshed_page)
        if (
            refreshed_page.page_kind != PageKind.SKILL_SELECTION
            or refreshed_state is not DescriptionOmissionState.ON
        ):
            reason = "点击说明省略开关后页面仍未变为 ON"
            self._event(
                reason,
                event_name="description_omission_failed",
                failure_reason="not_on_after_toggle",
                page_kind=refreshed_page.page_kind,
                description_omission=refreshed_state.value,
                steps=steps,
            )
            return None, TaskModuleResult("paused", reason, steps=steps)

        self._event(
            "已开启说明省略并确认页面稳定",
            event_name="description_omission_toggled",
            description_omission=refreshed_state.value,
            steps=steps,
        )
        return refreshed_page, None

    def _preset_priority_levels(self) -> dict[str, int]:
        if self.preset is None or not bool(getattr(self.preset, "enabled", False)):
            return {}
        return {
            str(rule.skill_id): max(1, min(4, int(rule.priority or 1)))
            for rule in self.preset.rules
            if rule.enabled and str(rule.skill_id or "").strip()
        }

    def _continue_without_rematch(
        self,
        page: TaskPage,
        steps: list[str],
        learned_ids: list[str],
        *,
        decision_reason: str,
        message: str,
    ) -> TaskModuleResult:
        details = {
            "alarms_used": self.alarms_used,
            "learned_skill_ids": learned_ids,
            "continued_without_rematch": True,
            "continue_reason": decision_reason,
        }
        self._event(
            message,
            event_name="continue_without_rematch",
            steps=steps,
            max_alarm_per_run=self.max_alarm_per_run,
            **details,
        )
        self._checkpoint("alarm_retry:continue_without_rematch")
        try:
            current = page
            if current.page_kind == PageKind.ALARM_DIALOG:
                steps.append("cancel_alarm_dialog")
                current = cast(AlarmDialogPage, current).cancel()
                if current.page_kind != PageKind.ALARM_FAILURE:
                    steps.append("auto_resumed_after_alarm_dialog_cancel")
                    details["resulting_page_kind"] = current.page_kind
                    self._event(
                        "取消闹钟确认框后页面已自动推进",
                        event_name="continue_without_rematch_completed",
                        steps=steps,
                        **details,
                    )
                    return TaskModuleResult(
                        "completed",
                        f"{decision_reason}_continue_without_rematch",
                        steps=steps,
                        details=details,
                    )
            if current.page_kind != PageKind.ALARM_FAILURE:
                details["resulting_page_kind"] = current.page_kind
                steps.append("already_progressed_without_rematch")
                return TaskModuleResult(
                    "completed",
                    f"{decision_reason}_continue_without_rematch",
                    steps=steps,
                    details=details,
                )
            current = cast(AlarmFailurePage, current).continue_without_rematch()
            steps.append("continue_without_rematch")
            details["resulting_page_kind"] = current.page_kind
            self._event(
                "已点击次へ继续比赛流程，等待局内 Auto 自动恢复",
                event_name="continue_without_rematch_completed",
                steps=steps,
                **details,
            )
            return TaskModuleResult(
                "completed",
                f"{decision_reason}_continue_without_rematch",
                steps=steps,
                details=details,
            )
        except (AttributeError, PageActionError) as exc:
            reason = str(exc) or "达到闹钟上限后无法继续比赛流程"
            self._event(
                reason,
                event_name="continue_without_rematch_failed",
                steps=steps,
                **details,
            )
            return TaskModuleResult("paused", reason, steps=steps, details=details)

    def run(self, initial_page: TaskPage) -> TaskModuleResult:
        steps: list[str] = []
        learned_ids: list[str] = []
        attempts = 0

        try:
            initial_kind = initial_page.page_kind
            skill_page_override: SkillSelectionPage | None = None
            dialog: AlarmDialogPage | None = None
            if initial_kind in self.FIRST_PLACE_PAGES:
                return TaskModuleResult("not_required", "rematch_not_needed_first_place")
            if initial_kind == PageKind.SKILL_SELECTION:
                skill_page_override = cast(SkillSelectionPage, initial_page)
            if initial_kind not in {
                PageKind.ALARM_FAILURE,
                PageKind.ALARM_DIALOG,
                PageKind.SKILL_SELECTION,
            }:
                return TaskModuleResult("not_required", "alarm_failure_page_not_present")
            if skill_page_override is None and (
                self.max_alarm_per_run <= 0 or self.alarms_used >= self.max_alarm_per_run
            ):
                decision_reason = (
                    "alarm_retry_disabled"
                    if self.max_alarm_per_run <= 0
                    else "alarm_limit_reached"
                )
                message = (
                    "任务未允许使用闹钟，改为继续比赛流程"
                    if self.max_alarm_per_run <= 0
                    else "单场闹钟次数已达到上限，改为继续比赛流程"
                )
                return self._continue_without_rematch(
                    initial_page,
                    steps,
                    learned_ids,
                    decision_reason=decision_reason,
                    message=message,
                )

            if initial_kind == PageKind.ALARM_FAILURE:
                self._checkpoint("alarm_retry:open_dialog")
                opened_dialog = cast(AlarmFailurePage, initial_page).open_alarm_dialog()
                steps.append("open_alarm_dialog")
                if opened_dialog.page_kind != PageKind.ALARM_DIALOG:
                    reason = (
                        "打开闹钟确认框后未进入 ALARM_DIALOG："
                        f"{opened_dialog.page_kind or 'unknown'}"
                    )
                    self._event(reason, steps=steps, page_kind=opened_dialog.page_kind)
                    return TaskModuleResult("paused", reason, steps=steps)
                dialog = cast(AlarmDialogPage, opened_dialog)
            elif initial_kind == PageKind.ALARM_DIALOG:
                dialog = cast(AlarmDialogPage, initial_page)

            while True:
                priority_levels = self._preset_priority_levels()
                if priority_levels:
                    if skill_page_override is not None:
                        skill_page = skill_page_override
                        skill_page_override = None
                        steps.append("resume_skill_page")
                    else:
                        if dialog is None:
                            reason = "恢复技能页时缺少闹钟确认框上下文"
                            self._event(reason, steps=steps)
                            return TaskModuleResult("paused", reason, steps=steps)
                        self._checkpoint("alarm_retry:open_skill_page")
                        skill_page = dialog.open_skill_page()
                        steps.append("open_skill_page")
                    if skill_page.page_kind != PageKind.SKILL_SELECTION:
                        reason = "未进入技能学习页面"
                        self._event(reason, steps=steps, page_kind=skill_page.page_kind)
                        return TaskModuleResult("paused", reason, steps=steps)
                    skill_page, omission_result = self._ensure_description_omission_on(
                        skill_page,
                        steps,
                    )
                    if omission_result is not None:
                        return omission_result
                    assert skill_page is not None
                    set_target_ids = getattr(
                        skill_page,
                        "set_target_skill_ids",
                        None,
                    )
                    if callable(set_target_ids):
                        set_target_ids(sorted(priority_levels))
                    points = skill_page.skill_points
                    if points is None:
                        reason = "技能页未提供技能点"
                        self._event(reason, steps=steps)
                        return TaskModuleResult("paused", reason, steps=steps)
                    plan = plan_retry_purchases(
                        list(skill_page.offers),
                        priority_levels,
                        int(points),
                        prefer_hints=(5, 4),
                    )
                    selected_ids = [offer.skill_id for offer in plan.selected]
                    if selected_ids:
                        self._checkpoint("alarm_retry:learn_skills")
                        acquire_with_report = getattr(skill_page, "acquire_with_report", None)
                        skipped: dict[str, str] = {}
                        if callable(acquire_with_report):
                            returned_page, report = acquire_with_report(
                                selected_ids,
                                start_from_current=True,
                            )
                            actual_selected_ids = list(report.selected_ids)
                            skipped = dict(report.skipped)
                        else:
                            returned_page = skill_page.acquire(selected_ids)
                            actual_selected_ids = list(selected_ids)
                        steps.extend(
                            f"select_skill_{skill_id}"
                            for skill_id in actual_selected_ids
                        )
                        steps.append("acquire_skill_batch")
                        learned_ids.extend(actual_selected_ids)
                        if skipped:
                            self._event(
                                "部分闹钟技能未出现或当前不可学习，已跳过",
                                event_name="skills_skipped",
                                steps=steps,
                                skipped_skill_ids=sorted(skipped),
                                skipped_reasons=skipped,
                            )
                        if returned_page.page_kind == PageKind.SKILL_SELECTION:
                            self._checkpoint("alarm_retry:leave_skill_page")
                            dialog = cast(
                                SkillSelectionPage,
                                returned_page,
                            ).leave_without_learning()
                            steps.append("leave_skill_page_after_learning")
                        else:
                            dialog = returned_page
                        if dialog.page_kind != PageKind.ALARM_DIALOG:
                            reason = "技能学习完成后未返回闹钟确认框"
                            self._event(reason, steps=steps, page_kind=dialog.page_kind)
                            return TaskModuleResult(
                                "paused",
                                reason,
                                steps=steps,
                                details={
                                    "alarms_used": self.alarms_used,
                                    "learned_skill_ids": learned_ids,
                                },
                            )
                    else:
                        # Availability of inherited white-factor and support-card
                        # skills varies between runs. No visible purchasable match
                        # is a normal outcome, not a task failure: leave the skill
                        # page and continue the alarm rematch.
                        configured_policy = str(
                            getattr(self.preset, "no_match_policy", "continue_retry")
                            or "continue_retry"
                        )
                        self._event(
                            "没有可学习技能，跳过技能页并继续闹钟重赛",
                            configured_no_match_policy=configured_policy,
                            skill_points=int(points),
                            step=len(steps),
                        )
                        self._checkpoint("alarm_retry:leave_skill_page")
                        dialog = skill_page.leave_without_learning()
                        steps.append("leave_skill_page_without_learning")
                        if dialog.page_kind != PageKind.ALARM_DIALOG:
                            reason = "离开技能页后未返回闹钟确认框"
                            self._event(reason, steps=steps, page_kind=dialog.page_kind)
                            return TaskModuleResult("paused", reason, steps=steps)

                if dialog is None:
                    reason = "闹钟技能处理完成但缺少闹钟确认框上下文"
                    self._event(reason, steps=steps)
                    return TaskModuleResult("paused", reason, steps=steps)
                if self.alarms_used >= self.max_alarm_per_run:
                    return self._continue_without_rematch(
                        dialog,
                        steps,
                        learned_ids,
                        decision_reason="alarm_limit_reached",
                        message="单场闹钟次数已达到上限，改为继续比赛流程",
                    )

                self._checkpoint("alarm_retry:rematch")
                if dialog is None or dialog.page_kind != PageKind.ALARM_DIALOG:
                    actual_kind = getattr(dialog, "page_kind", "unknown")
                    reason = f"执行闹钟重赛前页面不是 ALARM_DIALOG：{actual_kind}"
                    self._event(reason, steps=steps, page_kind=dialog.page_kind)
                    return TaskModuleResult("paused", reason, steps=steps)
                result_page = dialog.rematch()
                steps.append("click_alarm_rematch")
                self.alarms_used += 1
                attempts += 1

                if result_page.page_kind in self.FIRST_PLACE_PAGES:
                    self._event(
                        "闹钟重赛获得一位，游戏 Auto 自动恢复",
                        alarms_used=self.alarms_used,
                        learned_skill_ids=learned_ids,
                    )
                    return TaskModuleResult(
                        "completed",
                        "rematch_first_place",
                        steps=steps,
                        details={
                            "alarms_used": self.alarms_used,
                            "attempts": attempts,
                            "learned_skill_ids": learned_ids,
                        },
                    )
                if result_page.page_kind != PageKind.ALARM_FAILURE:
                    reason = "点击重赛后无法确认比赛结果"
                    self._event(reason, steps=steps, page_kind=result_page.page_kind)
                    return TaskModuleResult(
                        "paused",
                        reason,
                        steps=steps,
                        details={
                            "alarms_used": self.alarms_used,
                            "learned_skill_ids": learned_ids,
                        },
                    )
                if self.alarms_used >= self.max_alarm_per_run:
                    return self._continue_without_rematch(
                        result_page,
                        steps,
                        learned_ids,
                        decision_reason="alarm_limit_reached",
                        message="重赛未获得一位且已达到单场最大闹钟次数，改为继续比赛流程",
                    )
                self._checkpoint("alarm_retry:reopen_dialog")
                reopened_dialog = cast(AlarmFailurePage, result_page).open_alarm_dialog()
                steps.append("open_alarm_dialog_again")
                if reopened_dialog.page_kind != PageKind.ALARM_DIALOG:
                    reason = (
                        "再次打开闹钟确认框后未进入 ALARM_DIALOG："
                        f"{reopened_dialog.page_kind or 'unknown'}"
                    )
                    self._event(reason, steps=steps, page_kind=reopened_dialog.page_kind)
                    return TaskModuleResult(
                        "paused",
                        reason,
                        steps=steps,
                        details={
                            "alarms_used": self.alarms_used,
                            "learned_skill_ids": learned_ids,
                        },
                    )
                dialog = cast(AlarmDialogPage, reopened_dialog)
        except PageActionError as exc:
            reason = str(exc) or "闹钟重赛页面动作失败"
            self._event(reason, steps=steps)
            return TaskModuleResult(
                "paused",
                reason,
                steps=steps,
                details={
                    "alarms_used": self.alarms_used,
                    "learned_skill_ids": learned_ids,
                },
            )
