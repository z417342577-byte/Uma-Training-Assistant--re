from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

from uma_assistant.workflows.page_contracts import (
    FinalConfirmPage,
    PageActionError,
    PageKind,
    TaskPage,
)
from uma_assistant.workflows.task_module import normalize_task_text


@dataclass(slots=True)
class TrainerAbilityPreparationResult:
    status: str
    reason: str = ""
    page: TaskPage | None = None
    steps: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def completed(self) -> bool:
        return self.status == "completed"

    @property
    def pause(self) -> bool:
        return self.status == "paused"


class TrainerAbilityPreparationHandler:
    """Ensure trainer-ability auto activation is ON before starting training.

    The game's default ability selection and duration are accepted unchanged.
    This handler only decides whether the settings dialog must be opened and
    verifies the resulting FINAL_CONFIRM state.
    """

    FINAL_PAGES = {PageKind.FINAL_CONFIRM, PageKind.TRAINING_START}

    def __init__(self, *, control=None, event_log=None) -> None:
        self.control = control
        self.event_log = event_log

    def _checkpoint(self, name: str) -> None:
        if self.control is not None:
            self.control.checkpoint(name)

    def _event(self, event_name: str, message: str, **details: Any) -> None:
        if self.event_log is not None:
            self.event_log.write(
                f"task.trainer_ability.{event_name}",
                message,
                **details,
            )

    @staticmethod
    def _auto_setting_state(page: TaskPage) -> bool | None:
        raw = getattr(page, "auto_setting_on", None)
        if isinstance(raw, bool):
            return raw
        if raw is None:
            return None
        normalized = normalize_task_text(raw)
        if normalized in {"on", "true", "1", "有効", "自動設定on"}:
            return True
        if normalized in {"off", "false", "0", "無効", "自動設定off"}:
            return False
        return None

    def _pause(
        self,
        reason: str,
        steps: list[str],
        *,
        event_name: str,
        **details: Any,
    ) -> TrainerAbilityPreparationResult:
        self._event(event_name, reason, steps=list(steps), **details)
        return TrainerAbilityPreparationResult(
            "paused",
            reason,
            steps=steps,
            details=dict(details),
        )

    def run(self, initial_page: TaskPage) -> TrainerAbilityPreparationResult:
        steps: list[str] = []
        if initial_page.page_kind not in self.FINAL_PAGES:
            return self._pause(
                f"训练员能力自动设定开始时不在最终确认页：{initial_page.page_kind}",
                steps,
                event_name="invalid_start_page",
                page_kind=initial_page.page_kind,
            )

        state = self._auto_setting_state(initial_page)
        if state is True:
            self._event(
                "auto_setting_already_on",
                "训练员能力自动设定已经是 ON，不打开设置弹窗",
                steps=list(steps),
            )
            return TrainerAbilityPreparationResult(
                "completed",
                "auto_setting_already_on",
                page=initial_page,
                steps=steps,
                details={"auto_setting_on": True},
            )
        if state is None:
            return self._pause(
                "无法识别最终确认页的训练员能力自动设定状态",
                steps,
                event_name="auto_setting_unknown",
            )

        final_page = cast(FinalConfirmPage, initial_page)
        self._checkpoint("trainer_ability:open_settings")
        steps.append("open_trainer_ability_settings")
        try:
            settings_page = final_page.open_trainer_ability_settings()
        except (AttributeError, PageActionError) as exc:
            return self._pause(
                str(exc) or "打开训练员能力自动发动设置弹窗失败",
                steps,
                event_name="settings_open_failed",
            )
        if (
            settings_page is None
            or settings_page.page_kind != PageKind.TRAINER_ABILITY_SETTINGS
        ):
            return self._pause(
                "打开训练员能力设置后未进入自动发动设置页面",
                steps,
                event_name="settings_page_invalid",
                page_kind=getattr(settings_page, "page_kind", ""),
            )
        self._event(
            "settings_opened",
            "已打开训练员能力自动发动设置弹窗",
            steps=list(steps),
        )

        self._checkpoint("trainer_ability:confirm_default")
        steps.append("confirm_default_trainer_ability")
        try:
            returned_page = settings_page.confirm_default()
        except (AttributeError, PageActionError) as exc:
            return self._pause(
                str(exc) or "确认默认训练员能力设置失败",
                steps,
                event_name="default_confirm_failed",
            )
        if (
            returned_page is None
            or returned_page.page_kind not in self.FINAL_PAGES
        ):
            return self._pause(
                "确认默认训练员能力设置后未返回最终确认页",
                steps,
                event_name="final_confirm_not_returned",
                page_kind=getattr(returned_page, "page_kind", ""),
            )

        refreshed_state = self._auto_setting_state(returned_page)
        if refreshed_state is not True:
            return self._pause(
                "确认默认训练员能力设置后最终确认页仍未显示自動設定ON",
                steps,
                event_name="auto_setting_still_off",
                auto_setting_on=refreshed_state,
            )

        self._event(
            "default_auto_enabled",
            "已按游戏默认能力与默认时长确认并验证自動設定ON",
            steps=list(steps),
            auto_setting_on=True,
        )
        return TrainerAbilityPreparationResult(
            "completed",
            "auto_setting_enabled_with_defaults",
            page=returned_page,
            steps=steps,
            details={"auto_setting_on": True, "defaults_unchanged": True},
        )
