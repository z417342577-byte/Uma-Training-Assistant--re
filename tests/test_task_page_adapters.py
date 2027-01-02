from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from uma_assistant.assets.ui_pack import UiPack, UiTemplate
from uma_assistant.devices.base import CapturedViewport
from uma_assistant.recognition.windows_ocr import OcrLine, OcrResult, OcrWord
from uma_assistant.workflows.page_contracts import PageActionError, PageKind
from uma_assistant.workflows.task_page_adapters import (
    AlarmDialogPageAdapter,
    AlarmFailurePageAdapter,
    AwakeningConfirmPageAdapter,
    FinalConfirmPageAdapter,
    HomePageAdapter,
    HotSpringEventPageAdapter,
    CompletionConfirmPageAdapter,
    SkillAcquireCompletePageAdapter,
    SkillAcquireConfirmPageAdapter,
    SkillSelectionPageAdapter,
    SkillSetAcquireConfirmPageAdapter,
    SkillSetSelectionPageAdapter,
    SettlementAdvancePageAdapter,
    TaskPageFactory,
    TpRecoveryListPageAdapter,
    TrainingMainPageAdapter,
)
from uma_assistant.workflows.task_page_classifier import PageClassification
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


class SimplePage:
    def __init__(self, page_kind: str) -> None:
        self.page_kind = page_kind


class FakeObserver:
    def __init__(self, actions: list[str]) -> None:
        self.actions = actions

    def before_action(self, *, observed_layout_key=None):
        self.actions.append("before_action")


class FakeClickExecutor:
    def __init__(self, actions: list[str]) -> None:
        self.actions = actions
        self.clicks: list[tuple[float, float, str]] = []

    def click(self, point, *, action_id, label, expected_page):
        self.actions.append("click")
        self.clicks.append((point.x, point.y, action_id))


class FakeSource:
    def __init__(self, actions: list[str], next_page) -> None:
        self.actions = actions
        self.next_page = next_page
        self.current_calls = 0
        self.sleep = lambda _seconds: None
        self.unknown_page_timeout_seconds = 2.0
        self.unknown_page_poll_interval_seconds = 0.2

    def current_page(self):
        self.actions.append("current_page")
        self.current_calls += 1
        return self.next_page


def _pack() -> UiPack:
    return UiPack(
        root=Path("."),
        manifest={"display_mode": "landscape"},
        points={
            "task.home.enter_training": (0.38, 0.88),
            "task.preparation.next": (0.29, 0.84),
            "task.opening.fast_forward": (0.47, 0.92),
            "task.opening_shortening.confirm": (0.29, 0.72),
            "task.race_recall.confirm": (0.36, 0.65),
            "task.race_recall.close": (0.29, 0.65),
            "task.training_main.auto_button": (0.47, 0.26),
            "task.hot_spring.skip": (0.30, 0.97),
            "task.auto_plan.start": (0.36, 0.92),
            "task.final_confirm.start": (0.36, 0.92),
            "task.final_confirm.auto_setting_button": (0.34, 0.22),
            "task.trainer_ability.ok": (0.36, 0.92),
            "task.tp_shortage.recover": (0.36, 0.65),
            "task.tp_recovery.close": (0.29, 0.93),
            "task.tp_quantity.ok": (0.36, 0.72),
            "task.alarm_failure.continue": (0.22, 0.92),
            "task.alarm_failure.next": (0.36, 0.92),
            "task.alarm_dialog.skill": (0.29, 0.62),
            "task.alarm_dialog.rematch": (0.36, 0.72),
            "task.alarm_dialog.cancel": (0.22, 0.72),
            "task.skill_acquire.confirm": (0.36, 0.92),
            "task.skill_acquire.close": (0.29, 0.65),
            "task.completion_confirm.skill": (0.195, 0.85),
            "task.completion_confirm.finish": (0.365, 0.85),
            "task.completion_choice.factor": (0.214, 0.56),
            "task.completion_choice.finish": (0.362, 0.56),
            "task.completion_popup.continue": (0.36, 0.72),
            "task.completion_popup.home": (0.22, 0.72),
            "task.factor_confirm.change": (0.397, 0.51),
            "task.factor_confirm.decide": (0.36, 0.65),
            "task.awakening_confirm.decide": (0.36, 0.92),
            "task.evolution.tap": (0.29, 0.92),
            "task.settlement.next": (0.29, 0.92),
        },
    )


