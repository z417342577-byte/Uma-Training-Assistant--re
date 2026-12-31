from __future__ import annotations

from typing import Any, cast

from uma_assistant.domain.models import EndingSkillPreset, SkillPresetRule
from uma_assistant.engines.skills import SkillRule as EngineSkillRule, plan_ending_stage
from uma_assistant.workflows.page_contracts import (
    CompletionConfirmPage,
    DescriptionOmissionState,
    EndingSkillPage,
    PageActionError,
    PageKind,
    TaskPage,
)
from uma_assistant.workflows.task_module import TaskModuleResult, normalize_task_text


class EndingSkillHandler:
    """Handle ending-skill learning in simplified priority passes."""

    KIND_LABELS = {"purchase": "学习新技能", "upgrade": "进阶已有技能"}

    def __init__(
        self,
        preset: EndingSkillPreset | None,
        *,
        control=None,
        event_log=None,
    ) -> None:
        self.preset = preset
        self.control = control
        self.event_log = event_log

    def _checkpoint(self, name: str) -> None:
        if self.control is not None:
            self.control.checkpoint(name)

    def _event(self, message: str, **details: Any) -> None:
        if self.event_log is not None:
            self.event_log.write("task.ending_skill", message, **details)

    @staticmethod
    def _engine_rule(rule: SkillPresetRule, level: int, kind: str) -> EngineSkillRule:
        return EngineSkillRule(
            skill_id=str(rule.skill_id),
            priority=int(rule.priority or level),
            stage_level=level,
            kind=kind,
            upgrade_from_id=str(rule.upgrade_from_id or "").strip() or None,
            reserve_first=bool(rule.reserve_first),
        )

    @staticmethod
    def _description_omission_state(page: TaskPage) -> DescriptionOmissionState | None:
        if not hasattr(page, "description_omission"):
            return None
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
        page: EndingSkillPage,
        steps: list[str],
    ) -> tuple[EndingSkillPage | None, TaskModuleResult | None]:
        state = self._description_omission_state(page)
        if state is None or state is DescriptionOmissionState.ON:
            return page, None
        if state is DescriptionOmissionState.UNKNOWN:
            reason = "无法识别结局技能页的说明省略状态"
            self._event(reason, steps=steps)
            return None, TaskModuleResult("paused", reason, steps=steps)
        try:
            refreshed = cast(EndingSkillPage, page.enable_description_omission())
        except (AttributeError, PageActionError) as exc:
            reason = str(exc) or "开启结局技能说明省略失败"
            self._event(reason, steps=steps)
            return None, TaskModuleResult("paused", reason, steps=steps)
        refreshed_state = self._description_omission_state(refreshed)
        if (
            refreshed.page_kind != PageKind.SKILL_SELECTION
            or refreshed_state is not DescriptionOmissionState.ON
        ):
            reason = "开启结局技能说明省略后页面仍未稳定为 ON"
            self._event(
                reason,
                steps=steps,
                page_kind=refreshed.page_kind,
                description_omission=getattr(refreshed_state, "value", ""),
            )
            return None, TaskModuleResult("paused", reason, steps=steps)
        steps.append("enable_description_omission")
        self._event("已开启结局技能说明省略", steps=steps)
        return refreshed, None

    def run(self, initial_page: TaskPage) -> TaskModuleResult:
        rules = [
            rule
            for rule in (self.preset.rules if self.preset is not None else [])
            if rule.enabled and str(rule.skill_id or "").strip()
        ]
        if self.preset is None or not bool(self.preset.enabled) or not rules:
            return TaskModuleResult("not_required", "ending_skill_preset_not_configured")

        steps: list[str] = []
        learned_ids: list[str] = []
        upgraded_ids: list[str] = []
        levels_processed: list[int] = []
        try:
            if initial_page.page_kind == PageKind.SKILL_SELECTION:
                skill_page = cast(EndingSkillPage, initial_page)
            elif initial_page.page_kind == PageKind.COMPLETION_CONFIRM:
                self._checkpoint("ending_skill:open")
                skill_page = cast(CompletionConfirmPage, initial_page).open_ending_skills()
                steps.append("open_ending_skill_page")
            else:
                return TaskModuleResult("not_required", "ending_confirmation_page_not_present")

            if skill_page.page_kind != PageKind.SKILL_SELECTION:
                reason = "未进入结局技能学习页面"
                self._event(reason, steps=steps, page_kind=skill_page.page_kind)
                return TaskModuleResult("paused", reason, steps=steps)

            skill_page, omission_result = self._ensure_description_omission_on(
                skill_page,
                steps,
            )
            if omission_result is not None:
                return omission_result
            assert skill_page is not None

            for level in range(1, 5):
                level_rules = [
                    rule
                    for rule in rules
                    if max(1, min(4, int(rule.priority or 1))) == level
                ]
                if not level_rules:
                    continue
                levels_processed.append(level)

                for kind, result_ids in (("purchase", learned_ids), ("upgrade", upgraded_ids)):
                    kind_rules = [rule for rule in level_rules if rule.kind == kind]
                    if not kind_rules:
                        continue
                    points = skill_page.skill_points
                    if points is None:
                        reason = "技能页未提供技能点"
                        self._event(reason, steps=steps, level=level, kind=kind)
                        return TaskModuleResult("paused", reason, steps=steps)
                    plan = plan_ending_stage(
                        list(skill_page.offers),
                        [self._engine_rule(rule, level, kind) for rule in kind_rules],
                        int(points),
                        stage_level=level,
                        higher_priority_reserve=0,
                    )
                    selected_ids = [offer.skill_id for offer in plan.selected]
                    if not selected_ids:
                        continue
                    self._checkpoint(f"ending_skill:level:{level}:{kind}")
                    skill_page = skill_page.acquire(selected_ids)
                    steps.extend(f"select_skill_{skill_id}" for skill_id in selected_ids)
                    steps.append(f"acquire_level_{level}_{kind}")
                    result_ids.extend(selected_ids)
                    if skill_page.page_kind != PageKind.SKILL_SELECTION:
                        reason = f"第 {level} 级{self.KIND_LABELS[kind]}后未返回技能页"
                        self._event(reason, steps=steps, page_kind=skill_page.page_kind)
                        return TaskModuleResult("paused", reason, steps=steps)

            self._checkpoint("ending_skill:back")
            returned = skill_page.back_to_completion_confirm()
            steps.append("return_to_completion_confirm")
            if returned.page_kind != PageKind.COMPLETION_CONFIRM:
                reason = "返回后未处于育成完了確認页面"
                self._event(reason, steps=steps, page_kind=returned.page_kind)
                return TaskModuleResult("paused", reason, steps=steps)
        except PageActionError as exc:
            reason = str(exc) or "结局技能页面动作失败"
            self._event(reason, steps=steps)
            return TaskModuleResult(
                "paused",
                reason,
                steps=steps,
                details={
                    "levels_processed": levels_processed,
                    "learned_skill_ids": learned_ids,
                    "upgraded_skill_ids": upgraded_ids,
                },
            )

        self._event(
            "结局技能学习完成",
            steps=steps,
            learned_skill_ids=learned_ids,
            upgraded_skill_ids=upgraded_ids,
        )
        return TaskModuleResult(
            "completed",
            "ending_skills_completed",
            steps=steps,
            details={
                "levels_processed": levels_processed,
                "learned_skill_ids": learned_ids,
                "upgraded_skill_ids": upgraded_ids,
                "returned_to_completion_confirm": True,
            },
        )
