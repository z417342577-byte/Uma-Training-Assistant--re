from __future__ import annotations

from collections.abc import Sequence
from typing import Mapping, cast

from uma_assistant.assets.ui_pack import UiPack
from uma_assistant.data.factor_options import specified_factor_option
from uma_assistant.devices.base import NormalizedPoint
from uma_assistant.engines.factors import FactorCandidate
from uma_assistant.workflows.alarm_skill_reader import AlarmSkillCompactReader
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
        )

    def _click_pack_or_default(
        self,
        point_name: str,
        default_point: tuple[float, float],
        action_id: str,
        label: str,
    ) -> TaskPage:
        x, y = self.ui_pack.point(point_name, default_point)
        return self._click_normalized(x, y, action_id=action_id, label=label)

    def _page_after_action(self, *, accepted_page_kinds: Sequence[str] | None = None) -> TaskPage:
        waiter = getattr(self.source, "wait_for_page_change", None)
        if callable(waiter):
            return waiter(
                self.page_kind,
                self.classification.substate,
                accepted_page_kinds=accepted_page_kinds,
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
    ) -> TaskPage:
        self._before_action()
        self.click_executor.click(
            NormalizedPoint(float(x), float(y)),
            action_id=action_id,
            label=label,
            expected_page=self.page_kind,
        )
        return self._page_after_action(accepted_page_kinds=accepted_page_kinds)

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
                )
        if fallback_point:
            return self._click_pack(fallback_point, action_id, label)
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
        return self._click_pack(
            "task.alarm_failure.next",
            "task.alarm_failure.continue_without_rematch",
            "点击比赛失败后的次へ继续流程并恢复 Auto",
        )


class AlarmDialogPageAdapter(TaskPageAdapterBase, AlarmDialogPage):
    def open_skill_page(self) -> TaskPage:
        return self._click_ocr_text(
            ("スキル獲得",),
            action_id="task.alarm_dialog.open_skill",
            label="打开闹钟技能学习页",
            fallback_point="task.alarm_dialog.skill",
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
            ),
        )


class SkillAcquireCompletePageAdapter(TaskPageAdapterBase, SkillAcquireCompletePage):
    def close(self) -> TaskPage:
        return self._click_ocr_text(
            ("閉じる",),
            action_id="task.skill_acquire.close",
            label="关闭技能获得完成弹窗",
            fallback_point="task.skill_acquire.close",
        )