def _observation(*, text: str = "", lines: list[OcrLine] | None = None, visual=None):
    width, height = 1000, 600
    return TaskScreenObservation(
        captured=CapturedViewport(width, height, width * 4, "BGRA", bytes(width * height * 4)),
        bgr=None,
        image_path="",
        ocr=OcrResult("ja", width, height, list(lines or [])),
        ocr_text=text,
        ocr_page_hint="",
        ocr_error="",
        visual=visual,
        anchor_hit=None,
        retained_image=False,
        duration_ms=0,
    )


class TaskPageAdapterTests(unittest.TestCase):
    def _adapter(
        self,
        adapter_type,
        *,
        page_kind: str,
        text: str = "",
        lines: list[OcrLine] | None = None,
        substate: str = "",
        next_page=None,
        visual=None,
    ):
        actions: list[str] = []
        observer = FakeObserver(actions)
        clicker = FakeClickExecutor(actions)
        source = FakeSource(actions, next_page or SimplePage(PageKind.HOME))
        observation = _observation(text=text, lines=lines, visual=visual)
        classification = PageClassification(page_kind, 0.9, "ocr", substate=substate)
        adapter = adapter_type(
            observation,
            classification,
            source,
            observer,
            clicker,
            _pack(),
        )
        return adapter, actions, observer, clicker, source

    def test_final_confirm_reads_auto_state_and_guards_action(self) -> None:
        fallback = SimplePage(PageKind.FINAL_CONFIRM)
        adapter, actions, _observer, clicker, source = self._adapter(
            FinalConfirmPageAdapter,
            page_kind=PageKind.FINAL_CONFIRM,
            text="最終確認トレーナーアビリティ自動設定OFF",
            next_page=fallback,
        )
        self.assertFalse(adapter.auto_setting_on)

        result = adapter.open_trainer_ability_settings()

        self.assertIs(result, fallback)
        self.assertEqual(actions, ["before_action", "click", "current_page"])
        self.assertEqual(clicker.clicks[0][2], "task.final_confirm.open_trainer_ability_settings")

        on_adapter, *_ = self._adapter(
            FinalConfirmPageAdapter,
            page_kind=PageKind.FINAL_CONFIRM,
            text="最終確認自動発動設定を有効にしました",
        )
        self.assertTrue(on_adapter.auto_setting_on)

    def test_awakening_confirm_enters_post_evolution_progress_wait(self) -> None:
        next_page = SimplePage(PageKind.REGAINED_FACTOR_SELECTION)
        adapter, actions, _observer, clicker, _source = self._adapter(
            AwakeningConfirmPageAdapter,
            page_kind=PageKind.AWAKENING_CONFIRM,
            text="スキル進化確認",
            next_page=next_page,
        )

        class ProgressSource(FakeSource):
            def wait_for_post_evolution_progress(self, **kwargs):
                actions.append(("post_evolution", kwargs))
                return self.next_page

        adapter.source = ProgressSource(actions, next_page)

        result = adapter.confirm()

        self.assertIs(result, next_page)
        self.assertEqual(clicker.clicks[0][2], "task.awakening_confirm.confirm")
        progress = [item for item in actions if isinstance(item, tuple)]
        self.assertEqual(len(progress), 1)
        self.assertEqual(progress[0][1]["previous_page_kind"], PageKind.AWAKENING_CONFIRM)
        self.assertAlmostEqual(progress[0][1]["progress_point"][0], 0.29)
        self.assertAlmostEqual(progress[0][1]["progress_point"][1], 0.92)

    def test_final_confirm_uses_button_color_when_ocr_misses_auto_state(self) -> None:
        on_adapter, *_ = self._adapter(
            FinalConfirmPageAdapter,
            page_kind=PageKind.FINAL_CONFIRM,
            text="最終確認",
        )
        on_bgr = np.zeros((600, 1000, 3), dtype=np.uint8)
        on_bgr[123:147, 302:372] = (45, 200, 130)
        on_adapter.observation.bgr = on_bgr
        self.assertTrue(on_adapter.auto_setting_on)

        off_adapter, *_ = self._adapter(
            FinalConfirmPageAdapter,
            page_kind=PageKind.FINAL_CONFIRM,
            text="最終確認",
        )
        off_bgr = np.zeros((600, 1000, 3), dtype=np.uint8)
        off_bgr[123:147, 302:372] = (235, 235, 235)
        off_adapter.observation.bgr = off_bgr
        self.assertFalse(off_adapter.auto_setting_on)

    def test_final_confirm_start_accepts_only_valid_training_transition_pages(self) -> None:
        actions: list[str] = []

        class WaitingSource(FakeSource):
            def wait_for_page_change(self, page_kind, substate="", *, accepted_page_kinds=None):
                actions.append(f"wait:{page_kind}:{','.join(sorted(accepted_page_kinds or ()))}" )
                return self.next_page

        next_page = SimplePage(PageKind.TRAINING_OPENING_SKIP)
        source = WaitingSource(actions, next_page)
        adapter = FinalConfirmPageAdapter(
            _observation(text="最終確認"),
            PageClassification(PageKind.FINAL_CONFIRM, 0.9, "ocr"),
            source,
            FakeObserver(actions),
            FakeClickExecutor(actions),
            _pack(),
        )

        result = adapter.click_start()

        self.assertIs(result, next_page)
        wait_action = next(item for item in actions if item.startswith("wait:"))
        self.assertIn(PageKind.TRAINING_OPENING_SKIP, wait_action)
        self.assertIn(PageKind.TP_SHORTAGE_PROMPT, wait_action)

    def test_completion_confirm_accepts_direct_awakening_page_after_factor_finish(self) -> None:
        awakening = SimplePage(PageKind.AWAKENING_SELECTION)
        adapter, actions, _observer, clicker, source = self._adapter(
            CompletionConfirmPageAdapter,
            page_kind=PageKind.COMPLETION_CONFIRM,
            text="育成完了確認",
            substate="main",
            next_page=awakening,
        )

        result = adapter.confirm_completion()

        self.assertIs(result, awakening)
        self.assertEqual(source.current_calls, 1)
        self.assertEqual(clicker.clicks[0][2], "task.completion_confirm.finish")
        self.assertEqual(actions, ["before_action", "click", "current_page"])

    def test_home_page_waits_for_loading_overlay_before_entering_training(self) -> None:
        actions: list[str] = []
        ready = _observation(text="ホームメニュー")

        class LoadingObserver:
            def before_action(self, *, observed_layout_key=None):
                actions.append("before_action")

            def observe(self):
                actions.append("observe")
                return ready

        source = FakeSource(actions, SimplePage(PageKind.SCENARIO_SELECT))
        source.sleep = lambda _seconds: actions.append("sleep")
        adapter = HomePageAdapter(
            _observation(text="ホーム NOWLoading"),
            PageClassification(PageKind.HOME_MENU, 0.9, "ocr"),
            source,
            LoadingObserver(),
            clicker := FakeClickExecutor(actions),
            _pack(),
        )

        result = adapter.enter_training()

        self.assertEqual(result.page_kind, PageKind.SCENARIO_SELECT)
        self.assertEqual(
            actions,
            ["sleep", "observe", "before_action", "click", "current_page"],
        )
        self.assertEqual(clicker.clicks[0][2], "task.home.enter_training")

    def test_training_main_detects_before_and_after_auto(self) -> None:
        before, *_ = self._adapter(
            TrainingMainPageAdapter,
            page_kind=PageKind.TRAINING_MAIN,
            text="ジュニア級おまかせトレーニング",
        )
        after, *_ = self._adapter(
            TrainingMainPageAdapter,
            page_kind=PageKind.TRAINING_MAIN,
            text="おまかせ中呼び止める育成",
        )
        unknown, *_ = self._adapter(
            TrainingMainPageAdapter,
            page_kind=PageKind.TRAINING_MAIN,
            text="育成",
        )
        self.assertFalse(before.auto_running)
        self.assertTrue(after.auto_running)
        self.assertIsNone(unknown.auto_running)

    def test_training_main_uses_visual_auto_entry_and_running_markers(self) -> None:
        from types import SimpleNamespace

        entry_only = SimpleNamespace(
            page=PageKind.TRAINING_MAIN,
            score=0.94,
            matches=(
                SimpleNamespace(name="Task.Page.AutoEntryButton", matched=True),
            ),
        )
        running = SimpleNamespace(
            page=PageKind.TRAINING_MAIN,
            score=0.95,
            matches=(
                SimpleNamespace(name="Task.Page.AutoEntryButton", matched=True),
                SimpleNamespace(name="Task.Page.AutoRunningMarker", matched=True),
            ),
        )
        before, *_ = self._adapter(
            TrainingMainPageAdapter,
            page_kind=PageKind.TRAINING_MAIN,
            visual=entry_only,
        )
        after, *_ = self._adapter(
            TrainingMainPageAdapter,
            page_kind=PageKind.TRAINING_MAIN,
            visual=running,
        )

        self.assertTrue(before.auto_entry_visible)
        self.assertFalse(before.auto_running)
        self.assertTrue(after.auto_entry_visible)
        self.assertTrue(after.auto_running)

    def test_hot_spring_start_super_skip_clicks_skip_twice_and_waits_for_page_change(self) -> None:
        actions: list[str] = []
        refreshed = _observation(text="温泉旅行 SKIPON")
        next_page = SimplePage(PageKind.TRAINING_MAIN)

        class RefreshingObserver(FakeObserver):
            def observe(self):
                actions.append("observe")
                return refreshed

        source = FakeSource(actions, next_page)
        adapter = HotSpringEventPageAdapter(
            _observation(text="温泉旅行 SKIPOFF"),
            PageClassification(PageKind.HOT_SPRING_EVENT, 0.96, "anchor"),
            source,
            RefreshingObserver(actions),
            clicker := FakeClickExecutor(actions),
            _pack(),
        )

        result = adapter.start_super_skip()

        self.assertIs(result, next_page)
        self.assertEqual(
            actions,
            ["before_action", "click", "observe", "before_action", "click", "current_page"],
        )
        self.assertEqual(
            [click[2] for click in clicker.clicks],
            ["task.hot_spring.skip_first", "task.hot_spring.skip_super"],
        )
        self.assertAlmostEqual(clicker.clicks[0][0], 0.30)
        self.assertAlmostEqual(clicker.clicks[0][1], 0.97)

    def test_hot_spring_does_not_second_click_if_first_click_navigates_away(self) -> None:
        actions: list[str] = []
        refreshed = _observation(text="ホーム")

        class RefreshingObserver(FakeObserver):
            def observe(self):
                actions.append("observe")
                return refreshed

        class Classifier:
            def classify(self, _observation):
                return PageClassification(PageKind.HOME, 0.9, "ocr")

        source = FakeSource(actions, SimplePage(PageKind.HOME))
        source.classifier = Classifier()
        adapter = HotSpringEventPageAdapter(
            _observation(text="温泉旅行 SKIPOFF"),
            PageClassification(PageKind.HOT_SPRING_EVENT, 0.96, "anchor"),
            source,
            RefreshingObserver(actions),
            clicker := FakeClickExecutor(actions),
            _pack(),
        )

        with self.assertRaisesRegex(PageActionError, "页面意外变为 home"):
            adapter.start_super_skip()

        self.assertEqual(len(clicker.clicks), 1)
        self.assertEqual(clicker.clicks[0][2], "task.hot_spring.skip_first")

    def test_tp_recovery_uses_ocr_row_height_and_guarded_button_click(self) -> None:
        next_page = SimplePage(PageKind.TP_QUANTITY_CONFIRM)
        line = OcrLine(
            "タフネス30",
            [OcrWord("タフネス30", 200, 150, 120, 20)],
        )
        adapter, actions, _observer, clicker, source = self._adapter(
            TpRecoveryListPageAdapter,
            page_kind=PageKind.TP_RECOVERY_LIST,
            lines=[line],
            next_page=next_page,
        )

        result = adapter.use_item_once("タフネス30")

        self.assertIs(result, next_page)
        self.assertEqual(actions, ["before_action", "click", "current_page"])
        x, y, action_id = clicker.clicks[0]
        self.assertAlmostEqual(x, 0.394)
        self.assertAlmostEqual(y, 160 / 600)
        self.assertEqual(action_id, "task.tp_recovery.use_item_once")

    def test_alarm_dialog_uses_ocr_button_location(self) -> None:
        next_page = SimplePage(PageKind.SKILL_SELECTION)
        line = OcrLine(
            "スキル獲得",
            [OcrWord("スキル獲得", 400, 300, 100, 20)],
        )
        adapter, _actions, _observer, clicker, _source = self._adapter(
            AlarmDialogPageAdapter,
            page_kind=PageKind.ALARM_DIALOG,
            lines=[line],
            next_page=next_page,
        )

        adapter.open_skill_page()

        x, y, action_id = clicker.clicks[0]
        self.assertAlmostEqual(x, 0.45)
        self.assertAlmostEqual(y, 310 / 600)
        self.assertEqual(action_id, "task.alarm_dialog.open_skill")

    def test_alarm_dialog_open_skill_only_accepts_skill_selection(self) -> None:
        actions: list[str] = []
        next_page = SimplePage(PageKind.SKILL_SELECTION)
        line = OcrLine(
            "スキル獲得",
            [OcrWord("スキル獲得", 400, 300, 100, 20)],
        )

        class WaitingSource(FakeSource):
            def wait_for_page_change(
                self,
                page_kind,
                substate="",
                *,
                accepted_page_kinds=None,
            ):
                actions.append(
                    f"wait:{page_kind}:{','.join(sorted(accepted_page_kinds or ()))}"
                )
                return self.next_page

        source = WaitingSource(actions, next_page)
        adapter = AlarmDialogPageAdapter(
            _observation(lines=[line]),
            PageClassification(PageKind.ALARM_DIALOG, 0.9, "ocr"),
            source,
            FakeObserver(actions),
            FakeClickExecutor(actions),
            _pack(),
        )

        result = adapter.open_skill_page()

        self.assertIs(result, next_page)
        self.assertIn(f"wait:{PageKind.ALARM_DIALOG}:{PageKind.SKILL_SELECTION}", actions)


    def test_alarm_rematch_delegates_to_transition_guarded_source_waiter(self) -> None:
        actions: list[str] = []
        outcome = SimplePage(PageKind.TRAINING_MAIN)

        class GuardedSource(FakeSource):
            def wait_for_alarm_rematch_outcome(self):
                actions.append("wait_for_alarm_rematch_outcome")
                return outcome

        source = GuardedSource(actions, SimplePage(PageKind.HOME))
        adapter = AlarmDialogPageAdapter(
            _observation(text="コンティニュー"),
            PageClassification(PageKind.ALARM_DIALOG, 0.9, "ocr"),
            source,
            FakeObserver(actions),
            FakeClickExecutor(actions),
            _pack(),
        )

        self.assertIs(adapter.rematch(), outcome)
        self.assertEqual(
            actions,
            ["before_action", "click", "wait_for_alarm_rematch_outcome"],
        )
        self.assertEqual(source.current_calls, 0)

    def test_alarm_failure_next_and_dialog_cancel_use_guarded_adjacent_buttons(self) -> None:
        active = SimplePage(PageKind.TRAINING_ACTIVE)
        failure, failure_actions, _observer, failure_clicker, failure_source = self._adapter(
            AlarmFailurePageAdapter,
            page_kind=PageKind.ALARM_FAILURE,
            next_page=active,
        )

        self.assertIs(failure.continue_without_rematch(), active)
        self.assertEqual(failure_source.current_calls, 1)
        self.assertEqual(failure_actions, ["before_action", "click", "current_page"])
        self.assertEqual(
            failure_clicker.clicks[0][2],
            "task.alarm_failure.continue_without_rematch",
        )
        self.assertAlmostEqual(failure_clicker.clicks[0][0], 0.36)
        self.assertAlmostEqual(failure_clicker.clicks[0][1], 0.92)

        dialog, dialog_actions, _observer, dialog_clicker, dialog_source = self._adapter(
            AlarmDialogPageAdapter,
            page_kind=PageKind.ALARM_DIALOG,
            next_page=active,
        )

        self.assertIs(dialog.cancel(), active)
        self.assertEqual(dialog_source.current_calls, 1)
        self.assertEqual(dialog_actions, ["before_action", "click", "current_page"])
        self.assertEqual(dialog_clicker.clicks[0][2], "task.alarm_dialog.cancel")
        self.assertAlmostEqual(dialog_clicker.clicks[0][0], 0.22)
        self.assertAlmostEqual(dialog_clicker.clicks[0][1], 0.72)

    def test_alarm_failure_continue_clicks_race_reward_transition_next_again(self) -> None:
        actions: list[str] = []
        active = SimplePage(PageKind.TRAINING_ACTIVE)

        class RewardPage:
            page_kind = PageKind.RESULT_REWARD
            classification = PageClassification(PageKind.RESULT_REWARD, 0.9, "ocr")

        class SequenceSource(FakeSource):
            def __init__(self, action_list, pages):
                super().__init__(action_list, pages[0])
                self.pages = list(pages)

            def current_page(self):
                self.actions.append("current_page")
                self.current_calls += 1
                return self.pages.pop(0)

        source = SequenceSource(actions, [RewardPage(), active])
        adapter = AlarmFailurePageAdapter(
            _observation(text="コンティニュー 次へ"),
            PageClassification(PageKind.ALARM_FAILURE, 0.9, "visual"),
            source,
            FakeObserver(actions),
            clicker := FakeClickExecutor(actions),
            _pack(),
        )

        result = adapter.continue_without_rematch()

        self.assertIs(result, active)
        self.assertEqual(source.current_calls, 2)
        self.assertEqual(
            actions,
            [
                "before_action",
                "click",
                "current_page",
                "before_action",
                "click",
                "current_page",
            ],
        )
        self.assertEqual(
            [click[2] for click in clicker.clicks],
            [
                "task.alarm_failure.continue_without_rematch",
                "task.alarm_failure.next_after_continue",
            ],
        )

    def test_skill_acquire_confirmation_uses_bottom_confirm_button(self) -> None:
        next_page = SimplePage(PageKind.SKILL_ACQUIRE_COMPLETE)
        lines = [
            OcrLine("スキル獲得確認", [OcrWord("スキル獲得確認", 400, 40, 200, 24)]),
            OcrLine("スキル獲得", [OcrWord("スキル獲得", 620, 520, 120, 20)]),
        ]
        adapter, actions, _observer, clicker, _source = self._adapter(
            SkillAcquireConfirmPageAdapter,
            page_kind=PageKind.SKILL_ACQUIRE_CONFIRM,
            lines=lines,
            next_page=next_page,
        )

        result = adapter.confirm_acquire()

        self.assertIs(result, next_page)
        self.assertEqual(actions, ["before_action", "click", "current_page"])
        x, y, action_id = clicker.clicks[0]
        self.assertAlmostEqual(x, 680 / 1000)
        self.assertAlmostEqual(y, 530 / 600)
        self.assertEqual(action_id, "task.skill_acquire.confirm")

    def test_skill_acquire_transitions_wait_for_the_expected_popup(self) -> None:
        actions: list[str] = []

        class RecordingSource(FakeSource):
            def wait_for_page_change(self, page_kind, substate="", *, accepted_page_kinds=None):
                actions.append(f"wait:{','.join(accepted_page_kinds or ())}")
                return self.next_page

        complete_page = SimplePage(PageKind.SKILL_ACQUIRE_COMPLETE)
        lines = [
            OcrLine("スキル獲得確認", [OcrWord("スキル獲得確認", 400, 40, 200, 24)]),
            OcrLine("スキル獲得", [OcrWord("スキル獲得", 620, 520, 120, 20)]),
        ]
        adapter, actions, _observer, _clicker, _source = self._adapter(
            SkillAcquireConfirmPageAdapter,
            page_kind=PageKind.SKILL_ACQUIRE_CONFIRM,
            lines=lines,
            next_page=complete_page,
        )
        adapter.source = RecordingSource(actions, complete_page)

        self.assertIs(adapter.confirm_acquire(), complete_page)
        self.assertIn(f"wait:{PageKind.SKILL_ACQUIRE_COMPLETE}", actions)

        selection_page = SimplePage(PageKind.SKILL_SELECTION)
        close_adapter, actions, _observer, _clicker, _source = self._adapter(
            SkillAcquireCompletePageAdapter,
            page_kind=PageKind.SKILL_ACQUIRE_COMPLETE,
            text="スキル獲得完了スキルを獲得しました閉じる",
            next_page=selection_page,
        )
        close_adapter.source = RecordingSource(actions, selection_page)

        self.assertIs(close_adapter.close(), selection_page)
        self.assertIn(f"wait:{PageKind.SKILL_SELECTION}", actions)

    def test_skill_acquire_complete_closes_popup(self) -> None:
        next_page = SimplePage(PageKind.ALARM_DIALOG)
        adapter, _actions, _observer, clicker, _source = self._adapter(
            SkillAcquireCompletePageAdapter,
            page_kind=PageKind.SKILL_ACQUIRE_COMPLETE,
            text="スキル獲得完了スキルを獲得しました閉じる",
            next_page=next_page,
        )

        self.assertIs(adapter.close(), next_page)
        self.assertEqual(clicker.clicks[0][2], "task.skill_acquire.close")

    def test_settlement_action_waits_for_visible_green_next_button(self) -> None:
        actions: list[str] = []
        initial = _observation(text="獲得報酬")
        initial.bgr = np.zeros((600, 1000, 3), dtype=np.uint8)
        ready = _observation(text="獲得報酬 次へ")
        ready.bgr = np.zeros((600, 1000, 3), dtype=np.uint8)
        ready.bgr[537:567, 258:318] = (45, 200, 130)

        class RefreshingObserver:
            def __init__(self) -> None:
                self.calls = 0

            def before_action(self, *, observed_layout_key=None):
                actions.append("before_action")

            def observe(self):
                self.calls += 1
                return ready

        next_page = SimplePage(PageKind.EVENT_REWARD)
        observer = RefreshingObserver()
        clicker = FakeClickExecutor(actions)
        source = FakeSource(actions, next_page)
        adapter = SettlementAdvancePageAdapter(
            initial,
            PageClassification(PageKind.RESULT_REWARD, 0.9, "ocr", substate="fans"),
            source,
            observer,
            clicker,
            _pack(),
        )

        self.assertTrue(adapter.wait_until_action_ready())
        self.assertEqual(observer.calls, 1)
        result = adapter.advance()

        self.assertIs(result, next_page)
        self.assertEqual(clicker.clicks[0][2], "task.settlement.advance")
        self.assertAlmostEqual(clicker.clicks[0][0], 0.29)
        self.assertAlmostEqual(clicker.clicks[0][1], 0.92)

    def test_skill_selection_opens_preset_group_dialog_with_tight_template(self) -> None:
        actions: list[str] = []
        observer = FakeObserver(actions)
        observer.template_matcher = SimpleNamespace(
            match=lambda _bgr, _template: SimpleNamespace(
                matched=True,
                normalized_center=(0.1738, 0.8443),
            )
        )
        clicker = FakeClickExecutor(actions)
        next_page = SimplePage(PageKind.SKILL_SET_SELECTION)
        source = FakeSource(actions, next_page)
        observation = _observation()
        observation.bgr = np.zeros((600, 1000, 3), dtype=np.uint8)
        pack = UiPack(
            root=Path("."),
            manifest={"display_mode": "landscape"},
            templates={
                "Task.SkillSelection.SkillSetButton": UiTemplate(
                    "Task.SkillSelection.SkillSetButton",
                    "skill-set.png",
                    "skill_set_action",
                    threshold=0.86,
                    region=(0.13, 0.81, 0.08, 0.06),
                )
            },
        )
        adapter = object.__new__(SkillSelectionPageAdapter)
        adapter.observation = observation
        adapter.classification = PageClassification(
            PageKind.SKILL_SELECTION,
            0.9,
            "ocr",
        )
        adapter.page_kind = PageKind.SKILL_SELECTION
        adapter.source = source
        adapter.observer = observer
        adapter.click_executor = clicker
        adapter.ui_pack = pack

        result = adapter.open_skill_set_selection()

        self.assertIs(result, next_page)
        self.assertEqual(
            clicker.clicks[0],
            (0.1738, 0.8443, "task.skill_selection.open_skill_set"),
        )

    def test_skill_set_selection_scrolls_to_group_ten_and_clicks_one_click_button(self) -> None:
        headers = {
            0: {1: 0.14, 2: 0.36, 3: 0.58},
            1: {3: 0.16, 4: 0.38, 5: 0.60},
            2: {9: 0.25, 10: 0.50},
        }
        active_buttons = {
            0: {1: 0.14 + 0.1732, 2: 0.36 + 0.1732},
            1: {3: 0.16 + 0.1732, 4: 0.38 + 0.1732},
            2: {9: 0.25 + 0.1732, 10: 0.50 + 0.1732},
        }
        state = {"index": 1}

        class DynamicMatcher:
            def match(self, image, template):
                index = int(image[0, 0, 0]) - 1
                region = template.region
                predicted = (region[0] + region[2] / 2.0, region[1] + region[3] / 2.0)
                for y in active_buttons[index].values():
                    if abs(predicted[1] - y) < 0.001:
                        return SimpleNamespace(matched=True, normalized_center=predicted)
                return SimpleNamespace(matched=False, normalized_center=predicted)

        class GroupObserver:
            def __init__(self) -> None:
                self.template_matcher = DynamicMatcher()
                self.backend = backend

            def before_action(self, *, observed_layout_key=None):
                return None

            def observe_stable(self):
                index = state["index"]
                lines = [
                    OcrLine(
                        f"スキルセット{number}",
                        [OcrWord(f"スキルセット{number}", 150, top * 600, 120, 14)],
                    )
                    for number, top in headers[index].items()
                ]
                observation = _observation(lines=lines)
                observation.bgr = np.full((600, 1000, 3), index + 1, dtype=np.uint8)
                return observation

        class DragBackend:
            def drag(self, start, end, duration_ms=300):
                if end.y < start.y - 1e-6:
                    state["index"] = min(2, state["index"] + 1)
                elif end.y > start.y + 1e-6:
                    state["index"] = max(0, state["index"] - 1)

        backend = DragBackend()
        observer = GroupObserver()
        actions: list[str] = []

        class GroupClickExecutor:
            def __init__(self) -> None:
                self.backend = backend
                self.settle_seconds = 0
                self.clicks: list[tuple[float, float, str]] = []

            def click(self, point, *, action_id, label, expected_page):
                self.clicks.append((point.x, point.y, action_id))

        clicker = GroupClickExecutor()
        next_page = SimplePage(PageKind.SKILL_SET_ACQUIRE_CONFIRM)
        source = FakeSource(actions, next_page)
        pack = UiPack(
            root=Path("."),
            manifest={"display_mode": "landscape"},
            templates={
                "Task.SkillSet.OneClickAcquire": UiTemplate(
                    "Task.SkillSet.OneClickAcquire",
                    "one-click.png",
                    "skill_set_action",
                    threshold=0.86,
                    region=(0.24, 0.30, 0.09, 0.04),
                )
            },
            boxes={"task.skill_set.list": (0.15, 0.12, 0.29, 0.59)},
        )
        initial = observer.observe_stable()
        adapter = object.__new__(SkillSetSelectionPageAdapter)
        adapter.observation = initial
        adapter.classification = PageClassification(
            PageKind.SKILL_SET_SELECTION,
            0.9,
            "ocr",
        )
        adapter.page_kind = PageKind.SKILL_SET_SELECTION
        adapter.source = source
        adapter.observer = observer
        adapter.click_executor = clicker
        adapter.ui_pack = pack

        result = adapter.acquire_preset_group(10)

        self.assertIs(result, next_page)
        self.assertEqual(state["index"], 2)
        self.assertEqual(clicker.clicks[0][2], "task.skill_set.acquire_group")
        self.assertAlmostEqual(clicker.clicks[0][0], 0.285)
        self.assertAlmostEqual(clicker.clicks[0][1], 0.50 + 0.1732, places=4)

    def test_skill_set_confirm_uses_tight_decide_template(self) -> None:
        actions: list[str] = []
        observer = FakeObserver(actions)
        observer.template_matcher = SimpleNamespace(
            match=lambda _bgr, _template: SimpleNamespace(
                matched=True,
                normalized_center=(0.3573, 0.9247),
            )
        )
        clicker = FakeClickExecutor(actions)
        next_page = SimplePage(PageKind.SKILL_SELECTION)
        source = FakeSource(actions, next_page)
        observation = _observation()
        observation.bgr = np.zeros((600, 1000, 3), dtype=np.uint8)
        pack = UiPack(
            root=Path("."),
            manifest={"display_mode": "landscape"},
            templates={
                "Task.SkillSet.ConfirmDecide": UiTemplate(
                    "Task.SkillSet.ConfirmDecide",
                    "decide.png",
                    "skill_set_confirm",
                    threshold=0.86,
                    region=(0.29, 0.89, 0.13, 0.06),
                )
            },
        )
        adapter = SkillSetAcquireConfirmPageAdapter(
            observation,
            PageClassification(PageKind.SKILL_SET_ACQUIRE_CONFIRM, 0.9, "ocr"),
            source,
            observer,
            clicker,
            pack,
        )

        result = adapter.confirm_acquire()

        self.assertIs(result, next_page)
        self.assertEqual(
            clicker.clicks[0],
            (0.3573, 0.9247, "task.skill_set.confirm_acquire"),
        )

    def test_factory_builds_known_static_and_dynamic_pages(self) -> None:
        observer = FakeObserver([])
        clicker = FakeClickExecutor([])
        source = FakeSource([], SimplePage(PageKind.HOME))
        factory = TaskPageFactory(observer, clicker, _pack())
        observation = _observation(text="最終確認")

        page = factory.create(
            observation,
            PageClassification(PageKind.FINAL_CONFIRM, 0.9, "ocr"),
            source,
        )
        self.assertEqual(page.page_kind, PageKind.FINAL_CONFIRM)
        awakening = factory.create(
            observation,
            PageClassification(PageKind.AWAKENING_SELECTION, 0.9, "ocr"),
            source,
        )
        self.assertEqual(awakening.page_kind, PageKind.AWAKENING_SELECTION)
        selection = factory.create(
            observation,
            PageClassification(PageKind.SKILL_SET_SELECTION, 0.9, "ocr"),
            source,
        )
        self.assertEqual(selection.page_kind, PageKind.SKILL_SET_SELECTION)
        confirmation = factory.create(
            observation,
            PageClassification(PageKind.SKILL_SET_ACQUIRE_CONFIRM, 0.9, "ocr"),
            source,
        )
        self.assertEqual(
            confirmation.page_kind,
            PageKind.SKILL_SET_ACQUIRE_CONFIRM,
        )


if __name__ == "__main__":
    unittest.main()
