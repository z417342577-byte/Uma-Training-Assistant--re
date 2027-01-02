from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import replace
from typing import Mapping, cast

from uma_assistant.assets.ui_pack import UiPack
from uma_assistant.data.factor_options import specified_factor_option
from uma_assistant.devices.base import NormalizedPoint
from uma_assistant.engines.factors import FactorCandidate
from uma_assistant.engines.skills import SkillOffer
from uma_assistant.recognition.image_analysis import (
    as_bgr,
    color_ratio,
    crop_region,
    frames_are_visually_unchanged,
)
from uma_assistant.workflows.alarm_skill_reader import (
    AlarmSkillCompactReader,
    SkillAcquireReport,
    SkillOfferRow,
)
from uma_assistant.workflows.skill_list_scan import (
    ListStillnessWaiter,
    PageAnchorVerifier,
    ScannedSkillRow,
    SkillListCacheNavigationError,
    SkillListIntegrityError,
    SkillListPageSnapshot,
    SkillListWheelConfig,
    SkillListWheelScanner,
    SkillListWheelUnsupported,
    ScrollbarDragController,
    WheelController,
    update_catalog_offers,
)
from uma_assistant.workflows.skill_list_row_parser import select_button_active
from uma_assistant.workflows.page_contracts import (
    AdvanceableSettlementPage,
    AlarmDialogPage,
    AlarmFailurePage,
    AutoPlanDialogPage,
    AwakeningConfirmPage,
    AwakeningSelectionPage,
    AutoEntryAdvancePage,
    CompletionActions,
    CompletionConfirmPage,
    CompletionPopupPage,
    DescriptionOmissionState,
    EndingSkillPage,
    EvolutionResultAnimationPage,
    FactorConfirmPage,
    FactorSelectionPage,
    FinalConfirmPage,
    HomePage,
    HotSpringEventPage,
    InheritanceFormationPage,
    PageActionError,
    PageKind,
    PreparationStepPage,
    RaceScheduleRecallConfirmPage,
    RegainedFactorPage,
    SkillAcquireCompletePage,
    SkillAcquireConfirmPage,
    SkillSetAcquireConfirmPage,
    SkillSetSelectionPage,
    SkillSelectionPage,
    TaskPage,
    TaskPageSource,
    TrainerAbilitySettingsPage,
    TrainingMainPage,
    TrainingOpeningSkipPage,
    TpQuantityConfirmPage,
    TpRecoveryListPage,
    TpShortagePromptPage,
)
from uma_assistant.workflows.task_page_classifier import (
    PageClassification,
    match_key,
)
from uma_assistant.workflows.task_dynamic_readers import (
    AwakeningSelectionReader,
    FactorSelectionReader,
    RegainedFactorReader,
)
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


class TaskPageAdapterBase:
    def __init__(
        self,
        observation: TaskScreenObservation,
        classification: PageClassification,
        source: TaskPageSource,
        observer,
        click_executor,
        ui_pack: UiPack,
    ) -> None:
        self.observation = observation
        self.classification = classification
        self.page_kind = classification.page_kind
        self.source = source
        self.observer = observer
        self.click_executor = click_executor
        self.ui_pack = ui_pack

    def _before_action(self) -> None:
        self.observer.before_action()

    def _click_pack(
        self,
        point_name: str,
        action_id: str,
        label: str,
        *,
        accepted_page_kinds: Sequence[str] | None = None,
        allow_same_page_kind: bool = False,
    ) -> TaskPage:
        try:
            x, y = self.ui_pack.points[point_name]
        except KeyError as exc:
            raise PageActionError(f"多轮任务素材包缺少点击点位：{point_name}") from exc
        return self._click_normalized(
            x,
            y,
            action_id=action_id,
            label=label,
            accepted_page_kinds=accepted_page_kinds,
            allow_same_page_kind=allow_same_page_kind,
        )

    def _match_template(self, template_name: str):
        matcher = getattr(self.observer, "template_matcher", None)
        template = self.ui_pack.templates.get(template_name)
        bgr = getattr(self.observation, "bgr", None)
        match = getattr(matcher, "match", None)
        if template is None or bgr is None or not callable(match):
            return None
        try:
            return match(bgr, template)
        except Exception:
            return None

    def _click_pack_or_default(
        self,
        point_name: str,
        default_point: tuple[float, float],
        action_id: str,
        label: str,
    ) -> TaskPage:
        x, y = self.ui_pack.point(point_name, default_point)
        return self._click_normalized(x, y, action_id=action_id, label=label)

    def _page_after_action(
        self,
        *,
        accepted_page_kinds: Sequence[str] | None = None,
        allow_same_page_kind: bool = False,
    ) -> TaskPage:
        waiter = getattr(self.source, "wait_for_page_change", None)
        if callable(waiter):
            kwargs = {}
            if accepted_page_kinds:
                kwargs["accepted_page_kinds"] = accepted_page_kinds
            if allow_same_page_kind:
                kwargs["allow_same_page_kind"] = True
            return waiter(
                self.page_kind,
                self.classification.substate,
                **kwargs,
            )
        return self.source.current_page()

    def _click_default_in_place(
        self,
        point_name: str,
        default_point: tuple[float, float],
        action_id: str,
        label: str,
    ) -> None:
        x, y = self.ui_pack.point(point_name, default_point)
        self._click_normalized_in_place(
            x,
            y,
            action_id=action_id,
            label=label,
        )

    def _click_normalized(
        self,
        x: float,
        y: float,
        *,
        action_id: str,
        label: str,
        accepted_page_kinds: Sequence[str] | None = None,
        allow_same_page_kind: bool = False,
    ) -> TaskPage:
        self._before_action()
        self.click_executor.click(
            NormalizedPoint(float(x), float(y)),
            action_id=action_id,
            label=label,
            expected_page=self.page_kind,
        )
        return self._page_after_action(
            accepted_page_kinds=accepted_page_kinds,
            allow_same_page_kind=allow_same_page_kind,
        )

    def _click_normalized_in_place(
        self,
        x: float,
        y: float,
        *,
        action_id: str,
        label: str,
    ) -> None:
        """Click within a list page and refresh the raw observation in place."""

        self._before_action()
        self.click_executor.click(
            NormalizedPoint(float(x), float(y)),
            action_id=action_id,
            label=label,
            expected_page=self.page_kind,
        )
        self._refresh_observation()

    def _click_normalized_without_refresh(
        self,
        x: float,
        y: float,
        *,
        action_id: str,
        label: str,
    ) -> None:
        self._before_action()
        self.click_executor.click(
            NormalizedPoint(float(x), float(y)),
            action_id=action_id,
            label=label,
            expected_page=self.page_kind,
        )

    def _refresh_observation(self) -> TaskScreenObservation:
        stable = getattr(self.observer, "observe_stable", None)
        observe = stable if callable(stable) else getattr(self.observer, "observe", None)
        if not callable(observe):
            return self.observation
        refreshed = observe()
        if refreshed is not None:
            self.observation = refreshed
        return self.observation

    def _sleep_after_motion(self) -> None:
        sleeper = getattr(self.source, "sleep", None)
        if not callable(sleeper):
            return
        settle = max(0.2, float(getattr(self.click_executor, "settle_seconds", 0.25) or 0.25))
        sleeper(settle)

    def _drag_box(
        self,
        box_name: str,
        default_box: tuple[float, float, float, float],
        *,
        direction: str,
        horizontal_ratio: float = 0.55,
        duration_ms: int = 360,
    ) -> None:
        """Drag a scrollable region; ``down`` reveals content below."""

        try:
            left, top, width, height = self.ui_pack.box(box_name, default_box)
        except KeyError as exc:
            raise PageActionError(f"多轮任务素材包缺少滚动区域：{box_name}") from exc
        backend = getattr(self.click_executor, "backend", None)
        drag = getattr(backend, "drag", None)
        if not callable(drag):
            raise PageActionError("当前执行器不支持列表拖动")
        x = left + width * horizontal_ratio
        upper = top + height * 0.24
        lower = top + height * 0.78
        if direction == "down":
            start_y, end_y = lower, upper
        elif direction == "up":
            start_y, end_y = upper, lower
        else:
            raise ValueError("direction 必须为 down 或 up")
        self._before_action()
        drag(
            NormalizedPoint(float(x), float(start_y)),
            NormalizedPoint(float(x), float(end_y)),
            duration_ms=int(duration_ms),
        )
        self._sleep_after_motion()
        self._refresh_observation()

    def _ocr_lines(self):
        ocr = self.observation.ocr
        if ocr is None:
            return []
        return [line for line in ocr.lines if line.words and line.text.strip()]

    @staticmethod
    def _line_bounds(line) -> tuple[float, float, float, float]:
        left = min(word.x for word in line.words)
        top = min(word.y for word in line.words)
        right = max(word.x + word.width for word in line.words)
        bottom = max(word.y + word.height for word in line.words)
        return left, top, right, bottom

    def _click_ocr_text(
        self,
        labels: Sequence[str],
        *,
        action_id: str,
        label: str,
        fallback_point: str = "",
        accepted_page_kinds: Sequence[str] | None = None,
    ) -> TaskPage:
        ocr = self.observation.ocr
        if ocr is not None:
            width = max(1, int(ocr.image_width or self.observation.captured.width or 1))
            height = max(1, int(ocr.image_height or self.observation.captured.height or 1))
            for desired in labels:
                desired_key = match_key(desired)
                if not desired_key:
                    continue
                matches = [
                    line
                    for line in self._ocr_lines()
                    if desired_key in match_key(line.text)
                ]
                if not matches:
                    continue
                line = max(matches, key=lambda item: self._line_bounds(item)[1])
                left, top, right, bottom = self._line_bounds(line)
                return self._click_normalized(
                    ((left + right) / 2) / width,
                    ((top + bottom) / 2) / height,
                    action_id=action_id,
                    label=label,
                    accepted_page_kinds=accepted_page_kinds,
                )
        if fallback_point:
            return self._click_pack(
                fallback_point,
                action_id,
                label,
                accepted_page_kinds=accepted_page_kinds,
            )
        raise PageActionError(f"无法在当前页面定位按钮：{' / '.join(labels)}")


class PassiveTaskPageAdapter(TaskPageAdapterBase):
    pass


class HomePageAdapter(TaskPageAdapterBase, HomePage):
    LOADING_MARKERS = ("nowloading", "loading")
    MAX_LOADING_WAIT_ATTEMPTS = 8

    def _is_loading(self) -> bool:
        key = match_key(self.observation.ocr_text)
        if not key:
            key = match_key("".join(line.text for line in self._ocr_lines()))
        return any(marker in key for marker in self.LOADING_MARKERS)

    def enter_training(self) -> TaskPage:
        for _attempt in range(self.MAX_LOADING_WAIT_ATTEMPTS):
            if not self._is_loading():
                return self._click_pack(
                    "task.home.enter_training",
                    "task.home.enter_training",
                    "进入育成",
                )
            sleeper = getattr(self.source, "sleep", None)
            if callable(sleeper):
                sleeper(0.75)
            self._refresh_observation()
        raise PageActionError(
            "游戏首页仍处于加载状态，未点击育成入口；请等待主页稳定后重试"
        )


class PreparationStepPageAdapter(TaskPageAdapterBase, PreparationStepPage):
    def continue_with_current(self) -> TaskPage:
        return self._click_pack(
            "task.preparation.next",
            "task.preparation.continue",
            "使用当前预设继续",
        )


class InheritanceFormationPageAdapter(TaskPageAdapterBase, InheritanceFormationPage):
    def continue_with_current(self) -> TaskPage:
        return self._click_pack(
            "task.preparation.next",
            "task.inheritance.continue",
            "沿用当前继承组合",
        )

class OpeningSkipPageAdapter(
    TaskPageAdapterBase,
    TrainingOpeningSkipPage,
    AutoEntryAdvancePage,
):
    @property
    def stage(self) -> str:
        return self.classification.substate

    def skip_opening(self) -> TaskPage:
        substate = self.classification.substate
        if substate == "story":
            return self._click_pack(
                "task.opening.fast_forward",
                "task.opening.fast_forward",
                "点击育成开场快进按钮",
            )
        return self._click_pack(
            "task.opening_shortening.confirm",
            "task.opening_shortening.confirm",
            "确认事件短缩设置",
        )

    def advance_toward_auto_entry(self) -> TaskPage:
        return self.skip_opening()


class RaceScheduleRecallConfirmPageAdapter(
    TaskPageAdapterBase,
    RaceScheduleRecallConfirmPage,
    AutoEntryAdvancePage,
):
    def confirm_schedule_recall(self) -> TaskPage:
        if self.classification.substate == "complete":
            return self._click_pack(
                "task.race_recall.close",
                "task.race_recall.close",
                "关闭比赛日程呼出完成提示",
            )
        return self._click_pack(
            "task.race_recall.confirm",
            "task.race_recall.confirm",
            "确认呼出预设比赛日程",
        )

    def advance_toward_auto_entry(self) -> TaskPage:
        return self.confirm_schedule_recall()