class SkillSelectionPageAdapter(
    TaskPageAdapterBase,
    EndingSkillPage,
    SkillSelectionPage,
):
    """Shared ending/alarm skill list adapter with guarded batch selection."""

    EDITABLE_LIST_BOX = (0.18, 0.36, 0.28, 0.39)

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
        max_scroll_pages: int = 10,
    ) -> None:
        super().__init__(
            observation,
            classification,
            source,
            observer,
            click_executor,
            ui_pack,
        )
        self.reader = AlarmSkillCompactReader(skill_ids_by_name=skill_ids_by_name)
        self.max_scroll_pages = max(1, int(max_scroll_pages))
        snapshot = self.reader.read(self.observation)
        self.description_omission = snapshot.description_omission
        self.skill_points = snapshot.skill_points
        self._offers_before_scan = snapshot.offers
        self._all_offers = None

    def _current_snapshot(self):
        snapshot = self.reader.read(self.observation)
        if snapshot.description_omission is not DescriptionOmissionState.UNKNOWN:
            self.description_omission = snapshot.description_omission
        if snapshot.skill_points is not None:
            self.skill_points = snapshot.skill_points
        return snapshot

    def _can_drag(self) -> bool:
        backend = getattr(self.click_executor, "backend", None)
        return callable(getattr(backend, "drag", None))

    def _scroll_to_top(self) -> None:
        if not self._can_drag():
            return
        previous_keys: tuple[str, ...] | None = None
        for _ in range(self.max_scroll_pages):
            snapshot = self._current_snapshot()
            keys = tuple(row.offer.name for row in snapshot.offer_rows)
            if previous_keys is not None and keys == previous_keys:
                return
            previous_keys = keys
            self._drag_box(
                "task.alarm_skill.list",
                self.EDITABLE_LIST_BOX,
                direction="up",
            )

    def _scan_all_offers(self):
        if self.description_omission is not DescriptionOmissionState.ON:
            return ()
        if self._all_offers is not None:
            return self._all_offers
        if not self._can_drag():
            self._all_offers = tuple(self._offers_before_scan)
            return self._all_offers
        self._scroll_to_top()
        merged = {}
        previous_keys: tuple[str, ...] | None = None
        for _ in range(self.max_scroll_pages):
            snapshot = self._current_snapshot()
            keys = tuple(row.offer.name for row in snapshot.offer_rows)
            if previous_keys is not None and keys == previous_keys:
                break
            previous_keys = keys
            for row in snapshot.offer_rows:
                key = match_key(row.offer.name)
                if key and key not in merged:
                    merged[key] = row.offer
            self._drag_box(
                "task.alarm_skill.list",
                self.EDITABLE_LIST_BOX,
                direction="down",
            )
        self._all_offers = tuple(merged.values())
        return self._all_offers

    @property
    def offers(self):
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
        return self

    def _select_visible_targets(
        self,
        unresolved: set[str],
        *,
        action_id: str,
    ) -> list[str]:
        selected: list[str] = []
        snapshot = self._current_snapshot()
        rows_by_id = {
            row.offer.skill_id: row
            for row in snapshot.offer_rows
            if row.offer.available and not row.offer.owned
        }
        visible_targets = [
            skill_id
            for skill_id in unresolved
            if skill_id in rows_by_id
        ]
        for target in sorted(
            visible_targets,
            key=lambda skill_id: rows_by_id[skill_id].click_point[1],
            reverse=True,
        ):
            row = rows_by_id[target]
            if not row.offer.selected:
                self._click_normalized_without_refresh(
                    row.click_point[0],
                    row.click_point[1],
                    action_id=action_id,
                    label=f"选择技能：{row.offer.name}",
                )
            unresolved.remove(target)
            selected.append(target)
        return selected

    def acquire(self, skill_ids: Sequence[str]) -> TaskPage:
        if self.description_omission is not DescriptionOmissionState.ON:
            raise PageActionError("技能说明省略尚未处于 ON，不能读取紧凑列表并批量学习")
        unresolved = {str(skill_id) for skill_id in skill_ids if str(skill_id or "").strip()}
        if not unresolved:
            return self

        if self._can_drag():
            self._scroll_to_top()
        previous_keys: tuple[str, ...] | None = None
        for _ in range(self.max_scroll_pages):
            snapshot = self._current_snapshot()
            keys = tuple(row.offer.name for row in snapshot.offer_rows)
            self._select_visible_targets(
                unresolved,
                action_id="task.skill_selection.select",
            )
            if not unresolved:
                break
            if previous_keys is not None and keys == previous_keys:
                break
            previous_keys = keys
            if not self._can_drag():
                break
            self._drag_box(
                "task.alarm_skill.list",
                self.EDITABLE_LIST_BOX,
                direction="down",
            )

        if unresolved:
            missing = ", ".join(sorted(unresolved))
            raise PageActionError(f"技能列表未找到可学习的指定技能：{missing}")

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
        return page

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

    def _ensure_selection_page(self) -> None:
        snapshot = self._snapshot()
        if snapshot.mode == "entry":
            self._click_default_in_place(
                "task.regained_factor.entry_next",
                (0.289, 0.656),
                "task.regained_factor.entry_next",
                "进入再获得因子选择列表",
            )
            snapshot = self._snapshot()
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
            next_snapshot = self._snapshot()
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
        return self._click_pack(
            "task.awakening_confirm.decide",
            "task.awakening_confirm.confirm",
            "确认技能进化",
        )


class EvolutionResultAnimationPageAdapter(
    TaskPageAdapterBase,
    EvolutionResultAnimationPage,
):
    def advance(self) -> TaskPage:
        return self._click_pack(
            "task.evolution.tap",
            "task.evolution.tap",
            "点击推进技能进化结果",
        )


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
    def action_kind(self) -> str:
        if self.page_kind in {PageKind.UMA_DETAIL, PageKind.TITLE_POPUP}:
            return "decide"
        return "next"

    def wait_until_action_ready(self) -> bool:
        return "task.settlement.next" in self.ui_pack.points

    def advance(self) -> TaskPage:
        return self._click_pack(
            "task.settlement.next",
            "task.settlement.advance",
            "推进结算页面",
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
    ) -> None:
        self.observer = observer
        self.click_executor = click_executor
        self.ui_pack = ui_pack
        self.skill_ids_by_name = dict(skill_ids_by_name or {})
        self.factor_ids_by_name = dict(factor_ids_by_name or {})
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
