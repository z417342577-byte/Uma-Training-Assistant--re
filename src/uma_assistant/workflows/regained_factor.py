from __future__ import annotations

from typing import Any, cast

from uma_assistant.domain.enums import FactorType
from uma_assistant.domain.models import InheritanceFactorPreset
from uma_assistant.engines.factors import (
    FactorTarget,
    StarRequirement,
    select_best_factor_candidate,
)
from uma_assistant.workflows.page_contracts import (
    PageActionError,
    PageKind,
    RegainedFactorPage,
    TaskPage,
)
from uma_assistant.workflows.task_module import TaskModuleResult


class RegainedFactorHandler:
    """Select the best regained-factor candidate using the active preset."""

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

    def _checkpoint(self, name: str) -> None:
        if self.control is not None:
            self.control.checkpoint(name)

    def _event(self, message: str, **details: Any) -> None:
        if self.event_log is not None:
            self.event_log.write("task.regained_factor", message, **details)

    def _targets(self) -> list[FactorTarget]:
        if self.preset is None or not self.preset.enabled:
            return []
        return [
            FactorTarget(
                factor_id=str(target.factor_id),
                name=str(target.display_name_snapshot or target.factor_id),
                priority=int(target.priority),
                factor_type=FactorType.WHITE,
                min_count=int(target.min_count),
                min_level=int(target.min_level),
            )
            for target in self.preset.targets
            if target.enabled and str(target.factor_id or "").strip()
        ]

    def _star_requirements(self) -> list[StarRequirement]:
        if self.preset is None or not self.preset.enabled:
            return []
        return [
            StarRequirement(
                factor_type=requirement.factor_type,
                min_stars=int(requirement.min_stars),
                factor_id=str(requirement.factor_id or "").strip() or None,
            )
            for requirement in self.preset.star_requirements
        ]

    def run(self, initial_page: TaskPage) -> TaskModuleResult:
        if initial_page.page_kind != PageKind.REGAINED_FACTOR_SELECTION:
            return TaskModuleResult("not_required", "regained_factor_page_not_present")

        page = cast(RegainedFactorPage, initial_page)
        steps: list[str] = []
        try:
            self._checkpoint("regained_factor:scan")
            candidates = list(page.scan_candidates())
            steps.append("scan_candidates")
        except PageActionError as exc:
            reason = str(exc) or "扫描再获得因子候选组失败"
            self._event(reason, steps=steps)
            return TaskModuleResult("paused", reason, steps=steps)

        if not candidates:
            reason = "未扫描到可选择的再获得因子候选组"
            self._event(reason, steps=steps)
            return TaskModuleResult("paused", reason, steps=steps)

        targets = self._targets()
        star_requirements = self._star_requirements()
        best, meets_target = select_best_factor_candidate(
            candidates,
            targets,
            star_requirements=star_requirements,
        )
        if best is None:
            reason = "没有满足硬性星级或颜色因子规则的候选组"
            self._event(reason, steps=steps, candidate_count=len(candidates))
            return TaskModuleResult(
                "paused",
                reason,
                steps=steps,
                details={"candidate_count": len(candidates)},
            )

        completion_mode = (
            str(self.preset.completion_mode or "closest")
            if self.preset is not None and self.preset.enabled
            else "closest"
        )
        if completion_mode == "exact" and not meets_target:
            reason = "最佳候选组仍未完全满足目标，且完成策略要求必须完全满足"
            self._event(
                reason,
                steps=steps,
                candidate_id=best.candidate_id,
                misses=list(best.misses),
            )
            return TaskModuleResult(
                "paused",
                reason,
                steps=steps,
                details={
                    "candidate_id": best.candidate_id,
                    "factor_meets_target": False,
                    "misses": list(best.misses),
                },
            )

        try:
            self._checkpoint("regained_factor:select")
            next_page = page.select_candidate(best.candidate_id)
            steps.append(f"select_candidate_{best.candidate_id}")
        except PageActionError as exc:
            reason = str(exc) or "选择再获得因子候选组失败"
            self._event(reason, steps=steps, candidate_id=best.candidate_id)
            return TaskModuleResult("paused", reason, steps=steps)

        details = {
            "candidate_id": best.candidate_id,
            "factor_meets_target": bool(meets_target),
            "eligible": bool(best.eligible),
            "misses": list(best.misses),
            "completion_mode": completion_mode,
            "next_page_kind": next_page.page_kind,
        }
        self._event("再获得因子候选组选择完成", steps=steps, **details)
        return TaskModuleResult(
            "completed",
            "regained_factor_selected",
            steps=steps,
            details=details,
        )