class HotSpringEventPageAdapter(TaskPageAdapterBase, HotSpringEventPage):
    def start_super_skip(self) -> TaskPage:
        try:
            x, y = self.ui_pack.points["task.hot_spring.skip"]
        except KeyError as exc:
            raise PageActionError("多轮任务素材包缺少点击点位：task.hot_spring.skip") from exc

        # First click changes SKIP OFF to the next mode while remaining on the
        # same event page. Refresh in place and stop if navigation unexpectedly
        # occurred before issuing the second click.
        self._click_normalized_in_place(
            x,
            y,
            action_id="task.hot_spring.skip_first",
            label="开启温泉事件跳过",
        )
        classifier = getattr(self.source, "classifier", None)
        classify = getattr(classifier, "classify", None)
        if callable(classify):
            refreshed = classify(self.observation)
            if refreshed.known and refreshed.page_kind != PageKind.HOT_SPRING_EVENT:
                raise PageActionError(
                    f"第一次点击 SKIP 后页面意外变为 {refreshed.page_kind}"
                )

        # The second click enters super-skip. Waiting for a different known page
        # prevents the Auto watcher from immediately re-hitting this anchor.
        return self._click_normalized(
            x,
            y,
            action_id="task.hot_spring.skip_super",
            label="进入温泉事件超速跳过",
        )


class TrainingMainPageAdapter(TaskPageAdapterBase, TrainingMainPage):
    AUTO_ENTRY_TEMPLATE = "Task.Page.AutoEntryButton"
    AUTO_RUNNING_TEMPLATE = "Task.Page.AutoRunningMarker"

    def _matched_visual_names(self) -> set[str]:
        visual = self.observation.visual
        if visual is None:
            return set()
        return {
            str(match.name)
            for match in getattr(visual, "matches", ())
            if bool(getattr(match, "matched", False))
        }

    @property
    def auto_entry_visible(self) -> bool | None:
        names = self._matched_visual_names()
        if self.AUTO_ENTRY_TEMPLATE in names:
            return True
        key = match_key(self.observation.ocr_text)
        if "おまかせ" in key and "おまかせ中" not in key and (
            "トレーニング" in key or "ジュニア級" in key or "クラシック級" in key
        ):
            return True
        return False

    @property
    def auto_running(self) -> bool | None:
        names = self._matched_visual_names()
        if self.AUTO_RUNNING_TEMPLATE in names:
            return True
        key = match_key(self.observation.ocr_text)
        if any(
            marker in key
            for marker in ("おまかせ中", "おかせ中", "おまかせ育成を開始", "呼び止める")
        ):
            return True
        if "おまかせ" in key and ("トレーニング" in key or "ジュニア級" in key):
            return False
        if self.AUTO_ENTRY_TEMPLATE in names:
            return False
        return None

    def open_auto_plan(self) -> AutoPlanDialogPage:
        self._before_action()
        x, y = self.ui_pack.points["task.training_main.auto_button"]
        self.click_executor.click(
            NormalizedPoint(x, y),
            action_id="task.training_main.open_auto_plan",
            label="打开おまかせ育成方案",
            expected_page=self.page_kind,
        )
        return cast(AutoPlanDialogPage, self._page_after_action())


class AutoPlanDialogPageAdapter(TaskPageAdapterBase, AutoPlanDialogPage):
    def start_default_auto_plan(self) -> TaskPage:
        return self._click_pack(
            "task.auto_plan.start",
            "task.auto_plan.start",
            "按默认方案开始おまかせ育成",
        )


class FinalConfirmPageAdapter(TaskPageAdapterBase, FinalConfirmPage):
    START_TRANSITION_PAGES = {
        PageKind.TP_SHORTAGE_PROMPT,
        PageKind.TRAINING_OPENING_SKIP,
        PageKind.TRAINING_ACTIVE,
        PageKind.TRAINING_MAIN,
        PageKind.TRAINING_OBSERVING,
    }

    @property
    def auto_setting_on(self) -> bool | None:
        key = match_key(self.observation.ocr_text)
        if (
            "自動設定off" in key
            or "自動設定0ff" in key
            or "発動中のトレーナーアビリティはありません" in key
        ):
            return False
        if (
            "自動設定on" in key
            or "自動設定0n" in key
            or ("有効にしました" in key and "自動発動" in key)
        ):
            return True
        bgr = self.observation.bgr
        if bgr is not None:
            try:
                x, y = self.ui_pack.point(
                    "task.final_confirm.auto_setting_button",
                    (0.337, 0.225),
                )
                box = (
                    max(0.0, x - 0.035),
                    max(0.0, y - 0.020),
                    0.070,
                    0.040,
                )
                green_ratio = color_ratio(
                    bgr,
                    box,
                    (30, 80, 140),
                    (85, 255, 255),
                )
                if green_ratio >= 0.15:
                    return True
                neutral_ratio = color_ratio(
                    bgr,
                    box,
                    (0, 0, 150),
                    (180, 80, 255),
                )
                if neutral_ratio >= 0.65:
                    return False
            except Exception:
                pass
        return None

    def open_trainer_ability_settings(self) -> TrainerAbilitySettingsPage:
        return cast(
            TrainerAbilitySettingsPage,
            self._click_pack(
                "task.final_confirm.auto_setting_button",
                "task.final_confirm.open_trainer_ability_settings",
                "打开训练员能力自动发动设置",
            ),
        )

    def click_start(self) -> TaskPage:
        try:
            x, y = self.ui_pack.points["task.final_confirm.start"]
        except KeyError as exc:
            raise PageActionError("多轮任务素材包缺少点击点位：task.final_confirm.start") from exc
        return self._click_normalized(
            x,
            y,
            action_id="task.final_confirm.start",
            label="点击育成开始",
            accepted_page_kinds=tuple(self.START_TRANSITION_PAGES),
        )


class TrainerAbilitySettingsPageAdapter(TaskPageAdapterBase, TrainerAbilitySettingsPage):
    def confirm_default(self) -> FinalConfirmPage:
        return cast(
            FinalConfirmPage,
            self._click_pack(
                "task.trainer_ability.ok",
                "task.trainer_ability.confirm_default",
                "确认默认训练员能力设置",
            ),
        )


class TpShortagePromptPageAdapter(TaskPageAdapterBase, TpShortagePromptPage):
    def open_recovery_list(self) -> TpRecoveryListPage:
        return cast(
            TpRecoveryListPage,
            self._click_pack(
                "task.tp_shortage.recover",
                "task.tp_shortage.open_recovery_list",
                "打开 TP 恢复列表",
            ),
        )


class TpRecoveryListPageAdapter(TaskPageAdapterBase, TpRecoveryListPage):
    USE_BUTTON_X = 0.394

    def use_item_once(self, item_name: str) -> TpQuantityConfirmPage:
        desired = match_key(item_name)
        rows = [
            line
            for line in self._ocr_lines()
            if desired and desired in match_key(line.text)
        ]
        if not rows:
            raise PageActionError(f"TP 恢复列表未识别到道具：{item_name}")
        line = min(rows, key=lambda item: self._line_bounds(item)[1])
        _left, top, _right, bottom = self._line_bounds(line)
        ocr = self.observation.ocr
        height = max(1, int(ocr.image_height or self.observation.captured.height or 1))
        return cast(
            TpQuantityConfirmPage,
            self._click_normalized(
                self.USE_BUTTON_X,
                ((top + bottom) / 2) / height,
                action_id="task.tp_recovery.use_item_once",
                label=f"使用一个{item_name}",
            ),
        )

    def close(self) -> TaskPage:
        return self._click_pack(
            "task.tp_recovery.close",
            "task.tp_recovery.close",
            "关闭 TP 恢复列表",
        )


class TpQuantityConfirmPageAdapter(TaskPageAdapterBase, TpQuantityConfirmPage):
    def confirm_one(self) -> TpRecoveryListPage:
        return cast(
            TpRecoveryListPage,
            self._click_pack(
                "task.tp_quantity.ok",
                "task.tp_quantity.confirm_one",
                "确认使用一个恢复道具",
            ),
        )


class AlarmFailurePageAdapter(TaskPageAdapterBase, AlarmFailurePage):
    def open_alarm_dialog(self) -> AlarmDialogPage:
        return cast(
            AlarmDialogPage,
            self._click_pack(
                "task.alarm_failure.continue",
                "task.alarm_failure.open_dialog",
                "点击比赛失败后的コンティニュー",
                accepted_page_kinds=(PageKind.ALARM_DIALOG,),
            ),
        )

    def continue_without_rematch(self) -> TaskPage:
        page = self._click_pack(
            "task.alarm_failure.next",
            "task.alarm_failure.continue_without_rematch",
            "点击比赛失败后的次へ继续流程并恢复 Auto",
        )
        if page.page_kind != PageKind.RESULT_REWARD:
            return page

        # Abandoning the alarm first lands on the race reward screen, which has
        # its own green 次へ button. Auto resumes only after this second click.
        x, y = self.ui_pack.points["task.alarm_failure.next"]
        self._before_action()
        self.click_executor.click(
            NormalizedPoint(x, y),
            action_id="task.alarm_failure.next_after_continue",
            label="点击比赛奖励过渡页的次へ并恢复 Auto",
            expected_page=page.page_kind,
        )
        waiter = getattr(self.source, "wait_for_page_change", None)
        if callable(waiter):
            classification = getattr(page, "classification", None)
            return waiter(
                page.page_kind,
                str(getattr(classification, "substate", "") or ""),
            )
        return self.source.current_page()


class AlarmDialogPageAdapter(TaskPageAdapterBase, AlarmDialogPage):
    def open_skill_page(self) -> TaskPage:
        return self._click_ocr_text(
            ("スキル獲得",),
            action_id="task.alarm_dialog.open_skill",
            label="打开闹钟技能学习页",
            fallback_point="task.alarm_dialog.skill",
            accepted_page_kinds=(PageKind.SKILL_SELECTION,),
        )

    def rematch(self) -> TaskPage:
        try:
            x, y = self.ui_pack.points["task.alarm_dialog.rematch"]
        except KeyError as exc:
            raise PageActionError("多轮任务素材包缺少点击点位：task.alarm_dialog.rematch") from exc
        self._before_action()
        self.click_executor.click(
            NormalizedPoint(x, y),
            action_id="task.alarm_dialog.rematch",
            label="使用闹钟重赛",
            expected_page=self.page_kind,
        )
        waiter = getattr(self.source, "wait_for_alarm_rematch_outcome", None)
        if callable(waiter):
            return waiter()
        return self._page_after_action()

    def cancel(self) -> TaskPage:
        return self._click_pack(
            "task.alarm_dialog.cancel",
            "task.alarm_dialog.cancel",
            "取消使用闹钟并继续流程",
        )


class SkillAcquireConfirmPageAdapter(TaskPageAdapterBase, SkillAcquireConfirmPage):
    def confirm_acquire(self) -> SkillAcquireCompletePage:
        return cast(
            SkillAcquireCompletePage,
            self._click_ocr_text(
                ("スキル獲得",),
                action_id="task.skill_acquire.confirm",
                label="确认学习本次选中的技能",
                fallback_point="task.skill_acquire.confirm",
                accepted_page_kinds=(PageKind.SKILL_ACQUIRE_COMPLETE,),
            ),
        )


class SkillAcquireCompletePageAdapter(TaskPageAdapterBase, SkillAcquireCompletePage):
    def close(self) -> TaskPage:
        return self._click_ocr_text(
            ("閉じる",),
            action_id="task.skill_acquire.close",
            label="关闭技能获得完成弹窗",
            fallback_point="task.skill_acquire.close",
            accepted_page_kinds=(PageKind.SKILL_SELECTION,),
        )


