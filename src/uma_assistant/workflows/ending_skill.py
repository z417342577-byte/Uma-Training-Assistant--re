from __future__ import annotations

from dataclasses import replace
from typing import Any, cast

from uma_assistant.domain.models import EndingSkillPreset, SkillPresetRule
from uma_assistant.engines.skills import SkillRule as EngineSkillRule, plan_ending_stage
from uma_assistant.workflows.page_contracts import (
    CompletionConfirmPage,
    DescriptionOmissionState,
    EndingSkillPage,
    PageActionError,
    PageKind,
    SkillSetAcquireConfirmPage,
    SkillSetSelectionPage,
    TaskPage,
)
from uma_assistant.workflows.task_module import TaskModuleResult, normalize_task_text


class EndingSkillHandler:
    """Handle ending-skill learning in simplified priority passes."""

    KIND_LABELS = {"purchase": "学习新技能", "upgrade": "进阶已有技能"}
    SECOND_SCAN_MIN_POINTS = 50
    MAX_PLAN_BATCHES = 8

    def __init__(
        self,
        preset: EndingSkillPreset | None,
        *,
        control=None,
        event_log=None,
        legacy_learning_enabled: bool = False,
        preset_group_enabled: bool = False,
        preset_group_slot: int = 1,
    ) -> None:
        self.preset = preset
        self.control = control
        self.event_log = event_log
        # The previous full-list scanning and purchasing workflow is disabled
        # in production while the preset-group learning flow is being rebuilt.
        self.legacy_learning_enabled = bool(legacy_learning_enabled)
        self.preset_group_enabled = bool(preset_group_enabled)
        self.preset_group_slot = int(preset_group_slot)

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

    def _plan_all_stages(
        self,
        offers,
        rules: list[SkillPresetRule],
        available_points: int,
        *,
        completed_ids: set[str] | None = None,
    ) -> tuple[list[str], list[str], int, dict[str, str]]:
        """Plan all priority levels in one simulation, splitting purchases and upgrades."""

        completed = {str(skill_id) for skill_id in (completed_ids or set())}
        simulated = [
            replace(offer, selected=bool(offer.selected or offer.skill_id in completed))
            for offer in offers
        ]
        remaining = int(available_points)
        purchase_ids: list[str] = []
        upgrade_ids: list[str] = []
        skipped_reasons: dict[str, str] = {}
        for level in range(1, 5):
            level_rules = [
                rule
                for rule in rules
                if max(1, min(4, int(rule.priority or 1))) == level
            ]
            if not level_rules:
                continue
            for kind, bucket in (("purchase", purchase_ids), ("upgrade", upgrade_ids)):
                kind_rules = [rule for rule in level_rules if rule.kind == kind]
                if not kind_rules:
                    continue
                plan = plan_ending_stage(
                    list(simulated),
                    [self._engine_rule(rule, level, kind) for rule in kind_rules],
                    remaining,
                    stage_level=level,
                    higher_priority_reserve=0,
                )
                planned_ids = [offer.skill_id for offer in plan.selected]
                for rule in kind_rules:
                    reason = plan.skipped_reason.get(rule.skill_id)
                    if reason:
                        skipped_reasons[rule.skill_id] = reason
                if not planned_ids:
                    continue
                planned_set = set(planned_ids)
                for offer in simulated:
                    if offer.skill_id in planned_set:
                        offer.selected = True
                remaining = int(plan.remaining_points)
                for skill_id in planned_ids:
                    if skill_id not in bucket:
                        bucket.append(skill_id)
        return purchase_ids, upgrade_ids, remaining, skipped_reasons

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

    def _run_preset_group(
        self,
        initial_page: TaskPage,
        steps: list[str],
    ) -> TaskModuleResult:
        slot = int(self.preset_group_slot)
        if not 1 <= slot <= 10:
            reason = "结局技能预设组栏位必须在 1～10 之间"
            self._event(reason, steps=steps, preset_group=slot)
            return TaskModuleResult("paused", reason, steps=steps)

        try:
            page = initial_page
            if page.page_kind == PageKind.COMPLETION_CONFIRM:
                self._checkpoint("ending_skill:open")
                page = cast(CompletionConfirmPage, page).open_ending_skills()
                steps.append("open_ending_skill_page")

            if page.page_kind == PageKind.SKILL_SET_SELECTION:
                selection = cast(SkillSetSelectionPage, page)
            elif page.page_kind == PageKind.SKILL_SET_ACQUIRE_CONFIRM:
                confirm = cast(SkillSetAcquireConfirmPage, page)
                selection = None
            elif page.page_kind == PageKind.SKILL_SELECTION:
                skill_page = cast(EndingSkillPage, page)
                selection = skill_page.open_skill_set_selection()
                steps.append("open_skill_set_selection")
                if selection.page_kind != PageKind.SKILL_SET_SELECTION:
                    raise PageActionError("未进入结局技能预设组选择弹窗")
                confirm = selection.acquire_preset_group(slot)
                steps.append(f"select_skill_set_group_{slot}")
                if confirm.page_kind != PageKind.SKILL_SET_ACQUIRE_CONFIRM:
                    raise PageActionError("点击一括獲得后未进入一括獲得確認弹窗")
            else:
                return TaskModuleResult(
                    "not_required",
                    "ending_confirmation_page_not_present",
                )

            if page.page_kind == PageKind.SKILL_SET_SELECTION:
                confirm = selection.acquire_preset_group(slot)
                steps.append(f"select_skill_set_group_{slot}")
                if confirm.page_kind != PageKind.SKILL_SET_ACQUIRE_CONFIRM:
                    raise PageActionError("点击一括獲得后未进入一括獲得確認弹窗")

            returned = confirm.confirm_acquire()
            steps.append("confirm_skill_set_acquire")
            if returned.page_kind != PageKind.SKILL_SELECTION:
                raise PageActionError("预设组一键学习完成后未返回结局技能页")

            self._checkpoint("ending_skill:back")
            returned_completion = cast(
                EndingSkillPage,
                returned,
            ).back_to_completion_confirm()
            steps.append("return_to_completion_confirm")
            if returned_completion.page_kind != PageKind.COMPLETION_CONFIRM:
                raise PageActionError("返回后未处于育成完了確認页面")
        except PageActionError as exc:
            reason = str(exc) or "结局技能预设组一键学习失败"
            self._event(reason, steps=steps, preset_group=slot)
            return TaskModuleResult(
                "paused",
                reason,
                steps=steps,
                details={"preset_group": slot},
            )

        self._event(
            "结局技能预设组一键学习完成",
            steps=steps,
            preset_group=slot,
            returned_to_completion_confirm=True,
        )
        return TaskModuleResult(
            "completed",
            "ending_skill_preset_group_completed",
            steps=steps,
            details={
                "preset_group": slot,
                "preset_group_acquired": True,
                "returned_to_completion_confirm": True,
            },
        )

    def _run_entry_only(
        self,
        initial_page: TaskPage,
        steps: list[str],
    ) -> TaskModuleResult:
        """Enter the ending-skill page without running legacy learning."""

        try:
            if initial_page.page_kind == PageKind.SKILL_SELECTION:
                skill_page = cast(EndingSkillPage, initial_page)
            elif initial_page.page_kind == PageKind.COMPLETION_CONFIRM:
                self._checkpoint("ending_skill:open")
                skill_page = cast(
                    CompletionConfirmPage,
                    initial_page,
                ).open_ending_skills()
                steps.append("open_ending_skill_page")
            else:
                return TaskModuleResult(
                    "not_required",
                    "ending_confirmation_page_not_present",
                )

            if skill_page.page_kind != PageKind.SKILL_SELECTION:
                reason = "未进入结局技能学习页面"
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
            return TaskModuleResult("paused", reason, steps=steps)

        self._event(
            "结局技能旧学习流程已下线，仅进入并返回学习页面",
            steps=steps,
            legacy_learning_enabled=False,
        )
        return TaskModuleResult(
            "completed",
            "ending_skill_page_entry_only",
            steps=steps,
            details={
                "legacy_learning_disabled": True,
                "entered_skill_page": True,
                "returned_to_completion_confirm": True,
                "levels_processed": [],
                "learned_skill_ids": [],
                "upgraded_skill_ids": [],
                "skipped_skill_ids": [],
                "skipped_reasons": {},
            },
        )

    def run(self, initial_page: TaskPage) -> TaskModuleResult:
        steps: list[str] = []
        if self.preset_group_enabled:
            return self._run_preset_group(initial_page, steps)
        rules = [
            rule
            for rule in (self.preset.rules if self.preset is not None else [])
            if rule.enabled and str(rule.skill_id or "").strip()
        ]
        if self.preset is None or not bool(self.preset.enabled) or not rules:
            return TaskModuleResult("not_required", "ending_skill_preset_not_configured")

        if not self.legacy_learning_enabled:
            return self._run_entry_only(initial_page, steps)
        learned_ids: list[str] = []
        upgraded_ids: list[str] = []
        levels_processed: list[int] = []
        skipped_reasons: dict[str, str] = {}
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

            target_skill_ids = {str(rule.skill_id) for rule in rules}
            target_skill_ids.update(
                str(rule.upgrade_from_id).strip()
                for rule in rules
                if rule.kind == "upgrade" and str(rule.upgrade_from_id or "").strip()
            )
            set_target_ids = getattr(skill_page, "set_target_skill_ids", None)
            if callable(set_target_ids):
                set_target_ids(sorted(target_skill_ids))

            for level in range(1, 5):
                if any(
                    max(1, min(4, int(rule.priority or 1))) == level
                    for rule in rules
                ):
                    levels_processed.append(level)

            points = skill_page.skill_points
            if points is None:
                reason = "技能页未提供技能点"
                self._event(reason, steps=steps)
                return TaskModuleResult("paused", reason, steps=steps)

            wheel_path_active = False
            scan_wheel_catalog = getattr(skill_page, "scan_skill_catalog_wheel", None)
            cached_acquire_probe = getattr(skill_page, "acquire_with_report_cached", None)
            if callable(scan_wheel_catalog) and callable(cached_acquire_probe):
                try:
                    wheel_catalog = scan_wheel_catalog()
                    initial_offers = list(wheel_catalog.offers)
                    wheel_path_active = True
                    self._event(
                        "结局技能已启用列表滚动目录缓存",
                        steps=list(steps),
                        page_count=len(getattr(wheel_catalog, "pages", ())),
                        offer_count=len(initial_offers),
                    )
                except Exception as exc:
                    disable_wheel = getattr(skill_page, "disable_wheel_cache", None)
                    if callable(disable_wheel):
                        disable_wheel()
                    self._event(
                        "结局技能列表滚动扫描失败，已保留现场并暂停",
                        steps=list(steps),
                        error=str(exc) or type(exc).__name__,
                        error_type=type(exc).__name__,
                    )
                    return TaskModuleResult(
                        "paused",
                        f"结局技能列表滚动扫描失败：{exc}",
                        steps=steps,
                        details={
                            "error": str(exc) or type(exc).__name__,
                            "error_type": type(exc).__name__,
                        },
                    )
            else:
                initial_offers = list(skill_page.offers)
            known_offers = initial_offers
            purchase_ids, upgrade_ids, remaining_points, _plan_skipped = self._plan_all_stages(
                initial_offers,
                rules,
                int(points),
            )
            rescan_offers = getattr(skill_page, "rescan_offers", None)
            if (
                not wheel_path_active
                and remaining_points >= self.SECOND_SCAN_MIN_POINTS
                and callable(rescan_offers)
            ):
                first_planned = set(purchase_ids) | set(upgrade_ids)
                rescanned_offers = list(rescan_offers())
                purchase_ids, upgrade_ids, rescanned_remaining, _rescanned_skipped = self._plan_all_stages(
                    rescanned_offers,
                    rules,
                    int(points),
                )
                rescanned_planned = set(purchase_ids) | set(upgrade_ids)
                self._event(
                    "剩余技能点较多，已反向复查技能列表",
                    steps=list(steps),
                    available_points=int(points),
                    first_offer_count=len(initial_offers),
                    rescanned_offer_count=len(rescanned_offers),
                    first_remaining_points=int(remaining_points),
                    remaining_points=int(rescanned_remaining),
                    added_skill_ids=sorted(rescanned_planned - first_planned),
                    removed_skill_ids=sorted(first_planned - rescanned_planned),
                )
                remaining_points = rescanned_remaining
                known_offers = rescanned_offers
            terminal_skipped_ids: set[str] = set()
            transient_skipped_ids: set[str] = set()
            recovery_retried_ids: set[str] = set()
            button_revalidated_ids: set[str] = set()

            def recover_newly_visible_targets(offers) -> list[str]:
                by_id = {str(offer.skill_id): offer for offer in offers}
                recovered: list[str] = []
                for skill_id in sorted(transient_skipped_ids & terminal_skipped_ids):
                    if skill_id in recovery_retried_ids:
                        continue
                    offer = by_id.get(skill_id)
                    if (
                        offer is None
                        or offer.owned
                        or not offer.available
                        or offer.select_enabled is False
                    ):
                        continue
                    terminal_skipped_ids.discard(skill_id)
                    recovery_retried_ids.add(skill_id)
                    recovered.append(skill_id)
                if recovered:
                    self._event(
                        "此前未找到的结局技能已重新出现，将再次尝试",
                        steps=list(steps),
                        skill_ids=recovered,
                        offer_count=len(offers),
                    )
                return recovered

            def run_batch(batch_ids: list[str], label: str):
                nonlocal skill_page, terminal_skipped_ids
                if not batch_ids:
                    return []
                self._checkpoint(f"ending_skill:{label}")
                acquire_with_report = getattr(skill_page, "acquire_with_report", None)
                batch_skipped: dict[str, str] = {}
                acquire_cached = getattr(skill_page, "acquire_with_report_cached", None)
                used_cached = False
                if (
                    wheel_path_active
                    and callable(acquire_cached)
                ):
                    try:
                        returned_page, report = acquire_cached(
                            batch_ids,
                            start_from_current=True,
                        )
                        used_cached = True
                    except Exception as exc:
                        disable_wheel = getattr(skill_page, "disable_wheel_cache", None)
                        if callable(disable_wheel):
                            disable_wheel()
                        self._event(
                            "结局技能缓存购买失败，已保留现场并暂停",
                            steps=list(steps),
                            batch=label,
                            requested_ids=list(batch_ids),
                            error=str(exc) or type(exc).__name__,
                            error_type=type(exc).__name__,
                        )
                        raise PageActionError(
                            f"结局技能缓存购买失败：{exc}"
                        ) from exc
                if not used_cached:
                    if callable(acquire_with_report):
                        returned_page, report = acquire_with_report(
                            batch_ids,
                            start_from_current=True,
                        )
                    else:
                        returned_page = skill_page.acquire(batch_ids)
                        report = None
                if report is not None:
                    actual_ids = list(getattr(report, "selected_ids", ()))
                    batch_skipped = dict(getattr(report, "skipped", {}) or {})
                else:
                    actual_ids = list(batch_ids)
                skill_page = returned_page
                steps.extend(f"select_skill_{skill_id}" for skill_id in actual_ids)
                steps.append(label)
                if batch_skipped:
                    skipped_reasons.update(batch_skipped)
                    terminal_skipped_ids.update(batch_skipped)
                    transient_skipped_ids.update(
                        skill_id
                        for skill_id, reason in batch_skipped.items()
                        if reason in {"not_found", "search_limit"}
                    )
                    self._event(
                        "部分结局技能未出现或当前不可学习，已跳过",
                        steps=list(steps),
                        batch=label,
                        requested_ids=list(batch_ids),
                        selected_ids=actual_ids,
                        skipped_reasons=batch_skipped,
                    )
                if skill_page.page_kind != PageKind.SKILL_SELECTION:
                    raise PageActionError(f"{label} 后未返回技能页：{skill_page.page_kind}")
                return actual_ids

            planned_purchase_ids = purchase_ids
            planned_upgrade_ids = upgrade_ids
            batch_count = 0
            while True:
                completed_ids = set(learned_ids) | set(upgraded_ids)
                if wheel_path_active:
                    revalidate_cached = getattr(
                        skill_page,
                        "revalidate_cached_skill_buttons",
                        None,
                    )
                    if callable(revalidate_cached):
                        known_by_id_for_revalidate = {
                            str(offer.skill_id): offer for offer in known_offers
                        }
                        revalidate_ids: list[str] = []
                        for rule in rules:
                            if rule.kind != "upgrade":
                                continue
                            target_id = str(rule.skill_id)
                            if (
                                target_id in completed_ids
                                or target_id in terminal_skipped_ids
                                or target_id in button_revalidated_ids
                            ):
                                continue
                            source_id = str(rule.upgrade_from_id or "").strip()
                            source = known_by_id_for_revalidate.get(source_id)
                            source_ready = bool(
                                source_id in completed_ids
                                or (source is not None and source.owned)
                            )
                            target = known_by_id_for_revalidate.get(target_id)
                            if (
                                source_ready
                                and target is not None
                                and not target.owned
                                and target.select_enabled is False
                            ):
                                revalidate_ids.append(target_id)
                        if revalidate_ids:
                            try:
                                revalidate_cached(tuple(revalidate_ids))
                                button_revalidated_ids.update(revalidate_ids)
                                offers_attr = getattr(skill_page, "offers", None)
                                if offers_attr is not None:
                                    known_offers = list(offers_attr)
                            except Exception as exc:
                                disable_wheel = getattr(
                                    skill_page,
                                    "disable_wheel_cache",
                                    None,
                                )
                                if callable(disable_wheel):
                                    disable_wheel()
                                self._event(
                                    "结局技能升级按钮复查失败，已保留现场并暂停",
                                    steps=list(steps),
                                    target_ids=list(revalidate_ids),
                                    error=str(exc) or type(exc).__name__,
                                    error_type=type(exc).__name__,
                                )
                                raise PageActionError(
                                    f"结局技能升级按钮复查失败：{exc}"
                                ) from exc
                current_points = getattr(skill_page, "skill_points", None)
                planned_points = int(
                    current_points if current_points is not None else remaining_points
                )
                (
                    planned_purchase_ids,
                    planned_upgrade_ids,
                    remaining_points,
                    plan_skipped,
                ) = self._plan_all_stages(
                    known_offers,
                    rules,
                    planned_points,
                    completed_ids=completed_ids,
                )
                planned_purchase_ids = [
                    skill_id
                    for skill_id in planned_purchase_ids
                    if skill_id not in completed_ids
                    and skill_id not in terminal_skipped_ids
                ]
                planned_upgrade_ids = [
                    skill_id
                    for skill_id in planned_upgrade_ids
                    if skill_id not in completed_ids
                    and skill_id not in terminal_skipped_ids
                ]
                if not planned_purchase_ids and not planned_upgrade_ids:
                    unrecovered_ids = sorted(
                        (transient_skipped_ids & terminal_skipped_ids)
                        - recovery_retried_ids
                    )
                    refresh_all_offers = getattr(skill_page, "refresh_all_offers", None)
                    if unrecovered_ids and callable(refresh_all_offers):
                        try:
                            known_offers = list(refresh_all_offers())
                        except Exception as exc:
                            disable_wheel = getattr(skill_page, "disable_wheel_cache", None)
                            if callable(disable_wheel):
                                disable_wheel()
                            self._event(
                                "结局技能目标恢复扫描失败，已保留现场并暂停",
                                steps=list(steps),
                                target_ids=list(unrecovered_ids),
                                error=str(exc) or type(exc).__name__,
                                error_type=type(exc).__name__,
                            )
                            raise PageActionError(
                                f"结局技能目标恢复扫描失败：{exc}"
                            ) from exc
                        if recover_newly_visible_targets(known_offers):
                            continue
                    for skill_id, reason in plan_skipped.items():
                        if skill_id not in completed_ids:
                            skipped_reasons.setdefault(skill_id, reason)
                    break
                if batch_count >= self.MAX_PLAN_BATCHES:
                    for skill_id in [
                        *planned_purchase_ids,
                        *planned_upgrade_ids,
                    ]:
                        skipped_reasons[skill_id] = "batch_limit_reached"
                    self._event(
                        "结局技能批次达到安全上限",
                        steps=list(steps),
                        max_batches=self.MAX_PLAN_BATCHES,
                        purchase_ids=list(planned_purchase_ids),
                        upgrade_ids=list(planned_upgrade_ids),
                    )
                    break

                if planned_purchase_ids:
                    batch_kind = "purchase"
                    batch_ids = list(planned_purchase_ids)
                    batch_label = "acquire_ending_purchases"
                else:
                    batch_kind = "upgrade"
                    batch_ids = list(planned_upgrade_ids)
                    batch_label = "acquire_ending_upgrades"
                actual_ids = run_batch(batch_ids, batch_label)
                batch_count += 1
                target_bucket = learned_ids if batch_kind == "purchase" else upgraded_ids
                terminal_skipped_ids.difference_update(actual_ids)
                for skill_id in actual_ids:
                    if skill_id not in target_bucket:
                        target_bucket.append(skill_id)
                    skipped_reasons.pop(skill_id, None)

                if wheel_path_active:
                    offers_attr = getattr(skill_page, "offers", None)
                    if offers_attr is not None:
                        known_offers = list(offers_attr)
                else:
                    refresh_offers = getattr(skill_page, "refresh_offers", None)
                    if callable(refresh_offers):
                        known_offers = list(refresh_offers(list(known_offers)))
                    else:
                        offers_attr = getattr(skill_page, "offers", None)
                        if offers_attr is not None:
                            known_offers = list(offers_attr)

                completed_after_batch = set(learned_ids) | set(upgraded_ids)
                pending_upgrade_ids = {
                    str(rule.skill_id)
                    for rule in rules
                    if rule.kind == "upgrade"
                    and str(rule.skill_id) not in completed_after_batch
                    and str(rule.skill_id) not in terminal_skipped_ids
                }
                known_by_id = {
                    str(offer.skill_id): offer
                    for offer in known_offers
                }
                has_known_available_upgrade = any(
                    (
                        (offer := known_by_id.get(skill_id)) is not None
                        and offer.available
                        and not offer.owned
                        and offer.select_enabled is not False
                    )
                    for skill_id in pending_upgrade_ids
                )
                needs_full_refresh = bool(
                    pending_upgrade_ids
                    and not has_known_available_upgrade
                    and any(
                        (
                            skill_id not in known_by_id
                            or (
                                not known_by_id[skill_id].available
                                and not known_by_id[skill_id].owned
                            )
                        )
                        for skill_id in pending_upgrade_ids
                    )
                )
                refresh_all_offers = getattr(skill_page, "refresh_all_offers", None)
                if needs_full_refresh and callable(refresh_all_offers):
                    previous_count = len(known_offers)
                    try:
                        known_offers = list(refresh_all_offers())
                    except Exception as exc:
                        disable_wheel = getattr(skill_page, "disable_wheel_cache", None)
                        if callable(disable_wheel):
                            disable_wheel()
                        self._event(
                            "结局技能完整刷新失败，已保留现场并暂停",
                            steps=list(steps),
                            batch=batch_label,
                            error=str(exc) or type(exc).__name__,
                            error_type=type(exc).__name__,
                        )
                        raise PageActionError(
                            f"结局技能完整刷新失败：{exc}"
                        ) from exc
                    recovered_ids = recover_newly_visible_targets(known_offers)
                    self._event(
                        "购买批次后已完整刷新技能列表",
                        steps=list(steps),
                        batch=batch_label,
                        pending_upgrade_ids=sorted(pending_upgrade_ids),
                        previous_offer_count=previous_count,
                        refreshed_offer_count=len(known_offers),
                        skill_points=getattr(skill_page, "skill_points", None),
                        retry_skill_ids=recovered_ids,
                    )

            completed_ids = set(learned_ids) | set(upgraded_ids)
            rule_ids = {str(rule.skill_id) for rule in rules}
            skipped_reasons = {
                skill_id: reason
                for skill_id, reason in skipped_reasons.items()
                if skill_id in rule_ids and skill_id not in completed_ids
            }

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
                    "skipped_skill_ids": sorted(skipped_reasons),
                    "skipped_reasons": dict(skipped_reasons),
                },
            )

        self._event(
            "结局技能学习完成",
            steps=steps,
            learned_skill_ids=learned_ids,
            upgraded_skill_ids=upgraded_ids,
            skipped_skill_ids=sorted(skipped_reasons),
            skipped_reasons=dict(skipped_reasons),
        )
        return TaskModuleResult(
            "completed",
            "ending_skills_completed",
            steps=steps,
            details={
                "levels_processed": levels_processed,
                "learned_skill_ids": learned_ids,
                "upgraded_skill_ids": upgraded_ids,
                "skipped_skill_ids": sorted(skipped_reasons),
                "skipped_reasons": dict(skipped_reasons),
                "returned_to_completion_confirm": True,
            },
        )