class SkillSetSelectionPageAdapter(TaskPageAdapterBase, SkillSetSelectionPage):
    """Select one of the game's ten preset skill sets and open its confirmation."""

    ONE_CLICK_TEMPLATE = "Task.SkillSet.OneClickAcquire"
    LIST_BOX = (0.15, 0.12, 0.29, 0.59)
    HEADER_PREFIX = "スキルセット"
    HEADER_TO_BUTTON_TOP = 180.0 / 1175.0
    MAX_RESET_DRAGS = 6
    MAX_SEARCH_DRAGS = 8

    def _group_headers(self) -> dict[int, tuple[float, float, float, float]]:
        ocr = self.observation.ocr
        if ocr is None:
            return {}
        width = max(1, int(ocr.image_width or self.observation.captured.width or 1))
        height = max(1, int(ocr.image_height or self.observation.captured.height or 1))
        headers: dict[int, tuple[float, float, float, float]] = {}
        for line in self._ocr_lines():
            key = match_key(line.text)
            prefix_index = key.find(self.HEADER_PREFIX)
            if prefix_index < 0:
                continue
            suffix = key[prefix_index + len(self.HEADER_PREFIX) :]
            digits = ""
            for character in suffix:
                if character.isdigit():
                    digits += character
                    continue
                break
            if not digits:
                continue
            number = int(digits)
            if not 1 <= number <= 10:
                continue
            left, top, right, bottom = self._line_bounds(line)
            headers[number] = (
                left / width,
                top / height,
                right / width,
                bottom / height,
            )
        return headers

    def _header_layout(self) -> tuple[tuple[int, float], ...]:
        return tuple(
            sorted(
                (number, round((top + bottom) / 2.0, 4))
                for number, (_left, top, _right, bottom) in self._group_headers().items()
            )
        )

    def _drag_list(self, direction: str) -> None:
        self._drag_box(
            "task.skill_set.list",
            self.LIST_BOX,
            direction=direction,
            horizontal_ratio=0.22,
            duration_ms=380,
        )

    def _reset_to_top(self) -> None:
        previous = self._header_layout()
        for _attempt in range(self.MAX_RESET_DRAGS):
            self._drag_list("up")
            current = self._header_layout()
            if current == previous:
                return
            previous = current
        raise PageActionError("无法将结局技能预设组列表滚动到顶部")

    def _match_group_button(self, header):
        template = self.ui_pack.templates.get(self.ONE_CLICK_TEMPLATE)
        matcher = getattr(self.observer, "template_matcher", None)
        bgr = getattr(self.observation, "bgr", None)
        match = getattr(matcher, "match", None)
        if (
            template is None
            or template.region is None
            or bgr is None
            or not callable(match)
        ):
            return None
        _left, header_top, _right, _bottom = header
        _template_x, _template_y, template_width, template_height = template.region
        dynamic_template = replace(
            template,
            region=(
                _template_x,
                header_top + self.HEADER_TO_BUTTON_TOP,
                template_width,
                template_height,
            ),
        )
        try:
            result = match(bgr, dynamic_template)
        except Exception:
            return None
        if result is None or not bool(getattr(result, "matched", False)):
            return None
        return result

    def acquire_preset_group(self, group_number: int) -> SkillSetAcquireConfirmPage:
        number = int(group_number)
        if not 1 <= number <= 10:
            raise PageActionError("结局技能预设组栏位必须在 1～10 之间")
        self._reset_to_top()
        for _attempt in range(self.MAX_SEARCH_DRAGS):
            headers = self._group_headers()
            header = headers.get(number)
            if header is not None:
                matched = self._match_group_button(header)
                if matched is not None:
                    x, y = matched.normalized_center
                    return cast(
                        SkillSetAcquireConfirmPage,
                        self._click_normalized(
                            float(x),
                            float(y),
                            action_id="task.skill_set.acquire_group",
                            label=f"一键学习结局技能预设组 {number}",
                            accepted_page_kinds=(PageKind.SKILL_SET_ACQUIRE_CONFIRM,),
                        ),
                    )
            before = self._header_layout()
            self._drag_list("down")
            after = self._header_layout()
            if after == before:
                break
        raise PageActionError(
            f"未找到第 {number} 号结局技能预设组的可点击“一括獲得”按钮"
        )

    def close(self) -> EndingSkillPage:
        return cast(
            EndingSkillPage,
            self._click_ocr_text(
                ("閉じる",),
                action_id="task.skill_set.close",
                label="关闭结局技能预设组选择",
                fallback_point="task.skill_set.close",
                accepted_page_kinds=(PageKind.SKILL_SELECTION,),
            ),
        )


class SkillSetAcquireConfirmPageAdapter(
    TaskPageAdapterBase,
    SkillSetAcquireConfirmPage,
):
    CONFIRM_TEMPLATE = "Task.SkillSet.ConfirmDecide"

    def confirm_acquire(self) -> TaskPage:
        matched = self._match_template(self.CONFIRM_TEMPLATE)
        if matched is None or not bool(getattr(matched, "matched", False)):
            raise PageActionError("未识别到一括獲得確認弹窗的“決定”按钮")
        x, y = matched.normalized_center
        page = self._click_normalized(
            float(x),
            float(y),
            action_id="task.skill_set.confirm_acquire",
            label="确认结局技能预设组一键学习",
            accepted_page_kinds=(
                PageKind.SKILL_SELECTION,
                PageKind.SKILL_SET_SELECTION,
                PageKind.SKILL_ACQUIRE_COMPLETE,
            ),
        )
        if page.page_kind == PageKind.SKILL_SET_SELECTION:
            page = cast(SkillSetSelectionPage, page).close()
        if page.page_kind == PageKind.SKILL_ACQUIRE_COMPLETE:
            page = cast(SkillAcquireCompletePage, page).close()
        return page


class SkillSelectionPageAdapter(
    TaskPageAdapterBase,
    EndingSkillPage,
    SkillSelectionPage,
):
    """Shared ending/alarm skill list adapter with guarded batch selection."""

    EDITABLE_LIST_BOX = (0.18, 0.36, 0.28, 0.39)
    SORT_DEFAULT_TEMPLATE = "Task.SkillSelection.SortDefault"
    SORT_ASCENDING_TEMPLATE = "Task.SkillSelection.SortAscending"
    SORT_DESCENDING_TEMPLATE = "Task.SkillSelection.SortDescending"
    SKILL_SET_BUTTON_TEMPLATE = "Task.SkillSelection.SkillSetButton"
    SORT_TARGET_STATE = "descending"

    def __init__(
        self,
        observation: TaskScreenObservation,
        classification: PageClassification,
        source: TaskPageSource,
        observer,
        click_executor,
        ui_pack: UiPack,
        *,
        skill_ids_by_name: Mapping[str, str] | None = None,
        name_refiner=None,
        name_refiner_shadow: bool = False,
        learning_collector=None,
        max_scroll_pages: int = 40,
    ) -> None:
        super().__init__(
            observation,
            classification,
            source,
            observer,
            click_executor,
            ui_pack,
        )
        self.reader = AlarmSkillCompactReader(
            skill_ids_by_name=skill_ids_by_name,
            ocr_engine=getattr(observer, "ocr_engine", None),
            ocr_work_dir=getattr(observer, "screenshots_dir", None),
            event_log=getattr(observer, "event_log", None),
            name_refiner=name_refiner,
            name_refiner_shadow=name_refiner_shadow,
            learning_collector=learning_collector,
        )
        self.max_scroll_pages = max(1, int(max_scroll_pages))
        snapshot = self.reader.read(self.observation)
        self.description_omission = snapshot.description_omission
        self.skill_points = snapshot.skill_points
        self.decide_enabled = snapshot.decide_enabled
        self._offers_before_scan = snapshot.offers
        self._all_offers = None
        self._scanned_at_bottom = False
        self.last_acquire_report: SkillAcquireReport | None = None
        self._wheel_catalog = None
        self._wheel_current_page_index: int | None = None
        self._wheel_scan_enabled = False
        self._wheel_current_list_image = None
        self._scrollbar_controller: ScrollbarDragController | None = None

    def set_target_skill_ids(self, skill_ids: Sequence[str]) -> None:
        self.reader.set_target_skill_ids(skill_ids)

    def _current_snapshot(self):
        snapshot = self.reader.read(self.observation)
        if snapshot.description_omission is not DescriptionOmissionState.UNKNOWN:
            self.description_omission = snapshot.description_omission
        if snapshot.skill_points is not None:
            self.skill_points = snapshot.skill_points
        if snapshot.description_omission is DescriptionOmissionState.ON:
            self.decide_enabled = snapshot.decide_enabled
        return snapshot

    def _can_drag(self) -> bool:
        backend = getattr(self.click_executor, "backend", None)
        return callable(getattr(backend, "drag", None))

    def _can_wheel(self) -> bool:
        backend = getattr(self.click_executor, "backend", None)
        if self._uses_scrollbar_drag():
            return True
        return callable(getattr(backend, "scroll", None))

    def _uses_scrollbar_drag(self) -> bool:
        backend = getattr(self.click_executor, "backend", None)
        click_mode = str(getattr(backend, "click_mode", "") or "").casefold()
        return click_mode == "window_message" and callable(getattr(backend, "drag", None))

    def _sleeper(self):
        sleeper = getattr(self.source, "sleep", None)
        if callable(sleeper):
            return sleeper
        return time.sleep

    def _wheel_config(self) -> SkillListWheelConfig:
        return SkillListWheelConfig(
            list_box=self.EDITABLE_LIST_BOX,
            # Ending-skill lists can vary in length across runs; the managed
            # scroll scanner allows a larger page budget than legacy drag scans.
            max_pages=max(160, int(self.max_scroll_pages)),
        )

    def _capture_list_no_ocr(self) -> TaskScreenObservation:
        observe = getattr(self.observer, "observe", None)
        if not callable(observe):
            raise SkillListWheelUnsupported("当前观察器不支持无 OCR 列表截图")
        try:
            observation = observe(run_ocr=False)
        except TypeError as exc:
            raise SkillListWheelUnsupported(
                "当前观察器不支持 run_ocr=False 的静止等待"
            ) from exc
        if observation is None:
            raise SkillListIntegrityError("无 OCR 列表截图未返回观察结果")
        return observation

    def _capture_scrollbar_frame(self):
        observation = self._capture_list_no_ocr()
        bgr = getattr(observation, "bgr", None)
        if bgr is None:
            raise SkillListIntegrityError("无法获取技能列表完整截图，不能定位滚动条")
        return as_bgr(bgr)

    def _new_scrollbar_controller(
        self,
        config: SkillListWheelConfig | None = None,
    ) -> ScrollbarDragController:
        if self._scrollbar_controller is not None:
            return self._scrollbar_controller
        backend = getattr(self.click_executor, "backend", None)
        controller = ScrollbarDragController(
            backend,
            self.ui_pack,
            config=config or self._wheel_config(),
            capture_frame=self._capture_scrollbar_frame,
            point_name="task.alarm_skill.list",
            before_action=self._before_action,
            sleep=self._sleeper(),
        )
        self._scrollbar_controller = controller
        return controller

    def _create_scroll_controller(self, config: SkillListWheelConfig):
        backend = getattr(self.click_executor, "backend", None)
        if self._uses_scrollbar_drag():
            return self._new_scrollbar_controller(config)
        return WheelController(
            backend,
            self.ui_pack,
            config=config,
            point_name="task.alarm_skill.list",
            before_action=self._before_action,
            sleep=self._sleeper(),
            step_callback=self._wheel_step,
        )

    def _wheel_step(self, direction: str) -> None:
        """Advance one stable list step through wheel or background scrollbar."""

        if direction not in {"up", "down"}:
            raise ValueError("direction 必须为 up 或 down")
        backend = getattr(self.click_executor, "backend", None)
        if self._uses_scrollbar_drag():
            self._new_scrollbar_controller().step(direction)
            return
        scroll = getattr(backend, "scroll", None)
        if not callable(scroll):
            raise SkillListWheelUnsupported("当前执行器不支持技能列表滚轮")
        config = self._wheel_config()
        left, top, width, height = self.ui_pack.box(
            "task.alarm_skill.list",
            self.EDITABLE_LIST_BOX,
        )
        point = NormalizedPoint(
            float(left + width * 0.55),
            float(top + height * 0.50),
        )
        self._before_action()
        sleeper = self._sleeper()
        events = max(1, int(config.wheel_events_per_step))
        for index in range(events):
            scroll(point, direction, amount=max(1, int(config.wheel_scroll_amount)))
            if index + 1 < events:
                sleeper(max(0.0, float(config.wheel_event_gap_seconds)))
        self._sleep_after_motion()

    def _wait_for_list_still(self):
        waiter = ListStillnessWaiter(
            self._capture_list_no_ocr,
            self._list_image,
            config=self._wheel_config(),
            sleep=self._sleeper(),
        )
        self._last_stillness_waiter = waiter
        return waiter.wait()

    def _observe_stable_list_page(
        self,
        still_observation: TaskScreenObservation,
    ) -> TaskScreenObservation:
        observe = getattr(self.observer, "observe", None)
        if not callable(observe):
            raise SkillListWheelUnsupported("当前观察器不支持稳定页面整窗 OCR")
        try:
            observation = observe(
                captured=still_observation.captured,
                run_ocr=True,
            )
        except TypeError as exc:
            raise SkillListWheelUnsupported(
                "当前观察器不支持复用稳定截图的整窗 OCR"
            ) from exc
        if observation is None:
            raise SkillListIntegrityError("稳定技能列表页面未返回 OCR 观察结果")
        self.observation = observation
        self._wheel_current_list_image = self._list_image(observation)
        return observation

    def _adopt_wheel_catalog(self, catalog, current_page_index: int) -> None:
        self._wheel_catalog = catalog
        self._wheel_current_page_index = int(current_page_index)
        self._wheel_scan_enabled = True
        self._all_offers = None
        self._scanned_at_bottom = bool(catalog.reached_bottom)
        self._wheel_current_list_image = self._list_image()

    def disable_wheel_cache(self) -> None:
        """Return to the legacy drag scan path after an integrity fallback."""

        self._wheel_catalog = None
        self._wheel_current_page_index = None
        self._wheel_scan_enabled = False
        self._all_offers = None
        self._scanned_at_bottom = False
        self._wheel_current_list_image = None
        self._scrollbar_controller = None

    def _event(self, kind: str, message: str, **details: object) -> None:
        event_log = getattr(self.observer, "event_log", None)
        if event_log is None:
            return
        try:
            event_log.write(kind, message, **details)
        except Exception:
            return

    @staticmethod
    def _view_rows(snapshot) -> tuple[tuple[str, float], ...]:
        rows: list[tuple[str, float]] = []
        for row in snapshot.offer_rows:
            key = match_key(row.offer.name)
            if key:
                rows.append((key, float(row.click_point[1])))
        return tuple(rows)

    @classmethod
    def _views_match(cls, first, second, *, tolerance: float = 0.007) -> bool:
        if first is None or second is None:
            return False
        left = cls._view_rows(first)
        right = cls._view_rows(second)
        if not left or not right:
            return left == right
        if abs(len(left) - len(right)) > 1:
            return False
        right_positions: dict[str, list[float]] = {}
        for key, y in right:
            right_positions.setdefault(key, []).append(y)
        matches = 0
        for key, y in left:
            candidates = right_positions.get(key)
            if candidates and any(abs(y - other) <= tolerance for other in candidates):
                matches += 1
        required = max(1, min(len(left), len(right)) - 2)
        return matches >= required

    def _list_image(self, observation=None):
        source = observation if observation is not None else self.observation
        bgr = getattr(source, "bgr", None)
        if bgr is None:
            return None
        try:
            image = as_bgr(bgr)
            box = self.ui_pack.box("task.alarm_skill.list", self.EDITABLE_LIST_BOX)
            return crop_region(image, box)
        except Exception:
            return None

    @staticmethod
    def _images_match(first, second) -> bool:
        if first is None or second is None:
            return False
        try:
            return frames_are_visually_unchanged(first, second)
        except Exception:
            return False

    def _same_list_view(self, first, first_image, second, second_image) -> bool:
        if self._views_match(first, second):
            return True
        first_rows = self._view_rows(first)
        second_rows = self._view_rows(second)
        if len(first_rows) < 2 or len(second_rows) < 2:
            return False
        return self._images_match(first_image, second_image)

    def _wait_for_stable_view(self, *, reference=None, max_attempts: int = 8):
        anchor = reference if reference is not None else self._current_snapshot()
        latest = anchor
        previous_image = self._list_image()
        for _ in range(max(1, int(max_attempts))):
            self._refresh_observation()
            latest = self._current_snapshot()
            current_image = self._list_image()
            if self._same_list_view(
                anchor,
                previous_image,
                latest,
                current_image,
            ):
                return latest
            anchor = latest
            previous_image = current_image
        raise PageActionError("技能列表滚动后画面仍未稳定，已停止操作以避免点击错位")

    def _scroll_to_top(self) -> None:
        if not self._can_drag():
            self._scanned_at_bottom = False
            return
        for _ in range(self.max_scroll_pages):
            before = self._current_snapshot()
            before_image = self._list_image()
            self._drag_box(
                "task.alarm_skill.list",
                self.EDITABLE_LIST_BOX,
                direction="up",
            )
            after = self._wait_for_stable_view()
            after_image = self._list_image()
            if self._same_list_view(before, before_image, after, after_image):
                self._scanned_at_bottom = False
                return
        raise PageActionError("技能列表向上滚动达到上限，仍未到达顶部")

    @staticmethod
    def _offer_quality(offer) -> tuple[int, int, int, int, int]:
        return (
            int(bool(offer.available)),
            int(offer.select_enabled is True),
            int(int(offer.price or 0) > 0),
            int(int(offer.hint_level or 0)),
            int(bool(offer.owned)),
        )

    @staticmethod
    def _offer_key(offer) -> str:
        return str(offer.skill_id or match_key(offer.name) or "")

    def _merge_offers(self, merged: dict, snapshot) -> None:
        for row in snapshot.offer_rows:
            offer = row.offer
            key = self._offer_key(offer)
            if not key:
                continue
            existing = merged.get(key)
            if existing is None or self._offer_quality(offer) > self._offer_quality(existing):
                merged[key] = offer

    def _scan_all_offers(self):
        if self.description_omission is not DescriptionOmissionState.ON:
            return ()
        if self._all_offers is not None:
            return self._all_offers
        if not self._can_drag():
            self._all_offers = tuple(self._offers_before_scan)
            self._scanned_at_bottom = False
            return self._all_offers
        self._scroll_to_top()
        merged = {}
        reached_bottom = False
        pages = 0
        for _page in range(self.max_scroll_pages):
            pages += 1
            snapshot = self._current_snapshot()
            before_image = self._list_image()
            self._merge_offers(merged, snapshot)
            self._drag_box(
                "task.alarm_skill.list",
                self.EDITABLE_LIST_BOX,
                direction="down",
            )
            after = self._wait_for_stable_view()
            after_image = self._list_image()
            if self._same_list_view(
                snapshot,
                before_image,
                after,
                after_image,
            ):
                self._merge_offers(merged, after)
                reached_bottom = True
                break
        if not reached_bottom:
            raise PageActionError(
                f"技能列表向下滚动达到 {self.max_scroll_pages} 页上限，仍未到达底部，无法确认全部可学习技能"
            )
        self._all_offers = tuple(merged.values())
        self._scanned_at_bottom = True
        self._event(
            "task.skill_selection.scan_completed",
            "技能列表已扫描到最底部",
            pages=pages,
            offer_count=len(self._all_offers),
            reached_bottom=True,
        )
        return self._all_offers

    def rescan_offers(self):
        """Revisit the list in the opposite direction and merge new OCR results."""

        if self.description_omission is not DescriptionOmissionState.ON:
            return ()
        if not self._can_drag():
            return self.offers
        base_offers = (
            self._all_offers
            if self._all_offers is not None
            else self._scan_all_offers()
        )
        merged: dict = {}
        for offer in base_offers:
            key = self._offer_key(offer)
            if not key:
                continue
            existing = merged.get(key)
            if existing is None or self._offer_quality(offer) > self._offer_quality(existing):
                merged[key] = offer

        reached_top = False
        pages = 0
        for _page in range(self.max_scroll_pages):
            pages += 1
            snapshot = self._current_snapshot()
            before_image = self._list_image()
            self._merge_offers(merged, snapshot)
            self._drag_box(
                "task.alarm_skill.list",
                self.EDITABLE_LIST_BOX,
                direction="up",
            )
            after = self._wait_for_stable_view()
            after_image = self._list_image()
            self._merge_offers(merged, after)
            if self._same_list_view(
                snapshot,
                before_image,
                after,
                after_image,
            ):
                reached_top = True
                break
        if not reached_top:
            raise PageActionError(
                f"技能列表反向复查达到 {self.max_scroll_pages} 页上限，仍未到达顶部"
            )
        self._all_offers = tuple(merged.values())
        self._scanned_at_bottom = False
        self._event(
            "task.skill_selection.rescan_completed",
            "结局技能反向复查完成",
            pages=pages,
            offer_count=len(self._all_offers),
            reached_top=True,
            search_direction="up",
        )
        return self._all_offers

    def scan_skill_catalog_wheel(self, *, force: bool = False):
        """Explicit ending-skill list scroll scan; alarm flow keeps drag scanning."""

        if not force and self._wheel_catalog is not None:
            return self._wheel_catalog
        if force:
            self._scrollbar_controller = None
        if self.description_omission is not DescriptionOmissionState.ON:
            raise PageActionError("技能说明省略尚未处于 ON，不能执行列表滚动扫描")
        if not self._can_wheel():
            raise SkillListWheelUnsupported("当前执行器不支持技能列表滚动扫描")
        self.normalize_ending_skill_sort()
        config = self._wheel_config()
        session = self.reader.create_scan_session()
        wheel = self._create_scroll_controller(config)
        stillness = ListStillnessWaiter(
            self._capture_list_no_ocr,
            self._list_image,
            config=config,
            sleep=self._sleeper(),
        )
        self._last_stillness_waiter = stillness
        scanner = SkillListWheelScanner(
            session,
            wheel,
            stillness,
            self._observe_stable_list_page,
            self._list_image,
            config=config,
            event_log=getattr(self.observer, "event_log", None),
        )
        initial_observation = getattr(self, "observation", None)
        if (
            initial_observation is not None
            and getattr(initial_observation, "ocr", None) is None
        ):
            initial_observation = None
        try:
            catalog = scanner.scan(initial_observation=initial_observation)
        except Exception:
            self._wheel_catalog = None
            self._wheel_current_page_index = None
            self._wheel_scan_enabled = False
            self._scrollbar_controller = None
            raise
        current_index = catalog.pages[-1].page_index if catalog.pages else 0
        self._adopt_wheel_catalog(catalog, current_index)
        for page in catalog.pages:
            if page.skill_points_if_present is not None:
                self.skill_points = page.skill_points_if_present
                break
        if catalog.pages:
            self.decide_enabled = bool(catalog.pages[-1].decide_enabled)
        self._event(
            "task.skill_selection.wheel_catalog_ready",
            "结局技能列表目录缓存已建立",
            page_count=len(catalog.pages),
            offer_count=len(catalog.offers),
            reached_bottom=catalog.reached_bottom,
            diagnostics=dict(catalog.diagnostics),
        )
        return catalog

    def _match_skill_sort_template(self, template_name: str):
        matcher = getattr(self.observer, "template_matcher", None)
        template = self.ui_pack.templates.get(template_name)
        bgr = getattr(self.observation, "bgr", None)
        match = getattr(matcher, "match", None)
        if template is None or bgr is None or not callable(match):
            return None
        try:
            return match(bgr, template)
        except Exception:
            return None

    def _detect_skill_sort_order(self) -> tuple[str, float]:
        default_match = self._match_skill_sort_template(self.SORT_DEFAULT_TEMPLATE)
        if default_match is None or not bool(getattr(default_match, "matched", False)):
            return "", 0.0
        candidates: list[tuple[str, float]] = []
        for state, template_name in (
            ("ascending", self.SORT_ASCENDING_TEMPLATE),
            ("descending", self.SORT_DESCENDING_TEMPLATE),
        ):
            result = self._match_skill_sort_template(template_name)
            if result is None or not bool(getattr(result, "matched", False)):
                continue
            candidates.append((state, float(getattr(result, "score", 0.0) or 0.0)))
        if not candidates:
            return "", 0.0
        candidates.sort(key=lambda item: item[1], reverse=True)
        if len(candidates) > 1 and candidates[0][1] - candidates[1][1] < 0.03:
            return "", candidates[0][1]
        return candidates[0]

    def normalize_ending_skill_sort(self) -> str:
        """Normalize the ending-skill list to descending order before scanning.

        Sorting is a same-page action, so every click is followed by a fresh
        observation and template verification. At most two sort clicks are
        attempted; if the control cannot be verified, the current page is kept
        for the wheel scanner to accept or reject through its normal integrity
        checks.
        """

        required_templates = (
            self.SORT_DEFAULT_TEMPLATE,
            self.SORT_ASCENDING_TEMPLATE,
            self.SORT_DESCENDING_TEMPLATE,
        )
        if any(name not in self.ui_pack.templates for name in required_templates):
            self._event(
                "task.skill_selection.sort_unavailable",
                "当前素材包缺少排序按钮紧裁模板，保留当前排序进入扫描",
            )
            return "unavailable"
        if self.description_omission is not DescriptionOmissionState.ON:
            return "skipped"

        previous_state, previous_score = self._detect_skill_sort_order()
        if not previous_state:
            self._event(
                "task.skill_selection.sort_unconfirmed",
                "未能确认技能列表排序按钮状态，保留当前排序进入扫描",
                score=round(previous_score, 4),
            )
            return "unconfirmed"
        if previous_state == self.SORT_TARGET_STATE:
            self._event(
                "task.skill_selection.sort_normalized",
                "结局技能列表已处于降順排序",
                previous_state=previous_state,
                final_state=previous_state,
                clicks=0,
                score=round(previous_score, 4),
            )
            return previous_state

        x, y = self.ui_pack.point(
            "task.skill_selection.sort_order",
            (0.412236, 0.776365),
        )
        state = previous_state
        score = previous_score
        for attempt in range(1, 3):
            self._click_normalized_in_place(
                x,
                y,
                action_id="task.skill_selection.sort_order",
                label="切换结局技能排序方向",
            )
            if self.page_kind != PageKind.SKILL_SELECTION:
                raise PageActionError("切换结局技能排序后离开了技能选择页")
            state, score = self._detect_skill_sort_order()
            for _settle in range(2):
                if state != previous_state:
                    break
                self._sleeper()(0.2)
                self._refresh_observation()
                state, score = self._detect_skill_sort_order()
            snapshot = self._current_snapshot()
            if snapshot.description_omission is not DescriptionOmissionState.ON:
                raise PageActionError("切换结局技能排序后技能说明省略未保持开启")
            if state == self.SORT_TARGET_STATE:
                self._event(
                    "task.skill_selection.sort_normalized",
                    "已将结局技能列表排序校准为降順",
                    previous_state=previous_state,
                    final_state=state,
                    clicks=attempt,
                    score=round(score, 4),
                )
                return state
            if state != "ascending":
                break

        self._event(
            "task.skill_selection.sort_failed",
            "切换结局技能排序后仍未确认降順状态",
            previous_state=previous_state,
            final_state=state or "unknown",
            clicks=attempt,
            score=round(score, 4),
        )
        raise PageActionError("无法将结局技能列表排序校准为降順")

    def refresh_offers(self, previous_offers=()):
        """Re-read the current page and merge it over the last known offers."""

        if self.description_omission is not DescriptionOmissionState.ON:
            return ()
        self._refresh_observation()
        snapshot = self._current_snapshot()
        self._offers_before_scan = snapshot.offers
        merged = {}
        for offer in previous_offers or ():
            key = self._offer_key(offer)
            if key:
                merged[key] = offer
        for row in snapshot.offer_rows:
            key = self._offer_key(row.offer)
            if key:
                merged[key] = row.offer
        self._all_offers = tuple(merged.values())
        self._scanned_at_bottom = False
        self._event(
            "task.skill_selection.refreshed",
            "已刷新当前技能页状态",
            visible_offer_count=len(snapshot.offer_rows),
            merged_offer_count=len(self._all_offers),
            skill_points=snapshot.skill_points,
        )
        return self._all_offers

    def refresh_all_offers(self):
        """Discard stale row states and rescan the complete skill list."""

        if self.description_omission is not DescriptionOmissionState.ON:
            return ()
        if self._wheel_scan_enabled:
            offers = self.scan_skill_catalog_wheel(force=True).offers
            self._event(
                "task.skill_selection.wheel_full_refresh_completed",
                "已通过列表滚动重新扫描完整技能列表",
                offer_count=len(offers),
            )
            return offers
        if not self._can_drag():
            return self.offers
        self._all_offers = None
        self._scanned_at_bottom = False
        offers = self._scan_all_offers()
        self._event(
            "task.skill_selection.full_refresh_completed",
            "已完整刷新技能列表状态",
            offer_count=len(offers),
        )
        return offers

    @property
    def offers(self):
        if self._wheel_catalog is not None:
            return self._wheel_catalog.offers
        return self._scan_all_offers()

    def enable_description_omission(self) -> SkillSelectionPage:
        x, y = self.ui_pack.point(
            "task.skill_selection.description_toggle",
            (0.155, 0.782),
        )
        self._click_normalized_in_place(
            x,
            y,
            action_id="task.skill_selection.enable_description_omission",
            label="开启技能说明省略",
        )
        # The toggle expands/compacts the list in place. Page kind and substate
        # both remain SKILL_SELECTION, so waiting for a page change would always
        # time out even though the click succeeded.
        snapshot = self._current_snapshot()
        self._offers_before_scan = snapshot.offers
        self._all_offers = None
        self._scanned_at_bottom = False
        return self

    def _select_visible_targets(
        self,
        unresolved: set[str],
        *,
        action_id: str,
        skipped: dict[str, str] | None = None,
    ) -> list[str]:
        selected: list[str] = []
        skipped = skipped if skipped is not None else {}
        while unresolved:
            snapshot = self._current_snapshot()
            rows_by_id = self._known_rows_by_id(snapshot)
            visible_targets = [
                skill_id
                for skill_id in sorted(unresolved)
                if skill_id in rows_by_id
            ]
            if not visible_targets:
                break
            already_selected = [
                skill_id
                for skill_id in visible_targets
                if rows_by_id[skill_id].offer.selected
            ]
            if already_selected:
                for skill_id in already_selected:
                    unresolved.discard(skill_id)
                    selected.append(skill_id)
                continue
            clickable = [
                skill_id
                for skill_id in visible_targets
                if rows_by_id[skill_id].select_enabled
            ]
            if not clickable:
                details = ", ".join(
                    f"{rows_by_id[skill_id].offer.name}({rows_by_id[skill_id].offer.price}pt)"
                    for skill_id in visible_targets
                )
                self._event(
                    "task.skill_selection.select_button_disabled",
                    "目标技能的 + 按钮为灰色，已跳过",
                    targets=details,
                    decide_enabled=snapshot.decide_enabled,
                )
                for skill_id in visible_targets:
                    unresolved.discard(skill_id)
                    skipped[skill_id] = "button_disabled"
                continue
            target = sorted(
                clickable,
                key=lambda skill_id: rows_by_id[skill_id].select_point[1],
                reverse=True,
            )[0]
            row = rows_by_id[target]
            if not self._click_and_verify_select(target, row, action_id=action_id):
                self._event(
                    "task.skill_selection.select_skipped",
                    f"点击技能「{row.offer.name}」后未确认选中，已跳过",
                    skill_id=target,
                    skill_name=row.offer.name,
                    price=row.offer.price,
                )
                unresolved.discard(target)
                skipped[target] = "unverified"
                continue
            unresolved.discard(target)
            selected.append(target)
        return selected

    @staticmethod
    def _known_rows_by_id(snapshot) -> dict:
        rows_by_id: dict = {}
        for row in snapshot.offer_rows:
            if row.offer.owned:
                continue
            skill_id = row.offer.skill_id or match_key(row.offer.name)
            if skill_id and skill_id not in rows_by_id:
                rows_by_id[skill_id] = row
        return rows_by_id

    def _selection_evidence(
        self,
        before_snapshot,
        before_row,
        target_id: str,
        current_snapshot,
    ) -> str:
        current_row = self._known_rows_by_id(current_snapshot).get(target_id)
        if current_row is not None:
            if current_row.offer.selected:
                return "selected_marker"
            if before_row.select_enabled and not current_row.select_enabled:
                return "select_button_disabled"
        if (
            before_snapshot.skill_points is not None
            and current_snapshot.skill_points is not None
            and current_snapshot.skill_points < before_snapshot.skill_points
        ):
            return "skill_points_decreased"
        if not before_snapshot.decide_enabled and current_snapshot.decide_enabled:
            return "decide_button_enabled"
        return ""

    def _click_and_verify_select(self, target_id: str, row, *, action_id: str) -> bool:
        before_snapshot = self._current_snapshot()
        before_row = self._known_rows_by_id(before_snapshot).get(target_id) or row
        if before_row.offer.selected:
            return True
        for attempt in range(1, 3):
            if not before_row.select_enabled:
                return False
            point = before_row.select_point
            self._click_normalized_without_refresh(
                point[0],
                point[1],
                action_id=action_id,
                label=f"学习技能：{before_row.offer.name}",
            )
            evidence = ""
            latest = self._current_snapshot()
            for _ in range(2):
                self._refresh_observation()
                latest = self._current_snapshot()
                evidence = self._selection_evidence(
                    before_snapshot,
                    before_row,
                    target_id,
                    latest,
                )
                if evidence:
                    break
            if evidence:
                self._event(
                    "task.skill_selection.select_verified",
                    f"已确认选中技能：{before_row.offer.name}",
                    skill_id=target_id,
                    skill_name=before_row.offer.name,
                    price=before_row.offer.price,
                    point=[round(point[0], 6), round(point[1], 6)],
                    evidence=evidence,
                    attempt=attempt,
                )
                return True
            current_row = self._known_rows_by_id(self._current_snapshot()).get(target_id)
            if current_row is None:
                return False
            if current_row.offer.selected:
                return True
            if not current_row.select_enabled:
                return False
            before_row = current_row
        return False

    def acquire(self, skill_ids: Sequence[str]) -> TaskPage:
        page, _report = self.acquire_with_report(skill_ids)
        return page

    def acquire_with_report(
        self,
        skill_ids: Sequence[str],
        *,
        start_from_current: bool = False,
    ) -> tuple[TaskPage, SkillAcquireReport]:
        if self.description_omission is not DescriptionOmissionState.ON:
            raise PageActionError("技能说明省略尚未处于 ON，不能读取紧凑列表并批量学习")
        requested = tuple(
            dict.fromkeys(
                str(skill_id)
                for skill_id in skill_ids
                if str(skill_id or "").strip()
            )
        )
        report = SkillAcquireReport(requested_ids=requested)
        unresolved = set(requested)
        if not unresolved:
            self.last_acquire_report = report
            return self, report

        use_current_bottom = bool(start_from_current and self._scanned_at_bottom)
        direction = "up" if use_current_bottom else "down"
        self._all_offers = None
        self._scanned_at_bottom = False
        if not use_current_bottom and self._can_drag():
            self._scroll_to_top()
        selected_ids: list[str] = []
        reached_edge = False
        for _ in range(self.max_scroll_pages):
            selected_ids.extend(
                self._select_visible_targets(
                    unresolved,
                    action_id="task.skill_selection.select",
                    skipped=report.skipped,
                )
            )
            if not unresolved:
                break
            if not self._can_drag():
                break
            before_drag = self._current_snapshot()
            before_image = self._list_image()
            self._drag_box(
                "task.alarm_skill.list",
                self.EDITABLE_LIST_BOX,
                direction=direction,
            )
            after = self._wait_for_stable_view()
            after_image = self._list_image()
            if self._same_list_view(
                before_drag,
                before_image,
                after,
                after_image,
            ):
                reached_edge = True
                break

        report.selected_ids = tuple(selected_ids)
        report.reached_edge = reached_edge
        report.search_direction = direction
        for skill_id in sorted(unresolved):
            report.skipped.setdefault(
                skill_id,
                "not_found" if (reached_edge or not self._can_drag()) else "search_limit",
            )
        if report.skipped:
            self._event(
                "task.skill_selection.targets_skipped",
                "部分目标技能未找到或当前不可学习，已跳过并继续",
                requested_ids=list(requested),
                selected_ids=list(selected_ids),
                skipped=dict(report.skipped),
                reached_edge=reached_edge,
                search_direction=direction,
            )
        self.last_acquire_report = report

        if not self.decide_enabled:
            if not selected_ids:
                self._event(
                    "task.skill_selection.nothing_selected",
                    "本批没有可学习的技能，未点击决定",
                    requested_ids=list(requested),
                    skipped=dict(report.skipped),
                )
                return self, report
            latest = self._wait_for_stable_view(
                reference=self._current_snapshot(),
                max_attempts=3,
            )
            if not latest.decide_enabled:
                self._event(
                    "task.skill_selection.decide_disabled",
                    "技能已选但决定按钮仍为灰色，未点击决定",
                    skill_ids=list(selected_ids),
                    skill_points=self.skill_points,
                )
                raise PageActionError("技能已选但决定按钮仍为灰色，未点击决定")

        page = self._click_pack_or_default(
            "task.skill_selection.decide",
            (0.358, 0.945),
            "task.skill_selection.decide",
            "确认本批已选技能",
        )
        if page.page_kind == PageKind.SKILL_ACQUIRE_CONFIRM:
            page = cast(SkillAcquireConfirmPage, page).confirm_acquire()
        if page.page_kind == PageKind.SKILL_ACQUIRE_COMPLETE:
            page = cast(SkillAcquireCompletePage, page).close()
        self._scanned_at_bottom = False
        return page, report

    def _cached_target_occurrence(self, catalog, skill_id: str):
        pages = catalog.pages_for_skill(skill_id)
        current = self._wheel_current_page_index
        entry = catalog.by_id.get(skill_id)
        if entry is None or entry.offer.select_enabled is False:
            return None
        candidates: list[tuple[int, int, SkillListPageSnapshot]] = []
        for page_index in pages:
            if page_index < 0 or page_index >= len(catalog.pages):
                continue
            page = catalog.pages[page_index]
            for row in page.confirmed_rows:
                if row.identity.skill_id != skill_id:
                    continue
                if row.candidate.owned_if_present:
                    continue
                distance = abs(page_index - current) if current is not None else page_index
                candidates.append((distance, -page_index, page))
                break
        if not candidates:
            return None
        return min(candidates, key=lambda item: (item[0], item[1]))[2]

    def _navigate_to_cached_page(self, target_index: int) -> bool:
        catalog = self._wheel_catalog
        if (
            catalog is None
            or self._wheel_current_page_index is None
            or target_index < 0
            or target_index >= len(catalog.pages)
        ):
            return False
        current_index = int(self._wheel_current_page_index)
        current_image = (
            self._wheel_current_list_image
            if self._wheel_current_list_image is not None
            else self._list_image()
        )
        observed_current = PageAnchorVerifier.identify(
            catalog.pages,
            current_image,
            near_index=current_index,
        )
        if observed_current is not None:
            current_index = int(observed_current.page_index)
            self._wheel_current_page_index = current_index
        if current_index == target_index:
            page = catalog.pages[target_index]
            if PageAnchorVerifier.matches(page, current_image):
                return True
            _still, image = self._wait_for_list_still()
            self._wheel_current_list_image = image
            return PageAnchorVerifier.matches(page, image)
        if self._uses_scrollbar_drag():
            target_page = catalog.pages[target_index]
            target_position = getattr(target_page, "scroll_position", None)
            if target_position is not None:
                controller = self._new_scrollbar_controller()
                controller.drag_to_position(float(target_position))
                _still, image = self._wait_for_list_still()
                self._wheel_current_list_image = image
                matched = PageAnchorVerifier.identify(
                    catalog.pages,
                    image,
                    near_index=target_index,
                )
                if matched is not None:
                    current_index = int(matched.page_index)
                    self._wheel_current_page_index = current_index
                    if current_index == target_index:
                        return PageAnchorVerifier.matches(target_page, image)
        sign = 1 if target_index > current_index else -1
        attempts = abs(target_index - current_index) + 3
        latest_image = None
        while current_index != target_index and attempts > 0:
            attempts -= 1
            before = current_index
            direction = "down" if sign > 0 else "up"
            self._wheel_step(direction)
            _still, image = self._wait_for_list_still()
            latest_image = image
            self._wheel_current_list_image = image
            expected = before + sign
            matched = PageAnchorVerifier.identify(
                catalog.pages,
                image,
                near_index=expected,
            )
            if matched is None:
                return False
            current_index = int(matched.page_index)
            self._wheel_current_page_index = current_index
            if (target_index - current_index) * sign < 0:
                return False
        if current_index != target_index:
            return False
        return PageAnchorVerifier.matches(
            catalog.pages[target_index],
            latest_image
            if latest_image is not None
            else (
                self._wheel_current_list_image
                if self._wheel_current_list_image is not None
                else self._list_image()
            ),
        )

    def revalidate_cached_skill_buttons(
        self,
        skill_ids: Sequence[str],
    ) -> tuple[str, ...]:
        """Refresh cached + button state with OCR-free page navigation.

        Ending upgrades can become clickable only after their prerequisite has
        been learned. Rechecking that target page avoids a full catalog rescan
        while still rejecting a stale disabled-button assumption.
        """

        catalog = self._wheel_catalog
        if catalog is None or self._wheel_current_page_index is None:
            raise SkillListCacheNavigationError("技能列表滚动缓存尚未建立")
        active_ids: list[str] = []
        for skill_id in dict.fromkeys(str(item) for item in skill_ids if str(item or "").strip()):
            entry = catalog.by_id.get(skill_id)
            if entry is None or entry.offer.owned:
                continue
            current = int(self._wheel_current_page_index)
            candidates: list[tuple[int, int, SkillListPageSnapshot, ScannedSkillRow]] = []
            for page_index in catalog.pages_for_skill(skill_id):
                if page_index < 0 or page_index >= len(catalog.pages):
                    continue
                page = catalog.pages[page_index]
                for row in page.confirmed_rows:
                    if row.identity.skill_id == skill_id and not row.candidate.owned_if_present:
                        candidates.append(
                            (
                                abs(page_index - current),
                                -page_index,
                                page,
                                row,
                            )
                        )
                        break
            if not candidates:
                continue
            _distance, _negative_index, page, row = min(
                candidates,
                key=lambda item: (item[0], item[1]),
            )
            if not self._navigate_to_cached_page(page.page_index):
                raise SkillListCacheNavigationError(
                    f"无法通过视觉锚点复查升级技能页：{page.page_index}"
                )
            still_observation, _image = self._wait_for_list_still()
            if not PageAnchorVerifier.matches(page, _image):
                raise SkillListCacheNavigationError(
                    f"复查升级技能时页面锚点失效：{page.page_index}"
                )
            if still_observation.bgr is None:
                raise SkillListCacheNavigationError("复查按钮状态时缺少稳定截图")
            self._wheel_current_list_image = _image
            enabled = bool(
                select_button_active(
                    still_observation.bgr,
                    row.state.select_point,
                    layout=self.reader.layout,
                )
            )
            old = entry.offer
            update = SkillOffer(
                skill_id=old.skill_id,
                name=old.name,
                hint_level=old.hint_level,
                price=old.price,
                available=bool(not old.owned and old.price > 0),
                owned=old.owned,
                selected=old.selected,
                select_enabled=enabled,
            )
            self._wheel_catalog = update_catalog_offers(
                self._wheel_catalog,
                (update,),
            )
            catalog = self._wheel_catalog
            if enabled:
                active_ids.append(skill_id)
        return tuple(active_ids)

    @staticmethod
    def _legacy_row_from_scanned(row, *, price: int | None = None) -> SkillOfferRow:
        offer = row.state.offer
        if price is not None:
            offer = SkillOffer(
                skill_id=offer.skill_id,
                name=offer.name,
                hint_level=offer.hint_level,
                price=int(price),
                available=offer.available,
                owned=offer.owned,
                selected=offer.selected,
                select_enabled=offer.select_enabled,
            )
        return SkillOfferRow(
            offer=offer,
            click_point=row.state.click_point,
            select_point=row.state.select_point,
            select_enabled=row.state.select_enabled,
        )

    def acquire_with_report_cached(
        self,
        skill_ids: Sequence[str],
        *,
        start_from_current: bool = True,
    ) -> tuple[TaskPage, SkillAcquireReport]:
        """Ending-skill batch acquisition through verified cached list pages."""

        if self.description_omission is not DescriptionOmissionState.ON:
            raise PageActionError("技能说明省略尚未处于 ON，不能使用缓存批量学习")
        if self._wheel_catalog is None or self._wheel_current_page_index is None:
            raise SkillListCacheNavigationError("技能列表滚动缓存尚未建立")
        if not start_from_current and not self._navigate_to_cached_page(0):
            raise SkillListCacheNavigationError("无法通过视觉锚点回到缓存列表顶部")
        catalog = self._wheel_catalog
        requested = tuple(
            dict.fromkeys(
                str(skill_id)
                for skill_id in skill_ids
                if str(skill_id or "").strip()
            )
        )
        report = SkillAcquireReport(requested_ids=requested)
        if not requested:
            self.last_acquire_report = report
            return self, report

        selected_ids: list[str] = []
        grouped: dict[int, list[tuple[str, ScannedSkillRow, int]]] = {}
        for skill_id in requested:
            entry = catalog.by_id.get(skill_id)
            if entry is None:
                report.skipped[skill_id] = "not_found"
                continue
            if entry.offer.selected:
                selected_ids.append(skill_id)
                continue
            if entry.offer.owned:
                report.skipped[skill_id] = "already_owned"
                continue
            if int(entry.offer.price or 0) <= 0:
                report.skipped[skill_id] = "price_unavailable"
                continue
            page = self._cached_target_occurrence(catalog, skill_id)
            if page is None:
                report.skipped[skill_id] = "button_disabled"
                continue
            row = next(
                row
                for row in page.confirmed_rows
                if row.identity.skill_id == skill_id
            )
            grouped.setdefault(page.page_index, []).append(
                (skill_id, row, int(entry.offer.price))
            )

        current_index = int(self._wheel_current_page_index)
        page_order = sorted(
            grouped,
            key=lambda page_index: (abs(page_index - current_index), -page_index),
        )
        verified_pages = 0
        for page_index in page_order:
            if not grouped[page_index]:
                continue
            ordered_targets = sorted(
                grouped[page_index],
                key=lambda item: (
                    -float(item[1].candidate.select_point[1]),
                    item[0],
                ),
            )
            budget = self.skill_points
            planned: list[tuple[str, ScannedSkillRow, int]] = []
            for skill_id, row, price in ordered_targets:
                if budget is not None and price > budget:
                    report.skipped[skill_id] = "insufficient_points"
                    continue
                planned.append((skill_id, row, price))
                if budget is not None:
                    budget -= price
            if not planned:
                continue
            if not self._navigate_to_cached_page(page_index):
                raise SkillListCacheNavigationError(
                    f"无法通过视觉锚点确认缓存技能页：{page_index}"
                )
            before_points = self.skill_points
            clicked: list[tuple[str, ScannedSkillRow, int]] = []
            for skill_id, row, price in planned:
                point = row.state.select_point
                self._click_normalized_without_refresh(
                    point[0],
                    point[1],
                    action_id="task.skill_selection.select",
                    label=f"学习技能：{row.identity.display_name}",
                )
                self._sleep_after_motion()
                clicked.append((skill_id, row, price))
            if not clicked:
                continue

            still_observation, _still_image = self._wait_for_list_still()
            after_observation = self._observe_stable_list_page(still_observation)
            verification_session = self.reader.create_scan_session()
            after_page = verification_session.parse_page(
                after_observation,
                page_index,
                allow_price_fallback=False,
                allow_price_cache=False,
            )
            verified_pages += 1
            self.decide_enabled = bool(after_page.decide_enabled)
            after_rows = {
                row.identity.skill_id: row for row in after_page.confirmed_rows
            }
            after_points = after_page.skill_points_if_present
            expected_total = sum(price for _sid, _row, price in clicked)
            points_drop = (
                int(before_points) - int(after_points)
                if before_points is not None and after_points is not None
                else None
            )
            points_prove_batch = bool(
                points_drop is not None
                and points_drop == expected_total
                and after_page.decide_enabled
            )
            verified_here: list[tuple[str, ScannedSkillRow, int]] = []
            for skill_id, original_row, price in clicked:
                after_row = after_rows.get(skill_id)
                if (
                    after_row is not None
                    and after_row.state.offer.selected
                ) or points_prove_batch:
                    verified_here.append((skill_id, original_row, price))
                    continue
                self.observation = after_observation
                fallback_row = (
                    self._legacy_row_from_scanned(after_row)
                    if after_row is not None
                    else self._legacy_row_from_scanned(original_row, price=price)
                )
                if self._click_and_verify_select(
                    skill_id,
                    fallback_row,
                    action_id="task.skill_selection.select",
                ):
                    verified_here.append((skill_id, original_row, price))
                else:
                    report.skipped[skill_id] = "unverified"
            for skill_id, _row, _price in verified_here:
                if skill_id not in selected_ids:
                    selected_ids.append(skill_id)
            visible_updates = [row.state.offer for row in after_page.confirmed_rows]
            if visible_updates:
                self._wheel_catalog = update_catalog_offers(
                    self._wheel_catalog,
                    visible_updates,
                )
            if after_points is not None:
                self.skill_points = int(after_points)
            elif before_points is not None:
                verified_price = sum(price for _sid, _row, price in verified_here)
                self.skill_points = max(0, int(before_points) - verified_price)
            catalog = self._wheel_catalog

        report.selected_ids = tuple(selected_ids)
        report.search_direction = "cached"
        if not report.selected_ids:
            self.last_acquire_report = report
            self._event(
                "task.skill_selection.nothing_selected",
                "缓存批量没有可学习的技能，未点击决定",
                requested_ids=list(requested),
                skipped=dict(report.skipped),
                verified_pages=verified_pages,
            )
            return self, report
        if not self.decide_enabled:
            still_observation, _image = self._wait_for_list_still()
            refreshed = self._observe_stable_list_page(still_observation)
            refreshed_page = self.reader.create_scan_session().parse_page(
                refreshed,
                int(self._wheel_current_page_index or 0),
                allow_price_fallback=False,
                allow_price_cache=False,
            )
            self.decide_enabled = bool(refreshed_page.decide_enabled)
        if not self.decide_enabled:
            self._event(
                "task.skill_selection.decide_disabled",
                "缓存批次已选技能但决定按钮仍为灰色，未点击决定",
                skill_ids=list(report.selected_ids),
                skill_points=self.skill_points,
            )
            raise PageActionError("技能已选但决定按钮仍为灰色，未点击决定")

        page = self._click_pack_or_default(
            "task.skill_selection.decide",
            (0.358, 0.945),
            "task.skill_selection.decide",
            "确认本批已选技能",
        )
        if page.page_kind == PageKind.SKILL_ACQUIRE_CONFIRM:
            page = cast(SkillAcquireConfirmPage, page).confirm_acquire()
        if page.page_kind == PageKind.SKILL_ACQUIRE_COMPLETE:
            page = cast(SkillAcquireCompletePage, page).close()
        confirmed_catalog = self._wheel_catalog or catalog
        updates: list[SkillOffer] = []
        for skill_id in report.selected_ids:
            entry = confirmed_catalog.by_id.get(skill_id)
            if entry is None:
                continue
            old = entry.offer
            updates.append(
                SkillOffer(
                    skill_id=old.skill_id,
                    name=old.name,
                    hint_level=old.hint_level,
                    price=old.price,
                    available=False,
                    owned=True,
                    selected=False,
                    select_enabled=False,
                )
            )
        confirmed_catalog = update_catalog_offers(confirmed_catalog, updates)
        self._wheel_catalog = confirmed_catalog
        adopt = getattr(page, "_adopt_wheel_catalog", None)
        if callable(adopt):
            adopt(
                confirmed_catalog,
                int(self._wheel_current_page_index or 0),
            )
            if self.skill_points is not None:
                page.skill_points = self.skill_points
        if (
            page is not self
            and hasattr(page, "_scrollbar_controller")
            and getattr(page, "_scrollbar_controller", None) is None
        ):
            page._scrollbar_controller = self._scrollbar_controller
        self._event(
            "task.skill_selection.cached_acquire_completed",
            "已通过缓存页面完成结局技能批次学习",
            requested_ids=list(requested),
            selected_ids=list(report.selected_ids),
            skipped=dict(report.skipped),
            verified_pages=verified_pages,
            skill_points=self.skill_points,
        )
        self.last_acquire_report = report
        return page, report

    def leave_without_learning(self) -> AlarmDialogPage:
        return cast(
            AlarmDialogPage,
            self._click_ocr_text(
                ("戻る",),
                action_id="task.skill_selection.leave",
                label="不学习技能并返回",
                fallback_point="task.skill_selection.back",
            ),
        )

    def open_skill_set_selection(self) -> SkillSetSelectionPage:
        match = self._match_template(self.SKILL_SET_BUTTON_TEMPLATE)
        if match is None or not bool(getattr(match, "matched", False)):
            raise PageActionError("未识别到结局技能页的“スキルセット”按钮")
        x, y = match.normalized_center
        return cast(
            SkillSetSelectionPage,
            self._click_normalized(
                float(x),
                float(y),
                action_id="task.skill_selection.open_skill_set",
                label="打开结局技能预设组选择",
                accepted_page_kinds=(PageKind.SKILL_SET_SELECTION,),
            ),
        )

    def back_to_completion_confirm(self) -> CompletionConfirmPage:
        return cast(
            CompletionConfirmPage,
            self._click_ocr_text(
                ("戻る",),
                action_id="task.skill_selection.back_to_completion",
                label="返回育成完了确认",
                fallback_point="task.skill_selection.back",
            ),
        )


class AwakeningSelectionPageAdapter(TaskPageAdapterBase, AwakeningSelectionPage):
    def __init__(
        self,
        observation: TaskScreenObservation,
        classification: PageClassification,
        source: TaskPageSource,
        observer,
        click_executor,
        ui_pack: UiPack,
    ) -> None:
        super().__init__(
            observation,
            classification,
            source,
            observer,
            click_executor,
            ui_pack,
        )
        self.reader = AwakeningSelectionReader()
        snapshot = self.reader.read(observation)
        self.context = snapshot.context
        self._options = snapshot.options
        self._click_points = dict(snapshot.click_points)
        self.max_scroll_pages = 8

    @property
    def evolution_options(self):
        return self._options

    def select_evolution_option(self, option_key: str) -> None:
        key = match_key(option_key)
        option = next(
            (
                item
                for item in self._options
                if key
                and key
                in {
                    match_key(item.key),
                    match_key(item.label),
                    match_key(item.key or item.label),
                }
            ),
            None,
        )
        if option is None:
            raise PageActionError(f"觉醒选择页未找到进化选项：{option_key}")
        point = self._click_points.get(option.key) or self._click_points.get(match_key(option_key))
        if point is None:
            raise PageActionError(f"觉醒选择页缺少进化选项点击位置：{option_key}")
        self._before_action()
        self.click_executor.click(
            NormalizedPoint(point[0], point[1]),
            action_id="task.awakening.select_evolution",
            label=f"选择技能进化：{option.label}",
            expected_page=self.page_kind,
        )

    def _view_signature(self) -> tuple[tuple[str, str], ...]:
        snapshot = self.reader.read(self.observation)
        return tuple((match_key(item.label), item.state) for item in snapshot.options)

    def _scroll_to_top(self) -> None:
        previous: tuple[tuple[str, str], ...] | None = None
        for _ in range(self.max_scroll_pages):
            signature = self._view_signature()
            if signature == previous:
                return
            previous = signature
            self._drag_box(
                "task.awakening.options",
                (0.135, 0.10, 0.31, 0.56),
                direction="up",
            )

    def select_no_evolution(self) -> bool:
        self._scroll_to_top()
        found = False
        previous: tuple[tuple[str, str], ...] | None = None
        for _ in range(self.max_scroll_pages):
            snapshot = self.reader.read(self.observation)
            negatives = [item for item in snapshot.options if item.is_negative]
            if negatives:
                found = True
            for option in negatives:
                if option.state == "selected":
                    continue
                point = snapshot.click_points.get(option.key)
                if point is None:
                    continue
                self._click_normalized_in_place(
                    point[0],
                    point[1],
                    action_id="task.awakening.select_no_evolution",
                    label=f"选择不进化：{option.label}",
                )
            signature = self._view_signature()
            if signature == previous:
                break
            previous = signature
            self._drag_box(
                "task.awakening.options",
                (0.135, 0.10, 0.31, 0.56),
                direction="down",
            )
        return found

    def submit(self) -> TaskPage:
        return self._click_pack_or_default(
            "task.awakening.selection.decide",
            (0.358, 0.945),
            "task.awakening.submit",
            "提交技能进化选择",
        )


class FactorSelectionPageAdapter(TaskPageAdapterBase, FactorSelectionPage):
    def __init__(
        self,
        observation: TaskScreenObservation,
        classification: PageClassification,
        source: TaskPageSource,
        observer,
        click_executor,
        ui_pack: UiPack,
    ) -> None:
        super().__init__(
            observation,
            classification,
            source,
            observer,
            click_executor,
            ui_pack,
        )
        self.reader = FactorSelectionReader()
        self._options = {item.factor_id: item for item in self.reader.read(observation)}

    def is_factor_selectable(self, factor_id: str) -> bool:
        option = specified_factor_option(factor_id)
        canonical = option.factor_id if option is not None else str(factor_id or "").strip()
        row = self._options.get(canonical)
        return bool(row is not None and row.selectable)

    def select_factor(self, factor_id: str) -> FactorConfirmPage:
        option = specified_factor_option(factor_id)
        canonical = option.factor_id if option is not None else str(factor_id or "").strip()
        row = self._options.get(canonical)
        if row is None:
            raise PageActionError(f"因子选择页未找到指定因子：{factor_id}")
        if not row.selectable:
            raise PageActionError(f"指定因子当前不可选择：{row.name}")
        self._click_normalized_in_place(
            row.click_point[0],
            row.click_point[1],
            action_id="task.factor_selection.select",
            label=f"选择指定因子：{row.name}",
        )
        return cast(
            FactorConfirmPage,
            self._click_pack_or_default(
                "task.factor.selection.decide",
                (0.358, 0.940),
                "task.factor_selection.decide",
                "确认指定因子选择",
            ),
        )


class RegainedFactorPageAdapter(TaskPageAdapterBase, RegainedFactorPage):
    LIST_BOX_NAME = "task.regained_factor.list"
    LIST_BOX_DEFAULT = (0.135, 0.14, 0.31, 0.64)

    def __init__(
        self,
        observation: TaskScreenObservation,
        classification: PageClassification,
        source: TaskPageSource,
        observer,
        click_executor,
        ui_pack: UiPack,
        *,
        factor_ids_by_name: Mapping[str, str] | None = None,
        max_scroll_pages: int = 12,
        max_candidate_groups: int = 8,
    ) -> None:
        super().__init__(
            observation,
            classification,
            source,
            observer,
            click_executor,
            ui_pack,
        )
        self.reader = RegainedFactorReader(factor_ids_by_name=factor_ids_by_name)
        self.max_scroll_pages = max(1, int(max_scroll_pages))
        self.max_candidate_groups = max(1, int(max_candidate_groups))
        self._candidate_order: list[str] = []

    def _snapshot(self):
        return self.reader.read(self.observation)

    def _wait_for_selection_snapshot(self):
        timeout = max(
            1.0,
            float(getattr(self.source, "unknown_page_timeout_seconds", 30.0) or 30.0),
        )
        poll_interval = max(
            0.2,
            min(
                1.0,
                float(
                    getattr(
                        self.source,
                        "unknown_page_poll_interval_seconds",
                        0.5,
                    )
                    or 0.5
                ),
            ),
        )
        deadline = time.monotonic() + timeout
        waits = 0
        while True:
            snapshot = self._snapshot()
            if snapshot.mode == "selection" and snapshot.candidate_id:
                return snapshot
            if snapshot.mode == "confirm" or time.monotonic() >= deadline:
                return snapshot
            waits += 1
            checkpoint = getattr(self.source, "_checkpoint", None)
            if callable(checkpoint):
                checkpoint("task_page_source:regained_factor_loading")
            sleeper = getattr(self.source, "sleep", None)
            if callable(sleeper):
                sleeper(poll_interval)
            else:
                time.sleep(poll_interval)
            self._refresh_observation()

    def _ensure_selection_page(self) -> None:
        snapshot = self._snapshot()
        if snapshot.mode == "entry":
            self._click_default_in_place(
                "task.regained_factor.entry_next",
                (0.289, 0.656),
                "task.regained_factor.entry_next",
                "进入再获得因子选择列表",
            )
            snapshot = self._wait_for_selection_snapshot()
        if snapshot.mode == "confirm":
            raise PageActionError("当前已处于再获得因子确认页面，不能重新扫描候选组")
        if snapshot.mode != "selection" or not snapshot.candidate_id:
            raise PageActionError("未能识别再获得因子候选组列表")

    def _scan_current_group(self, candidate_id: str) -> FactorCandidate:
        factors = []
        seen: set[str] = set()
        previous_keys: tuple[str, ...] | None = None
        for _ in range(self.max_scroll_pages):
            snapshot = self._snapshot()
            if snapshot.candidate_id and snapshot.candidate_id != candidate_id:
                break
            added = False
            for value in snapshot.factors:
                key = match_key(f"{value.factor_type.value}:{value.factor_id}:{value.name}")
                if key and key not in seen:
                    seen.add(key)
                    factors.append(value)
                    added = True
            keys = tuple(snapshot.row_keys)
            if previous_keys is not None and keys == previous_keys:
                break
            previous_keys = keys
            if not added and factors:
                break
            self._drag_box(
                self.LIST_BOX_NAME,
                self.LIST_BOX_DEFAULT,
                direction="down",
            )
        return FactorCandidate(candidate_id=candidate_id, factors=factors)

    def scan_candidates(self) -> Sequence[FactorCandidate]:
        self._ensure_selection_page()
        candidates: list[FactorCandidate] = []
        seen_candidates: set[str] = set()
        for _ in range(self.max_candidate_groups):
            snapshot = self._snapshot()
            candidate_id = snapshot.candidate_id or f"regained_{len(candidates) + 1}"
            if candidate_id in seen_candidates:
                break
            seen_candidates.add(candidate_id)
            self._candidate_order.append(candidate_id)
            candidates.append(self._scan_current_group(candidate_id))
            self._click_default_in_place(
                "task.regained_factor.next_candidate",
                (0.419, 0.120),
                "task.regained_factor.next_candidate",
                "切换到下一个再获得因子候选组",
            )
            next_snapshot = self._wait_for_selection_snapshot()
            if not next_snapshot.candidate_id or next_snapshot.candidate_id in seen_candidates:
                break
        if not candidates:
            raise PageActionError("未读取到再获得因子候选组")
        return tuple(candidates)

    def select_candidate(self, candidate_id: str) -> TaskPage:
        desired = str(candidate_id or "").strip()
        if not desired:
            raise PageActionError("再获得因子候选组 ID 为空")
        visited: set[str] = set()
        for _ in range(self.max_candidate_groups):
            snapshot = self._snapshot()
            current = snapshot.candidate_id
            if current == desired:
                break
            if current:
                if current in visited:
                    break
                visited.add(current)
            self._click_default_in_place(
                "task.regained_factor.next_candidate",
                (0.419, 0.120),
                "task.regained_factor.next_candidate",
                "切换到待选择的再获得因子候选组",
            )
            self._wait_for_selection_snapshot()
        else:
            raise PageActionError(f"未找到再获得因子候选组：{desired}")
        if self._snapshot().candidate_id != desired:
            raise PageActionError(f"未找到再获得因子候选组：{desired}")

        self._click_default_in_place(
            "task.regained_factor.confirm",
            (0.289, 0.945),
            "task.regained_factor.confirm",
            "确认选择再获得因子候选组",
        )
        if self._snapshot().mode != "confirm":
            raise PageActionError("选择再获得因子后未进入确认页面")
        return self._click_pack_or_default(
            "task.regained_factor.confirmation_confirm",
            (0.289, 0.945),
            "task.regained_factor.confirmation_confirm",
            "最终确认再获得因子",
        )


class CompletionConfirmPageAdapter(TaskPageAdapterBase, CompletionConfirmPage):
    POST_COMPLETION_PAGES = {
        PageKind.AWAKENING_SELECTION,
        PageKind.AWAKENING_CONFIRM,
        PageKind.EVOLUTION_RESULT_ANIMATION,
        PageKind.REGAINED_FACTOR_SELECTION,
        PageKind.UMA_DETAIL,
        PageKind.TITLE_POPUP,
        PageKind.RESULT_REWARD,
        PageKind.EVENT_REWARD,
        PageKind.COMPLETION_POPUP,
    }

    def _substate(self) -> str:
        if self.classification.substate:
            return self.classification.substate
        key = match_key(self.observation.ocr_text)
        if "因子を指定して完了" in key or "完了する" in key:
            return "choice"
        return "main"

    def open_ending_skills(self) -> TaskPage:
        return self._click_pack(
            "task.completion_confirm.skill",
            "task.completion_confirm.open_ending_skills",
            "打开结局技能学习",
        )

    def _open_choice_dialog(self) -> CompletionConfirmPageAdapter:
        if self._substate() != "choice":
            page = self._click_pack(
                "task.completion_confirm.finish",
                "task.completion_confirm.finish",
                "打开育成完了确认选项",
            )
            if page.page_kind != PageKind.COMPLETION_CONFIRM or not isinstance(
                page, CompletionConfirmPageAdapter
            ):
                raise PageActionError("点击育成完成后未进入最终选择弹窗")
            return page
        return self

    def open_specified_factor(self) -> TaskPage:
        return self._open_choice_dialog()._click_pack(
            "task.completion_choice.factor",
            "task.completion_confirm.open_specified_factor",
            "选择指定因子后完成",
        )

    def confirm_completion(self) -> TaskPage:
        if self._substate() == "choice":
            return self._click_pack(
                "task.completion_choice.finish",
                "task.completion_confirm.confirm_completion",
                "直接完成育成",
            )
        page = self._click_pack(
            "task.completion_confirm.finish",
            "task.completion_confirm.finish",
            "打开育成完了确认选项",
        )
        if page.page_kind == PageKind.COMPLETION_CONFIRM:
            if not isinstance(page, CompletionConfirmPageAdapter):
                raise PageActionError("点击育成完成后未进入最终选择弹窗")
            if page._substate() == "choice":
                return page._click_pack(
                    "task.completion_choice.finish",
                    "task.completion_confirm.confirm_completion",
                    "直接完成育成",
                )
            return page
        if page.page_kind in self.POST_COMPLETION_PAGES:
            return page
        raise PageActionError(f"点击育成完成后进入无法确认的页面：{page.page_kind}")


class FactorConfirmPageAdapter(TaskPageAdapterBase, FactorConfirmPage):
    def open_factor_selection(self) -> TaskPage:
        return self._click_pack(
            "task.factor_confirm.change",
            "task.factor_confirm.change",
            "更改指定因子",
        )

    def confirm(self) -> TaskPage:
        return self._click_pack(
            "task.factor_confirm.decide",
            "task.factor_confirm.confirm",
            "确认指定因子",
        )


class AwakeningConfirmPageAdapter(TaskPageAdapterBase, AwakeningConfirmPage):
    def confirm(self) -> TaskPage:
        x, y = self.ui_pack.point(
            "task.awakening_confirm.decide",
            (0.357256, 0.922787),
        )
        self._click_normalized_without_refresh(
            x,
            y,
            action_id="task.awakening_confirm.confirm",
            label="确认技能进化",
        )
        waiter = getattr(self.source, "wait_for_post_evolution_progress", None)
        if callable(waiter):
            progress_x, progress_y = self.ui_pack.point(
                "task.evolution.tap",
                (0.288136, 0.912429),
            )
            return waiter(
                previous_page_kind=self.page_kind,
                progress_point=(float(progress_x), float(progress_y)),
            )
        return self._page_after_action()


class EvolutionResultAnimationPageAdapter(
    TaskPageAdapterBase,
    EvolutionResultAnimationPage,
):
    def advance(self) -> TaskPage:
        try:
            x, y = self.ui_pack.points["task.evolution.tap"]
        except KeyError as exc:
            raise PageActionError("多轮任务素材包缺少点击点位：task.evolution.tap") from exc
        self._click_normalized_without_refresh(
            x,
            y,
            action_id="task.evolution.tap",
            label="点击推进技能进化结果",
        )
        waiter = getattr(self.source, "wait_for_post_evolution_progress", None)
        if callable(waiter):
            return waiter(
                previous_page_kind=self.page_kind,
                progress_point=(float(x), float(y)),
            )
        return self._page_after_action()


class CompletionPopupPageAdapter(TaskPageAdapterBase, CompletionPopupPage):
    def completion_actions(self) -> CompletionActions:
        key = match_key(self.observation.ocr_text)
        return CompletionActions(
            continue_available="育成する" in key or "もう" in key,
            home_available="ホームへ" in key,
        )

    def continue_training(self) -> TaskPage:
        return self._click_pack(
            "task.completion_popup.continue",
            "task.completion_popup.continue",
            "もう一度育成する",
        )

    def return_home(self) -> TaskPage:
        return self._click_ocr_text(
            ("ホームへ",),
            action_id="task.completion_popup.home",
            label="返回主页",
            fallback_point="task.completion_popup.home",
        )


class SettlementAdvancePageAdapter(TaskPageAdapterBase, AdvanceableSettlementPage):
    ACTION_POINT_NAME = "task.settlement.next"
    ACTION_READY_BOX_HALF_WIDTH = 0.030
    ACTION_READY_BOX_HALF_HEIGHT = 0.025
    ACTION_READY_GREEN_RATIO = 0.25

    def action_kind(self) -> str:
        if self.page_kind in {PageKind.UMA_DETAIL, PageKind.TITLE_POPUP}:
            return "decide"
        return "next"

    def wait_until_action_ready(self) -> bool:
        if self.ACTION_POINT_NAME not in self.ui_pack.points:
            return False
        if self.page_kind == PageKind.UMA_DETAIL:
            return True
        timeout = max(
            1.0,
            float(getattr(self.source, "unknown_page_timeout_seconds", 30.0) or 30.0),
        )
        poll_interval = max(
            0.2,
            min(
                1.0,
                float(
                    getattr(
                        self.source,
                        "unknown_page_poll_interval_seconds",
                        0.5,
                    )
                    or 0.5
                ),
            ),
        )
        deadline = time.monotonic() + timeout
        sleeper = getattr(self.source, "sleep", None)
        while True:
            bgr = self.observation.bgr
            if bgr is None:
                return True
            x, y = self.ui_pack.point(self.ACTION_POINT_NAME, (0.288, 0.920))
            box = (
                max(0.0, x - self.ACTION_READY_BOX_HALF_WIDTH),
                max(0.0, y - self.ACTION_READY_BOX_HALF_HEIGHT),
                self.ACTION_READY_BOX_HALF_WIDTH * 2,
                self.ACTION_READY_BOX_HALF_HEIGHT * 2,
            )
            try:
                green_ratio = color_ratio(
                    bgr,
                    box,
                    (30, 80, 140),
                    (85, 255, 255),
                )
            except Exception:
                green_ratio = 0.0
            if green_ratio >= self.ACTION_READY_GREEN_RATIO:
                return True
            if time.monotonic() >= deadline:
                return False
            checkpoint = getattr(self.source, "_checkpoint", None)
            if callable(checkpoint):
                checkpoint("task_page_source:settlement_action_ready")
            if callable(sleeper):
                sleeper(poll_interval)
            else:
                time.sleep(poll_interval)
            self._refresh_observation()

    def advance(self) -> TaskPage:
        return self._click_pack(
            self.ACTION_POINT_NAME,
            "task.settlement.advance",
            "推进结算页面",
            allow_same_page_kind=True,
        )


class TaskPageFactory:
    """Create concrete strongly typed page adapters from classified observations."""

    def __init__(
        self,
        observer,
        click_executor,
        ui_pack: UiPack,
        *,
        registry: dict[str, type[TaskPageAdapterBase]] | None = None,
        skill_ids_by_name: Mapping[str, str] | None = None,
        factor_ids_by_name: Mapping[str, str] | None = None,
        name_refiner=None,
        name_refiner_shadow: bool = False,
        learning_collector=None,
    ) -> None:
        self.observer = observer
        self.click_executor = click_executor
        self.ui_pack = ui_pack
        self.skill_ids_by_name = dict(skill_ids_by_name or {})
        self.factor_ids_by_name = dict(factor_ids_by_name or {})
        self.name_refiner = name_refiner
        self.name_refiner_shadow = bool(name_refiner_shadow)
        self.learning_collector = learning_collector
        self.registry: dict[str, type[TaskPageAdapterBase]] = {
            PageKind.HOME: HomePageAdapter,
            PageKind.HOME_MENU: HomePageAdapter,
            PageKind.TRAINING_PREPARATION: PreparationStepPageAdapter,
            PageKind.SCENARIO_SELECT: PreparationStepPageAdapter,
            PageKind.TRAINING_CHARACTER_SELECT: PreparationStepPageAdapter,
            PageKind.SUPPORT_CONFIRMATION: PreparationStepPageAdapter,
            PageKind.INHERITANCE_FORMATION: InheritanceFormationPageAdapter,
            PageKind.TRAINING_OPENING_SKIP: OpeningSkipPageAdapter,
            PageKind.RACE_SCHEDULE_RECALL_CONFIRM: RaceScheduleRecallConfirmPageAdapter,
            PageKind.HOT_SPRING_EVENT: HotSpringEventPageAdapter,
            PageKind.FINAL_CONFIRM: FinalConfirmPageAdapter,
            PageKind.TRAINING_START: FinalConfirmPageAdapter,
            PageKind.TRAINER_ABILITY_SETTINGS: TrainerAbilitySettingsPageAdapter,
            PageKind.TRAINING_MAIN: TrainingMainPageAdapter,
            PageKind.AUTO_PLAN_DIALOG: AutoPlanDialogPageAdapter,
            PageKind.TP_SHORTAGE_PROMPT: TpShortagePromptPageAdapter,
            PageKind.TP_RECOVERY_LIST: TpRecoveryListPageAdapter,
            PageKind.TP_QUANTITY_CONFIRM: TpQuantityConfirmPageAdapter,
            PageKind.ALARM_FAILURE: AlarmFailurePageAdapter,
            PageKind.ALARM_DIALOG: AlarmDialogPageAdapter,
            PageKind.AWAKENING_SELECTION: AwakeningSelectionPageAdapter,
            PageKind.FACTOR_SELECTION: FactorSelectionPageAdapter,
            PageKind.REGAINED_FACTOR_SELECTION: RegainedFactorPageAdapter,
            PageKind.SKILL_SELECTION: SkillSelectionPageAdapter,
            PageKind.SKILL_SET_SELECTION: SkillSetSelectionPageAdapter,
            PageKind.SKILL_SET_ACQUIRE_CONFIRM: SkillSetAcquireConfirmPageAdapter,
            PageKind.SKILL_ACQUIRE_CONFIRM: SkillAcquireConfirmPageAdapter,
            PageKind.SKILL_ACQUIRE_COMPLETE: SkillAcquireCompletePageAdapter,
            PageKind.COMPLETION_CONFIRM: CompletionConfirmPageAdapter,
            PageKind.FACTOR_CONFIRM: FactorConfirmPageAdapter,
            PageKind.AWAKENING_CONFIRM: AwakeningConfirmPageAdapter,
            PageKind.EVOLUTION_RESULT_ANIMATION: EvolutionResultAnimationPageAdapter,
            PageKind.COMPLETION_POPUP: CompletionPopupPageAdapter,
            PageKind.UMA_DETAIL: SettlementAdvancePageAdapter,
            PageKind.TITLE_POPUP: SettlementAdvancePageAdapter,
            PageKind.RESULT_REWARD: SettlementAdvancePageAdapter,
            PageKind.EVENT_REWARD: SettlementAdvancePageAdapter,
            PageKind.TRAINING_ACTIVE: PassiveTaskPageAdapter,
            PageKind.TRAINING_OBSERVING: PassiveTaskPageAdapter,
        }
        if registry:
            self.registry.update(registry)

    def create(
        self,
        observation: TaskScreenObservation,
        classification: PageClassification,
        source: TaskPageSource,
    ) -> TaskPage:
        if not classification.known:
            raise PageActionError("无法识别当前游戏页面")
        adapter_type = self.registry.get(classification.page_kind)
        if adapter_type is None:
            raise PageActionError(
                f"已识别页面 {classification.page_kind}，但对应页面适配器尚未构建"
            )
        kwargs: dict[str, object] = {}
        if adapter_type is SkillSelectionPageAdapter:
            kwargs["skill_ids_by_name"] = self.skill_ids_by_name
            kwargs["name_refiner"] = self.name_refiner
            kwargs["name_refiner_shadow"] = self.name_refiner_shadow
            kwargs["learning_collector"] = self.learning_collector
        elif adapter_type is RegainedFactorPageAdapter:
            kwargs["factor_ids_by_name"] = self.factor_ids_by_name
        return cast(
            TaskPage,
            adapter_type(
                observation,
                classification,
                source,
                self.observer,
                self.click_executor,
                self.ui_pack,
                **kwargs,
            ),
        )
