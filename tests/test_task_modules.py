from __future__ import annotations

import unittest

from uma_assistant.domain.enums import FactorType
from uma_assistant.domain.models import (
    AlarmSkillPreset,
    EndingSkillPreset,
    InheritanceFactorPreset,
    InheritanceFactorTarget,
    InheritanceStarRequirement,
    MultiRoundTask,
    SkillPresetRule,
)
from uma_assistant.engines.factors import FactorCandidate, FactorValue
from uma_assistant.engines.skills import SkillOffer
from uma_assistant.workflows.alarm_retry import AlarmRetryHandler
from uma_assistant.workflows.alarm_skill_reader import SkillAcquireReport
from uma_assistant.workflows.awakening_evolution import AwakeningEvolutionHandler
from uma_assistant.workflows.ending_skill import EndingSkillHandler
from uma_assistant.workflows.hot_spring_event import HotSpringEventHandler
from uma_assistant.workflows.page_contracts import (
    CompletionActions,
    DescriptionOmissionState,
    EvolutionOption,
    PageActionError,
    PageKind,
)
from uma_assistant.workflows.round_transition import RoundTransitionHandler
from uma_assistant.workflows.regained_factor import RegainedFactorHandler
from uma_assistant.workflows.rounds import RoundOutcome
from uma_assistant.workflows.settlement_advance import SettlementAdvanceHandler
from uma_assistant.workflows.specified_factor import (
    SpecifiedFactorHandler,
    choose_specified_factor_id,
)
from uma_assistant.workflows.task_module import TaskModuleResult
from uma_assistant.workflows.task_orchestrator import TaskDispatcherHandlers
from uma_assistant.workflows.training_start import TrainingPreparationHandler
from uma_assistant.workflows.training_tp_recovery import TrainingTpRecoveryHandler


class SimplePage:
    def __init__(self, page_kind: str) -> None:
        self.page_kind = page_kind


class TrainingTpRecoveryTests(unittest.TestCase):
    def _success_flow(self, after_start_kind: str = PageKind.TRAINING_ACTIVE):
        actions: list[tuple] = []

        class StartPage:
            page_kind = PageKind.TRAINING_START

            def click_start(self):
                actions.append(("click_start",))
                return SimplePage(after_start_kind)

        class QuantityPage:
            page_kind = PageKind.TP_QUANTITY_CONFIRM

            def __init__(self, recovery_list):
                self.recovery_list = recovery_list

            def confirm_one(self):
                actions.append(("confirm_one",))
                return self.recovery_list

        class RecoveryListPage:
            page_kind = PageKind.TP_RECOVERY_LIST

            def __init__(self):
                self.quantity = QuantityPage(self)

            def use_item_once(self, item_name: str):
                actions.append(("use_item_once", item_name))
                return self.quantity

            def close(self):
                actions.append(("close",))
                return StartPage()

        recovery_list = RecoveryListPage()

        class PromptPage:
            page_kind = PageKind.TP_SHORTAGE_PROMPT

            def open_recovery_list(self):
                actions.append(("open_recovery_list",))
                return recovery_list

        return PromptPage(), actions

    def test_uses_one_fixed_bottle_and_restarts_training(self) -> None:
        page, actions = self._success_flow()
        result = TrainingTpRecoveryHandler().run(page)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["item_name"], "タフネス30")
        self.assertEqual(result.details["quantity"], 1)
        self.assertEqual(result.details["resulting_page_kind"], PageKind.TRAINING_ACTIVE)
        self.assertEqual(
            actions,
            [
                ("open_recovery_list",),
                ("use_item_once", "タフネス30"),
                ("confirm_one",),
                ("close",),
                ("click_start",),
            ],
        )

    def test_returns_not_required_when_no_tp_prompt_is_visible(self) -> None:
        result = TrainingTpRecoveryHandler().run(SimplePage(PageKind.TRAINING_ACTIVE))
        self.assertEqual(result.status, "not_required")

    def test_pauses_if_one_bottle_did_not_clear_tp_shortage(self) -> None:
        page, actions = self._success_flow(PageKind.TP_SHORTAGE_PROMPT)
        result = TrainingTpRecoveryHandler().run(page)
        self.assertEqual(result.status, "paused")
        self.assertIn("仍提示TP不足", result.reason)
        self.assertEqual(sum(1 for item in actions if item[0] == "use_item_once"), 1)


class AwakeningEvolutionTests(unittest.TestCase):
    def test_awakening_page_selects_no_evolution_then_decide_and_confirm(self) -> None:
        actions: list[str] = []

        class SelectionPage:
            page_kind = PageKind.AWAKENING_SELECTION
            context = "awakening"
            evolution_options = (
                EvolutionOption("evo_a", "進化後A"),
                EvolutionOption("evo_b", "進化後B"),
                EvolutionOption("evo_negative", "進化しない", is_negative=True),
                EvolutionOption("evo_disabled", "進化後D", state="disabled"),
                EvolutionOption("evo_selected", "進化後E", state="selected"),
            )

            def select_evolution_option(self, option_key: str) -> None:
                actions.append(f"select:{option_key}")

            def submit(self):
                actions.append("submit")
                return ConfirmationPage()

        class ConfirmationPage:
            page_kind = PageKind.AWAKENING_CONFIRM

            def confirm(self):
                actions.append("confirm")
                return SimplePage(PageKind.COMPLETION_CONFIRM)

        result = AwakeningEvolutionHandler().run(SelectionPage())
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["options_clicked"], ["evo_negative"])
        self.assertEqual(
            actions,
            ["select:evo_negative", "submit", "confirm"],
        )

    def test_returns_not_required_when_evolution_page_is_not_present(self) -> None:
        result = AwakeningEvolutionHandler().run(SimplePage(PageKind.COMPLETION_CONFIRM))
        self.assertEqual(result.status, "not_required")

    def test_resume_from_confirmation_page_finishes_without_reselecting_options(self) -> None:
        actions: list[str] = []

        class ConfirmationPage:
            page_kind = PageKind.AWAKENING_CONFIRM

            def confirm(self):
                actions.append("confirm")
                return SimplePage(PageKind.REGAINED_FACTOR_SELECTION)

        result = AwakeningEvolutionHandler().run(ConfirmationPage())
        self.assertEqual(result.status, "completed")
        self.assertTrue(result.details["resumed_from_confirmation"])
        self.assertEqual(actions, ["confirm"])

    def test_processes_character_then_scenario_evolution_pages_in_order(self) -> None:
        actions: list[str] = []

        class SecondSelectionPage:
            page_kind = PageKind.AWAKENING_SELECTION
            context = "scenario"
            evolution_options = (EvolutionOption("scenario_evo", "剧本通用进化"),)

            def select_evolution_option(self, option_key: str) -> None:
                actions.append(f"select:{option_key}")

            def submit(self):
                actions.append("submit:scenario")
                return SecondConfirmationPage()

        class SecondConfirmationPage:
            page_kind = PageKind.AWAKENING_CONFIRM

            def confirm(self):
                actions.append("confirm:scenario")
                return SimplePage(PageKind.REGAINED_FACTOR_SELECTION)

        class FirstConfirmationPage:
            page_kind = PageKind.AWAKENING_CONFIRM

            def confirm(self):
                actions.append("confirm:character")
                return SecondSelectionPage()

        class FirstSelectionPage:
            page_kind = PageKind.AWAKENING_SELECTION
            context = "awakening"
            evolution_options = (
                EvolutionOption("character_evo", "马娘自身进化"),
                EvolutionOption("character_no", "進化しない", is_negative=True),
            )

            def select_evolution_option(self, option_key: str) -> None:
                actions.append(f"select:{option_key}")

            def submit(self):
                actions.append("submit:character")
                return FirstConfirmationPage()

        result = AwakeningEvolutionHandler().run(FirstSelectionPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["pages_handled"], 2)
        self.assertEqual(
            result.details["options_clicked"],
            ["character_no", "scenario_evo"],
        )
        self.assertEqual(
            actions,
            [
                "select:character_no",
                "submit:character",
                "confirm:character",
                "select:scenario_evo",
                "submit:scenario",
                "confirm:scenario",
            ],
        )

    def test_single_awakening_page_selects_no_evolution_for_every_group(self) -> None:
        actions: list[str] = []

        class TwoGroupPage:
            page_kind = PageKind.AWAKENING_SELECTION
            context = "awakening"
            evolution_options = (
                EvolutionOption("evolved_1", "星奔光天"),
                EvolutionOption("no_evolution_1", "進化しない", is_negative=True),
                EvolutionOption("evolved_2a", "天意の彼方"),
                EvolutionOption("evolved_2b", "久遠の天際"),
                EvolutionOption("no_evolution_2", "進化しない", is_negative=True),
            )

            def select_evolution_option(self, option_key: str) -> None:
                actions.append(f"select:{option_key}")

            def submit(self):
                actions.append("submit")
                return SimplePage(PageKind.REGAINED_FACTOR_SELECTION)

        result = AwakeningEvolutionHandler().run(TwoGroupPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(
            actions,
            [
                "select:no_evolution_1",
                "select:no_evolution_2",
                "submit",
            ],
        )

    def test_awakening_page_without_no_evolution_option_pauses(self) -> None:
        class SelectionPage:
            page_kind = PageKind.AWAKENING_SELECTION
            context = "awakening"
            evolution_options = (EvolutionOption("evolved", "星奔光天"),)

        result = AwakeningEvolutionHandler().run(SelectionPage())

        self.assertEqual(result.status, "paused")
        self.assertIn("進化しない", result.reason)

    def test_advances_evolution_result_animation_page(self) -> None:
        actions: list[str] = []

        class AnimationPage:
            page_kind = PageKind.EVOLUTION_RESULT_ANIMATION

            def advance(self):
                actions.append("tap")
                return SimplePage(PageKind.RESULT_REWARD)

        result = AwakeningEvolutionHandler().run(AnimationPage())
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.steps, ["advance_evolution_result_animation"])
        self.assertEqual(result.details["next_page_kind"], PageKind.RESULT_REWARD)
        self.assertEqual(actions, ["tap"])


class SpecifiedFactorTests(unittest.TestCase):
    def _preset(self) -> InheritanceFactorPreset:
        return InheritanceFactorPreset(
            preset_id="factor_ui",
            account_id="account",
            name="指定因子",
            specified_factor_type="pink",
            specified_factor_id="pink_turf",
            specified_factor_type_secondary="blue",
            specified_factor_id_secondary="blue_speed",
        )

    def _flow(self, selectable: dict[str, bool]):
        actions: list[tuple] = []

        class FinalConfirmPage:
            page_kind = PageKind.FACTOR_CONFIRM

            def confirm(self):
                actions.append(("confirm",))
                return SimplePage(PageKind.COMPLETION_CONFIRM)

        class SelectionPage:
            page_kind = PageKind.FACTOR_SELECTION

            def is_factor_selectable(self, factor_id: str) -> bool:
                actions.append(("selectable", factor_id))
                return bool(selectable[factor_id])

            def select_factor(self, factor_id: str):
                actions.append(("select_factor", factor_id))
                return FinalConfirmPage()

        class FirstConfirmPage:
            page_kind = PageKind.FACTOR_CONFIRM

            def open_factor_selection(self):
                actions.append(("change",))
                return SelectionPage()

            def confirm(self):
                raise AssertionError("初始确认页不应直接确认")

        class CompletionPage:
            page_kind = PageKind.COMPLETION_CONFIRM

            def open_specified_factor(self):
                actions.append(("open_specified_factor",))
                return FirstConfirmPage()

        return CompletionPage(), actions

    def test_primary_factor_uses_fixed_single_entry_flow(self) -> None:
        page, actions = self._flow({"pink_turf": True, "blue_speed": True})
        result = SpecifiedFactorHandler(self._preset()).run(page)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["factor_id"], "pink_turf")
        self.assertFalse(result.details["fallback_used"])
        self.assertEqual(
            actions,
            [
                ("open_specified_factor",),
                ("change",),
                ("selectable", "pink_turf"),
                ("select_factor", "pink_turf"),
                ("confirm",),
            ],
        )

    def test_disabled_primary_attempts_secondary_without_checking_secondary(self) -> None:
        page, actions = self._flow({"pink_turf": False, "blue_speed": False})
        result = SpecifiedFactorHandler(self._preset()).run(page)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["factor_id"], "blue_speed")
        self.assertEqual(result.details["priority"], 2)
        self.assertTrue(result.details["fallback_used"])
        selectable_checks = [item[1] for item in actions if item[0] == "selectable"]
        self.assertEqual(selectable_checks, ["pink_turf"])
        self.assertIn(("select_factor", "blue_speed"), actions)

    def test_choice_helper_does_not_check_secondary_availability(self) -> None:
        chosen = choose_specified_factor_id(
            "pink_turf",
            "blue_speed",
            primary_disabled=True,
        )
        self.assertEqual(chosen, ("blue_speed", 2, True))

    def test_resume_from_selection_page_can_select_and_confirm(self) -> None:
        actions: list[tuple] = []

        class ConfirmationPage:
            page_kind = PageKind.FACTOR_CONFIRM

            def confirm(self):
                actions.append(("confirm",))
                return SimplePage(PageKind.COMPLETION_CONFIRM)

        class SelectionPage:
            page_kind = PageKind.FACTOR_SELECTION

            def is_factor_selectable(self, factor_id: str) -> bool:
                actions.append(("selectable", factor_id))
                return True

            def select_factor(self, factor_id: str):
                actions.append(("select_factor", factor_id))
                return ConfirmationPage()

        result = SpecifiedFactorHandler(self._preset()).run(SelectionPage())
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["factor_id"], "pink_turf")
        self.assertEqual(
            actions,
            [
                ("selectable", "pink_turf"),
                ("select_factor", "pink_turf"),
                ("confirm",),
            ],
        )


class HotSpringEventTests(unittest.TestCase):
    def test_handler_clicks_skip_twice_and_returns_to_auto_wait(self) -> None:
        calls: list[str] = []

        class EventPage:
            page_kind = PageKind.HOT_SPRING_EVENT

            def start_super_skip(self):
                calls.append("start_super_skip")
                return SimplePage(PageKind.TRAINING_ACTIVE)

        result = HotSpringEventHandler().run(EventPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "hot_spring_super_skip_started")
        self.assertEqual(result.steps, ["start_super_skip"])
        self.assertEqual(result.details["next_page_kind"], PageKind.TRAINING_ACTIVE)
        self.assertEqual(calls, ["start_super_skip"])

    def test_handler_pauses_when_event_action_fails(self) -> None:
        class FailingPage:
            page_kind = PageKind.HOT_SPRING_EVENT

            def start_super_skip(self):
                raise PageActionError("第二次点击后未离开温泉事件")

        result = HotSpringEventHandler().run(FailingPage())

        self.assertEqual(result.status, "paused")
        self.assertIn("未离开温泉事件", result.reason)

    def test_handler_returns_not_required_for_other_page(self) -> None:
        result = HotSpringEventHandler().run(SimplePage(PageKind.TRAINING_MAIN))
        self.assertEqual(result.status, "not_required")


class AlarmRetryTests(unittest.TestCase):
    def _preset(self, *, policy: str = "pause") -> AlarmSkillPreset:
        return AlarmSkillPreset(
            preset_id="alarm_retry_ui",
            account_id="account",
            name="闹钟技能",
            enabled=True,
            rules=[
                SkillPresetRule("skill_s1", "技能一", priority=1),
                SkillPresetRule("skill_s2", "技能二", priority=2),
                SkillPresetRule("skill_s3", "技能三", priority=1),
                SkillPresetRule("skill_lv3", "低提示技能", priority=1),
            ],
            preferred_hint_levels=[5, 4],
            no_match_policy=policy,
        )

    def test_task_alarm_limit_is_passed_to_runtime_handler(self) -> None:
        task = MultiRoundTask(
            task_id="task_alarm_limit",
            name="闹钟上限",
            max_alarm_per_run=2,
        )
        handlers = TaskDispatcherHandlers.from_task(task)
        retry_handler = handlers.alarm_retry_factory(2)
        self.assertEqual(retry_handler.max_alarm_per_run, 2)
        self.assertEqual(retry_handler.alarms_used, 2)

    def test_one_scan_batch_learns_lv5_then_lv4_and_rematches(self) -> None:
        actions: list[tuple] = []

        class DialogPage:
            page_kind = PageKind.ALARM_DIALOG

            def open_skill_page(self):
                actions.append(("open_skill_page",))
                return SkillPage()

            def rematch(self):
                actions.append(("rematch",))
                return SimplePage(PageKind.TRAINING_ACTIVE)

        dialog = DialogPage()

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = 120
            description_omission = DescriptionOmissionState.ON
            offers = (
                SkillOffer("skill_s1", "技能一", 5, 80),
                SkillOffer("skill_s2", "技能二", 5, 50),
                SkillOffer("skill_s3", "技能三", 4, 30),
                SkillOffer("skill_lv3", "低提示技能", 3, 10),
            )

            def acquire(self, skill_ids):
                actions.append(("acquire", tuple(skill_ids)))
                return dialog

            def leave_without_learning(self):
                actions.append(("leave_without_learning",))
                return dialog

        class FailurePage:
            page_kind = PageKind.ALARM_FAILURE

            def open_alarm_dialog(self):
                actions.append(("open_alarm_dialog",))
                return dialog

        result = AlarmRetryHandler(self._preset(), max_alarm_per_run=5).run(FailurePage())
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["learned_skill_ids"], ["skill_s1", "skill_s3"])
        self.assertEqual(result.details["alarms_used"], 1)
        self.assertEqual(
            actions,
            [
                ("open_alarm_dialog",),
                ("open_skill_page",),
                ("acquire", ("skill_s1", "skill_s3")),
                ("rematch",),
            ],
        )

    def test_resume_from_skill_selection_continues_alarm_batch(self) -> None:
        actions: list[tuple] = []

        class DialogPage:
            page_kind = PageKind.ALARM_DIALOG

            def rematch(self):
                actions.append(("rematch",))
                return SimplePage(PageKind.TRAINING_ACTIVE)

        dialog = DialogPage()

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = 120
            description_omission = DescriptionOmissionState.ON
            offers = (
                SkillOffer("skill_s1", "技能一", 5, 80),
                SkillOffer("skill_s3", "技能三", 4, 30),
            )

            def acquire(self, skill_ids):
                actions.append(("acquire", tuple(skill_ids)))
                return dialog

            def leave_without_learning(self):
                raise AssertionError("恢复技能页后应直接继续该批次")

        result = AlarmRetryHandler(
            self._preset(),
            max_alarm_per_run=5,
            alarms_used=1,
        ).run(SkillPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.steps[0], "resume_skill_page")
        self.assertEqual(result.details["learned_skill_ids"], ["skill_s1", "skill_s3"])
        self.assertEqual(result.details["alarms_used"], 2)
        self.assertEqual(
            actions,
            [("acquire", ("skill_s1", "skill_s3")), ("rematch",)],
        )

    def test_alarm_skill_batch_starts_from_scanned_bottom_and_skips_missing(self) -> None:
        actions: list[tuple] = []

        class DialogPage:
            page_kind = PageKind.ALARM_DIALOG

            def open_skill_page(self):
                actions.append(("open_skill_page",))
                return SkillPage()

            def rematch(self):
                actions.append(("rematch",))
                return SimplePage(PageKind.TRAINING_ACTIVE)

        dialog = DialogPage()

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = 120
            description_omission = DescriptionOmissionState.ON
            offers = (
                SkillOffer("skill_s1", "技能一", 5, 80),
                SkillOffer("skill_s3", "技能三", 4, 30),
            )

            def acquire_with_report(self, skill_ids, *, start_from_current=False):
                ids = tuple(skill_ids)
                actions.append(("acquire_report", ids, bool(start_from_current)))
                return dialog, SkillAcquireReport(
                    requested_ids=ids,
                    selected_ids=("skill_s1",),
                    skipped={"skill_s3": "not_found"},
                )

            def leave_without_learning(self):
                raise AssertionError("已提交技能批次后不应走无学习返回")

        class FailurePage:
            page_kind = PageKind.ALARM_FAILURE

            def open_alarm_dialog(self):
                actions.append(("open_alarm_dialog",))
                return dialog

        result = AlarmRetryHandler(self._preset(), max_alarm_per_run=5).run(FailurePage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["learned_skill_ids"], ["skill_s1"])
        self.assertNotIn("select_skill_skill_s3", result.steps)
        self.assertEqual(
            actions,
            [
                ("open_alarm_dialog",),
                ("open_skill_page",),
                ("acquire_report", ("skill_s1", "skill_s3"), True),
                ("rematch",),
            ],
        )

    def test_learned_skill_page_is_left_before_alarm_rematch(self) -> None:
        actions: list[tuple] = []

        class DialogPage:
            page_kind = PageKind.ALARM_DIALOG

            def open_skill_page(self):
                actions.append(("open_skill_page",))
                return SkillPage()

            def rematch(self):
                actions.append(("rematch",))
                return SimplePage(PageKind.TRAINING_ACTIVE)

        dialog = DialogPage()

        class ReturnedSkillPage:
            page_kind = PageKind.SKILL_SELECTION

            def leave_without_learning(self):
                actions.append(("leave_without_learning",))
                return dialog

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = 120
            description_omission = DescriptionOmissionState.ON
            offers = (SkillOffer("skill_s1", "技能一", 5, 80),)

            def acquire(self, skill_ids):
                actions.append(("acquire", tuple(skill_ids)))
                return ReturnedSkillPage()

            def leave_without_learning(self):
                raise AssertionError("学习完成后应由返回页面执行返回")

        result = AlarmRetryHandler(self._preset(), max_alarm_per_run=5).run(dialog)

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["learned_skill_ids"], ["skill_s1"])
        self.assertIn("leave_skill_page_after_learning", result.steps)
        self.assertEqual(
            actions,
            [
                ("open_skill_page",),
                ("acquire", ("skill_s1",)),
                ("leave_without_learning",),
                ("rematch",),
            ],
        )

    def test_failed_rematches_repeat_until_max_alarm_limit(self) -> None:
        actions: list[str] = []

        class FailurePage:
            page_kind = PageKind.ALARM_FAILURE

            def __init__(self, name: str):
                self.name = name

            def open_alarm_dialog(self):
                actions.append(f"open_dialog:{self.name}")
                return DialogPage()

            def continue_without_rematch(self):
                actions.append(f"continue_without_rematch:{self.name}")
                return SimplePage(PageKind.TRAINING_ACTIVE)

        class DialogPage:
            page_kind = PageKind.ALARM_DIALOG

            def rematch(self):
                actions.append("rematch")
                return FailurePage(f"loss{sum(1 for item in actions if item == 'rematch')}")

        result = AlarmRetryHandler(None, max_alarm_per_run=2).run(FailurePage("initial"))
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "alarm_limit_reached_continue_without_rematch")
        self.assertEqual(result.details["alarms_used"], 2)
        self.assertTrue(result.details["continued_without_rematch"])
        self.assertEqual(sum(1 for item in actions if item == "rematch"), 2)
        self.assertEqual(
            actions,
            [
                "open_dialog:initial",
                "rematch",
                "open_dialog:loss1",
                "rematch",
                "continue_without_rematch:loss2",
            ],
        )

    def test_zero_alarm_limit_continues_without_opening_alarm_dialog(self) -> None:
        actions: list[str] = []

        class FailurePage:
            page_kind = PageKind.ALARM_FAILURE

            def open_alarm_dialog(self):
                raise AssertionError("上限为 0 时不应打开闹钟确认框")

            def continue_without_rematch(self):
                actions.append("continue_without_rematch")
                return SimplePage(PageKind.TRAINING_ACTIVE)

        result = AlarmRetryHandler(None, max_alarm_per_run=0).run(FailurePage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "alarm_retry_disabled_continue_without_rematch")
        self.assertEqual(actions, ["continue_without_rematch"])
        self.assertEqual(result.steps, ["continue_without_rematch"])

    def test_exhausted_alarm_on_dialog_cancels_then_continues_when_still_on_failure_page(self) -> None:
        actions: list[str] = []

        class FailurePage:
            page_kind = PageKind.ALARM_FAILURE

            def continue_without_rematch(self):
                actions.append("failure_continue_without_rematch")
                return SimplePage(PageKind.TRAINING_ACTIVE)

        class DialogPage:
            page_kind = PageKind.ALARM_DIALOG

            def cancel(self):
                actions.append("cancel_alarm_dialog")
                return FailurePage()

            def rematch(self):
                raise AssertionError("已达到上限时不应再次重赛")

        result = AlarmRetryHandler(
            None,
            max_alarm_per_run=2,
            alarms_used=2,
        ).run(DialogPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "alarm_limit_reached_continue_without_rematch")
        self.assertEqual(
            actions,
            ["cancel_alarm_dialog", "failure_continue_without_rematch"],
        )
        self.assertEqual(
            result.steps,
            ["cancel_alarm_dialog", "continue_without_rematch"],
        )

    def test_cancelled_alarm_dialog_does_not_click_next_when_auto_already_resumed(self) -> None:
        actions: list[str] = []

        class DialogPage:
            page_kind = PageKind.ALARM_DIALOG

            def cancel(self):
                actions.append("cancel_alarm_dialog")
                return SimplePage(PageKind.TRAINING_MAIN)

        result = AlarmRetryHandler(
            None,
            max_alarm_per_run=1,
            alarms_used=1,
        ).run(DialogPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(actions, ["cancel_alarm_dialog"])
        self.assertEqual(
            result.steps,
            ["cancel_alarm_dialog", "auto_resumed_after_alarm_dialog_cancel"],
        )
        self.assertEqual(result.details["resulting_page_kind"], PageKind.TRAINING_MAIN)

    def test_unexpected_page_after_opening_alarm_dialog_pauses_without_attribute_error(self) -> None:
        class FailurePage:
            page_kind = PageKind.ALARM_FAILURE

            def open_alarm_dialog(self):
                return SimplePage(PageKind.TRAINING_MAIN)

        result = AlarmRetryHandler(None, max_alarm_per_run=5).run(FailurePage())

        self.assertEqual(result.status, "paused")
        self.assertIn("未进入 ALARM_DIALOG", result.reason)
        self.assertEqual(result.steps, ["open_alarm_dialog"])

    def test_unexpected_page_after_reopening_alarm_dialog_pauses_safely(self) -> None:
        class FailurePage:
            page_kind = PageKind.ALARM_FAILURE

            def open_alarm_dialog(self):
                return SimplePage(PageKind.TRAINING_MAIN)

        class DialogPage:
            page_kind = PageKind.ALARM_DIALOG

            def rematch(self):
                return FailurePage()

        result = AlarmRetryHandler(None, max_alarm_per_run=2).run(DialogPage())

        self.assertEqual(result.status, "paused")
        self.assertIn("再次打开闹钟确认框后未进入 ALARM_DIALOG", result.reason)
        self.assertEqual(result.details["alarms_used"], 1)

    def test_no_match_continue_retry_skips_learning_and_rematches(self) -> None:
        actions: list[str] = []

        class DialogPage:
            page_kind = PageKind.ALARM_DIALOG

            def open_skill_page(self):
                return SkillPage()

            def rematch(self):
                actions.append("rematch")
                return SimplePage(PageKind.TRAINING_ACTIVE)

        dialog = DialogPage()

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = 0
            description_omission = DescriptionOmissionState.ON
            offers = (SkillOffer("skill_s1", "技能一", 5, 50),)

            def acquire(self, skill_ids):
                raise AssertionError("不应学习技能")

            def leave_without_learning(self):
                actions.append("leave_without_learning")
                return dialog

        result = AlarmRetryHandler(
            self._preset(policy="continue_retry"),
            max_alarm_per_run=5,
        ).run(dialog)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["learned_skill_ids"], [])
        self.assertEqual(actions, ["leave_without_learning", "rematch"])

    def test_legacy_pause_policy_still_continues_when_no_skill_is_learnable(self) -> None:
        actions: list[str] = []

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = 120
            description_omission = DescriptionOmissionState.ON
            offers = ()

            def acquire(self, skill_ids):
                raise AssertionError

            def leave_without_learning(self):
                actions.append("leave_without_learning")
                return DialogPage()

        class DialogPage:
            page_kind = PageKind.ALARM_DIALOG

            def open_skill_page(self):
                return SkillPage()

            def rematch(self):
                actions.append("rematch")
                return SimplePage(PageKind.TRAINING_ACTIVE)

        result = AlarmRetryHandler(self._preset(policy="pause"), max_alarm_per_run=5).run(
            DialogPage()
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["alarms_used"], 1)
        self.assertEqual(result.details["learned_skill_ids"], [])
        self.assertEqual(actions, ["leave_without_learning", "rematch"])

    def test_description_omission_off_is_toggled_before_reading_compact_list(self) -> None:
        actions: list[str] = []
        events: list[tuple[str, str, dict]] = []

        class EventLog:
            def write(self, kind: str, message: str, **details) -> None:
                events.append((kind, message, details))

        class DialogPage:
            page_kind = PageKind.ALARM_DIALOG

            def open_skill_page(self):
                return SkillPage()

            def rematch(self):
                actions.append("rematch")
                return SimplePage(PageKind.TRAINING_ACTIVE)

        dialog = DialogPage()

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = 120
            description_omission = DescriptionOmissionState.OFF

            @property
            def offers(self):
                if self.description_omission is not DescriptionOmissionState.ON:
                    raise AssertionError("说明省略 OFF 时不应按紧凑布局读取技能")
                return (SkillOffer("skill_s1", "技能一", 5, 80),)

            def enable_description_omission(self):
                actions.append("enable_description_omission")
                self.description_omission = DescriptionOmissionState.ON
                return self

            def acquire(self, skill_ids):
                actions.append(f"acquire:{','.join(skill_ids)}")
                return dialog

        result = AlarmRetryHandler(
            self._preset(),
            event_log=EventLog(),
        ).run(dialog)

        self.assertEqual(result.status, "completed")
        self.assertEqual(
            actions,
            [
                "enable_description_omission",
                "acquire:skill_s1",
                "rematch",
            ],
        )
        self.assertIn(
            "task.alarm_retry.description_omission_toggled",
            [event[0] for event in events],
        )

    def test_description_omission_already_on_does_not_click_toggle(self) -> None:
        events: list[tuple[str, str, dict]] = []

        class EventLog:
            def write(self, kind: str, message: str, **details) -> None:
                events.append((kind, message, details))

        class DialogPage:
            page_kind = PageKind.ALARM_DIALOG

            def open_skill_page(self):
                return SkillPage()

            def rematch(self):
                return SimplePage(PageKind.TRAINING_ACTIVE)

        dialog = DialogPage()

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = 120
            description_omission = DescriptionOmissionState.ON
            offers = (SkillOffer("skill_s1", "技能一", 5, 80),)

            def enable_description_omission(self):
                raise AssertionError("ON 状态不应重复点击开关")

            def acquire(self, skill_ids):
                return dialog

        result = AlarmRetryHandler(
            self._preset(),
            event_log=EventLog(),
        ).run(dialog)

        self.assertEqual(result.status, "completed")
        event_kinds = [event[0] for event in events]
        self.assertIn("task.alarm_retry.description_omission_already_on", event_kinds)
        self.assertNotIn("task.alarm_retry.description_omission_toggled", event_kinds)

    def test_description_omission_unknown_pauses_safely(self) -> None:
        events: list[tuple[str, str, dict]] = []

        class EventLog:
            def write(self, kind: str, message: str, **details) -> None:
                events.append((kind, message, details))

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = 120
            description_omission = DescriptionOmissionState.UNKNOWN
            offers = (SkillOffer("skill_s1", "技能一", 5, 80),)

            def enable_description_omission(self):
                raise AssertionError("无法识别状态时不应盲点开关")

        class DialogPage:
            page_kind = PageKind.ALARM_DIALOG

            def open_skill_page(self):
                return SkillPage()

            def rematch(self):
                raise AssertionError("说明省略无法识别时不应重赛")

        result = AlarmRetryHandler(
            self._preset(),
            event_log=EventLog(),
        ).run(DialogPage())

        self.assertEqual(result.status, "paused")
        self.assertIn("无法识别", result.reason)
        failed = [
            event for event in events
            if event[0] == "task.alarm_retry.description_omission_failed"
        ]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0][2]["failure_reason"], "state_unknown")

    def test_description_omission_still_off_after_toggle_pauses(self) -> None:
        events: list[tuple[str, str, dict]] = []

        class EventLog:
            def write(self, kind: str, message: str, **details) -> None:
                events.append((kind, message, details))

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = 120
            description_omission = DescriptionOmissionState.OFF
            offers = (SkillOffer("skill_s1", "技能一", 5, 80),)

            def enable_description_omission(self):
                return self

            def acquire(self, skill_ids):
                raise AssertionError("说明省略未开启时不应学习技能")

        class DialogPage:
            page_kind = PageKind.ALARM_DIALOG

            def open_skill_page(self):
                return SkillPage()

            def rematch(self):
                raise AssertionError("说明省略未开启时不应重赛")

        result = AlarmRetryHandler(
            self._preset(),
            event_log=EventLog(),
        ).run(DialogPage())

        self.assertEqual(result.status, "paused")
        self.assertIn("仍未变为 ON", result.reason)
        failed = [
            event for event in events
            if event[0] == "task.alarm_retry.description_omission_failed"
        ]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0][2]["failure_reason"], "not_on_after_toggle")


class EndingSkillTests(unittest.TestCase):
    def _preset(self) -> EndingSkillPreset:
        return EndingSkillPreset(
            preset_id="ending_skill_ui",
            account_id="account",
            name="结局技能",
            enabled=True,
            rules=[
                SkillPresetRule("base", "基础白技能", priority=1, stage_level=1, kind="purchase"),
                SkillPresetRule("gold1", "金色技能一", priority=1, stage_level=1, kind="purchase"),
                SkillPresetRule(
                    "evolve1",
                    "进化技能一",
                    priority=1,
                    stage_level=1,
                    kind="upgrade",
                    upgrade_from_id="base",
                    reserve_first=True,
                ),
                SkillPresetRule("gold2", "金色技能二", priority=2, stage_level=2, kind="purchase"),
            ],
        )

    def test_default_entry_only_enters_and_returns_without_legacy_learning(self) -> None:
        events: list[tuple[str, str, dict]] = []

        class EventLog:
            def write(self, kind: str, message: str, **details) -> None:
                events.append((kind, message, details))

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION

            def __init__(self) -> None:
                self.back_calls = 0
                self.skill_points_reads = 0
                self.scan_calls = 0
                self.acquire_calls = 0
                self.target_calls = 0

            @property
            def skill_points(self):
                self.skill_points_reads += 1
                return 500

            def set_target_skill_ids(self, skill_ids):
                self.target_calls += 1

            def scan_skill_catalog_wheel(self):
                self.scan_calls += 1
                raise AssertionError("旧扫描流程不应执行")

            def acquire_with_report_cached(self, skill_ids, *, start_from_current=True):
                self.acquire_calls += 1
                raise AssertionError("旧缓存购买流程不应执行")

            def acquire_with_report(self, skill_ids, *, start_from_current=False):
                self.acquire_calls += 1
                raise AssertionError("旧购买流程不应执行")

            def back_to_completion_confirm(self):
                self.back_calls += 1
                return SimplePage(PageKind.COMPLETION_CONFIRM)

        skill_page = SkillPage()
        opens = 0

        class CompletionPage:
            page_kind = PageKind.COMPLETION_CONFIRM

            def open_ending_skills(self):
                nonlocal opens
                opens += 1
                return skill_page

        result = EndingSkillHandler(
            self._preset(),
            event_log=EventLog(),
        ).run(CompletionPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "ending_skill_page_entry_only")
        self.assertEqual(
            result.steps,
            ["open_ending_skill_page", "return_to_completion_confirm"],
        )
        self.assertTrue(result.details["legacy_learning_disabled"])
        self.assertTrue(result.details["entered_skill_page"])
        self.assertTrue(result.details["returned_to_completion_confirm"])
        self.assertEqual(opens, 1)
        self.assertEqual(skill_page.back_calls, 1)
        self.assertEqual(skill_page.skill_points_reads, 0)
        self.assertEqual(skill_page.scan_calls, 0)
        self.assertEqual(skill_page.acquire_calls, 0)
        self.assertEqual(skill_page.target_calls, 0)
        self.assertTrue(
            any(
                kind == "task.ending_skill"
                and "旧学习流程已下线" in message
                for kind, message, _details in events
            )
        )

    def test_preset_group_one_click_flow_does_not_require_app_preset(self) -> None:
        actions: list[tuple] = []

        class ConfirmPage:
            page_kind = PageKind.SKILL_SET_ACQUIRE_CONFIRM

            def confirm_acquire(self):
                actions.append(("confirm",))
                return skill_page

        class GroupPage:
            page_kind = PageKind.SKILL_SET_SELECTION

            def acquire_preset_group(self, group_number):
                actions.append(("acquire_group", group_number))
                return ConfirmPage()

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION

            def open_skill_set_selection(self):
                actions.append(("open_skill_set_selection",))
                return GroupPage()

            def back_to_completion_confirm(self):
                actions.append(("back",))
                return SimplePage(PageKind.COMPLETION_CONFIRM)

        class CompletionPage:
            page_kind = PageKind.COMPLETION_CONFIRM

            def open_ending_skills(self):
                actions.append(("open_ending_skills",))
                return skill_page

        skill_page = SkillPage()
        result = EndingSkillHandler(
            None,
            preset_group_enabled=True,
            preset_group_slot=3,
        ).run(CompletionPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "ending_skill_preset_group_completed")
        self.assertEqual(result.details["preset_group"], 3)
        self.assertTrue(result.details["preset_group_acquired"])
        self.assertEqual(
            result.steps,
            [
                "open_ending_skill_page",
                "open_skill_set_selection",
                "select_skill_set_group_3",
                "confirm_skill_set_acquire",
                "return_to_completion_confirm",
            ],
        )
        self.assertEqual(
            actions,
            [
                ("open_ending_skills",),
                ("open_skill_set_selection",),
                ("acquire_group", 3),
                ("confirm",),
                ("back",),
            ],
        )

    def test_preset_group_flow_resumes_from_selection_dialog(self) -> None:
        actions: list[tuple] = []

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION

            def back_to_completion_confirm(self):
                actions.append(("back",))
                return SimplePage(PageKind.COMPLETION_CONFIRM)

        skill_page = SkillPage()

        class ConfirmPage:
            page_kind = PageKind.SKILL_SET_ACQUIRE_CONFIRM

            def confirm_acquire(self):
                actions.append(("confirm",))
                return skill_page

        class GroupPage:
            page_kind = PageKind.SKILL_SET_SELECTION

            def acquire_preset_group(self, group_number):
                actions.append(("acquire_group", group_number))
                return ConfirmPage()

        result = EndingSkillHandler(
            None,
            preset_group_enabled=True,
            preset_group_slot=10,
        ).run(GroupPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(
            result.steps,
            [
                "select_skill_set_group_10",
                "confirm_skill_set_acquire",
                "return_to_completion_confirm",
            ],
        )
        self.assertEqual(actions, [("acquire_group", 10), ("confirm",), ("back",)])

    def test_preset_group_rejects_invalid_slot_before_entering_page(self) -> None:
        result = EndingSkillHandler(
            None,
            preset_group_enabled=True,
            preset_group_slot=11,
        ).run(SimplePage(PageKind.COMPLETION_CONFIRM))

        self.assertEqual(result.status, "paused")
        self.assertIn("1～10", result.reason)
        self.assertEqual(result.steps, [])

    def test_processes_levels_with_purchase_before_upgrade_batches(self) -> None:
        actions: list[tuple] = []
        prices = {"base": 100, "gold1": 100, "evolve1": 200, "gold2": 100}

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION

            def __init__(self, points: int, owned: set[str]):
                self.skill_points = points
                self.owned = set(owned)

            @property
            def offers(self):
                return tuple(
                    SkillOffer(
                        skill_id=skill_id,
                        name=skill_id,
                        hint_level=1,
                        price=price,
                        owned=skill_id in self.owned,
                    )
                    for skill_id, price in prices.items()
                )

            def acquire(self, skill_ids):
                ids = tuple(skill_ids)
                actions.append(("acquire", ids))
                self.owned.update(ids)
                self.skill_points -= sum(prices[skill_id] for skill_id in ids)
                return self

            def acquire_with_report(self, skill_ids, *, start_from_current=False):
                ids = tuple(skill_ids)
                actions.append(("acquire_batch", ids, bool(start_from_current)))
                self.owned.update(ids)
                self.skill_points -= sum(prices[skill_id] for skill_id in ids)
                return self, SkillAcquireReport(
                    requested_ids=ids,
                    selected_ids=ids,
                )

            def back_to_completion_confirm(self):
                actions.append(("back",))
                return SimplePage(PageKind.COMPLETION_CONFIRM)

        skill_page = SkillPage(points=500, owned=set())

        class CompletionPage:
            page_kind = PageKind.COMPLETION_CONFIRM

            def open_ending_skills(self):
                actions.append(("open",))
                return skill_page

        result = EndingSkillHandler(self._preset(), legacy_learning_enabled=True).run(CompletionPage())
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["levels_processed"], [1, 2])
        self.assertEqual(result.details["learned_skill_ids"], ["base", "gold1", "gold2"])
        self.assertEqual(result.details["upgraded_skill_ids"], ["evolve1"])
        self.assertEqual(
            actions,
            [
                ("open",),
                ("acquire_batch", ("base", "gold1", "gold2"), True),
                ("acquire_batch", ("evolve1",), True),
                ("back",),
            ],
        )

    def test_rescans_once_when_remaining_points_can_buy_more_rules(self) -> None:
        events: list[tuple[str, str, dict]] = []
        actions: list[tuple] = []

        class EventLog:
            def write(self, kind: str, message: str, **details) -> None:
                events.append((kind, message, details))

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = 500

            def __init__(self) -> None:
                self._offers = [SkillOffer("base", "base", 1, 100)]
                self.rescans = 0

            @property
            def offers(self):
                return tuple(self._offers)

            def rescan_offers(self):
                self.rescans += 1
                actions.append(("rescan",))
                self._offers.append(SkillOffer("late", "late", 1, 100))
                return tuple(self._offers)

            def acquire_with_report(self, skill_ids, *, start_from_current=False):
                ids = tuple(skill_ids)
                actions.append(("acquire_batch", ids, bool(start_from_current)))
                return self, SkillAcquireReport(requested_ids=ids, selected_ids=ids)

            def back_to_completion_confirm(self):
                actions.append(("back",))
                return SimplePage(PageKind.COMPLETION_CONFIRM)

        skill_page = SkillPage()

        class CompletionPage:
            page_kind = PageKind.COMPLETION_CONFIRM

            def open_ending_skills(self):
                return skill_page

        preset = EndingSkillPreset(
            preset_id="p",
            account_id="account",
            name="结局技能",
            enabled=True,
            rules=[
                SkillPresetRule("base", "base", priority=1, stage_level=1, kind="purchase"),
                SkillPresetRule("late", "late", priority=1, stage_level=1, kind="purchase"),
            ],
        )

        result = EndingSkillHandler(preset, event_log=EventLog(), legacy_learning_enabled=True).run(CompletionPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["learned_skill_ids"], ["base", "late"])
        self.assertEqual(skill_page.rescans, 1)
        self.assertEqual(
            actions,
            [
                ("rescan",),
                ("acquire_batch", ("base", "late"), True),
                ("back",),
            ],
        )
        rescans = [
            item for item in events
            if item[0] == "task.ending_skill" and "反向复查" in item[1]
        ]
        self.assertEqual(len(rescans), 1)
        self.assertEqual(rescans[0][2]["added_skill_ids"], ["late"])

    def test_ending_skill_sets_configured_targets_before_scanning(self) -> None:
        actions: list[tuple] = []

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = 200

            def __init__(self) -> None:
                self._targets: tuple[str, ...] = ()

            def set_target_skill_ids(self, skill_ids):
                self._targets = tuple(skill_ids)
                actions.append(("targets", self._targets))

            @property
            def offers(self):
                actions.append(("offers", self._targets))
                return (SkillOffer("base", "base", 1, 100),)

            def acquire_with_report(self, skill_ids, *, start_from_current=False):
                ids = tuple(skill_ids)
                actions.append(("acquire", ids))
                return self, SkillAcquireReport(requested_ids=ids, selected_ids=ids)

            def back_to_completion_confirm(self):
                return SimplePage(PageKind.COMPLETION_CONFIRM)

        class CompletionPage:
            page_kind = PageKind.COMPLETION_CONFIRM

            def open_ending_skills(self):
                return SkillPage()

        preset = EndingSkillPreset(
            preset_id="p",
            account_id="account",
            name="结局技能",
            enabled=True,
            rules=[
                SkillPresetRule("base", "base", priority=1, stage_level=1, kind="purchase"),
                SkillPresetRule(
                    "evolve",
                    "evolve",
                    priority=1,
                    stage_level=1,
                    kind="upgrade",
                    upgrade_from_id="base",
                ),
            ],
        )

        result = EndingSkillHandler(preset, legacy_learning_enabled=True).run(CompletionPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(actions[0], ("targets", ("base", "evolve")))
        self.assertEqual(actions[1], ("offers", ("base", "evolve")))

    def test_purchase_refreshes_same_page_and_then_upgrades_double_circle(self) -> None:
        actions: list[tuple] = []

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION

            def __init__(self) -> None:
                self.skill_points = 250
                self.owned: set[str] = set()
                self.refresh_count = 0

            @property
            def offers(self):
                if "single" in self.owned:
                    return (
                        SkillOffer("single", "冬ウマ娘○", 5, 100, owned=True),
                        SkillOffer(
                            "double",
                            "冬ウマ娘◎",
                            5,
                            100,
                            select_enabled=self.skill_points >= 100,
                        ),
                    )
                return (
                    SkillOffer(
                        "single",
                        "冬ウマ娘○",
                        5,
                        100,
                        select_enabled=True,
                    ),
                )

            def refresh_offers(self, previous_offers=()):
                self.refresh_count += 1
                actions.append(("refresh", self.refresh_count))
                return self.offers

            def acquire_with_report(self, skill_ids, *, start_from_current=False):
                ids = tuple(skill_ids)
                actions.append(("acquire", ids))
                prices = {"single": 100, "double": 100}
                self.owned.update(ids)
                self.skill_points -= sum(prices[item] for item in ids)
                return self, SkillAcquireReport(
                    requested_ids=ids,
                    selected_ids=ids,
                )

            def back_to_completion_confirm(self):
                return SimplePage(PageKind.COMPLETION_CONFIRM)

        skill_page = SkillPage()

        class CompletionPage:
            page_kind = PageKind.COMPLETION_CONFIRM

            def open_ending_skills(self):
                return skill_page

        preset = EndingSkillPreset(
            preset_id="p",
            account_id="account",
            name="双圈",
            enabled=True,
            rules=[
                SkillPresetRule(
                    "single",
                    "冬ウマ娘○",
                    priority=1,
                    stage_level=1,
                    kind="purchase",
                ),
                SkillPresetRule(
                    "double",
                    "冬ウマ娘◎",
                    priority=1,
                    stage_level=1,
                    kind="upgrade",
                    upgrade_from_id="single",
                ),
            ],
        )
        result = EndingSkillHandler(preset, legacy_learning_enabled=True).run(CompletionPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["learned_skill_ids"], ["single"])
        self.assertEqual(result.details["upgraded_skill_ids"], ["double"])
        self.assertEqual(skill_page.skill_points, 50)
        self.assertGreaterEqual(skill_page.refresh_count, 2)
        self.assertEqual(
            actions[:3],
            [
                ("acquire", ("single",)),
                ("refresh", 1),
                ("acquire", ("double",)),
            ],
        )

    def test_missing_upgrade_target_after_purchase_triggers_full_refresh(self) -> None:
        actions: list[tuple] = []

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION

            def __init__(self) -> None:
                self.skill_points = 160
                self.purchased = False
                self.upgraded = False
                self.full_refresh_count = 0

            @property
            def offers(self):
                if not self.purchased:
                    return (
                        SkillOffer(
                            "single",
                            "冬ウマ娘○",
                            5,
                            100,
                            select_enabled=True,
                        ),
                    )
                return (
                    SkillOffer("single", "冬ウマ娘○", 5, 100, owned=True),
                )

            def refresh_offers(self, previous_offers=()):
                actions.append(("viewport_refresh",))
                return self.offers

            def refresh_all_offers(self):
                self.full_refresh_count += 1
                actions.append(("full_refresh",))
                if not self.purchased:
                    return self.offers
                return (
                    SkillOffer("single", "冬ウマ娘○", 5, 100, owned=True),
                    SkillOffer(
                        "double",
                        "冬ウマ娘◎",
                        5,
                        60,
                        owned=self.upgraded,
                        select_enabled=not self.upgraded and self.skill_points >= 60,
                    ),
                )

            def acquire_with_report(self, skill_ids, *, start_from_current=False):
                ids = tuple(skill_ids)
                actions.append(("acquire", ids))
                if "single" in ids:
                    self.purchased = True
                    self.skill_points -= 100
                if "double" in ids:
                    self.upgraded = True
                    self.skill_points -= 60
                return self, SkillAcquireReport(
                    requested_ids=ids,
                    selected_ids=ids,
                )

            def back_to_completion_confirm(self):
                return SimplePage(PageKind.COMPLETION_CONFIRM)

        skill_page = SkillPage()

        class CompletionPage:
            page_kind = PageKind.COMPLETION_CONFIRM

            def open_ending_skills(self):
                return skill_page

        preset = EndingSkillPreset(
            preset_id="p",
            account_id="account",
            name="双圈",
            enabled=True,
            rules=[
                SkillPresetRule(
                    "single",
                    "冬ウマ娘○",
                    priority=1,
                    stage_level=1,
                    kind="purchase",
                ),
                SkillPresetRule(
                    "double",
                    "冬ウマ娘◎",
                    priority=1,
                    stage_level=1,
                    kind="upgrade",
                    upgrade_from_id="single",
                ),
            ],
        )

        result = EndingSkillHandler(preset, legacy_learning_enabled=True).run(CompletionPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["learned_skill_ids"], ["single"])
        self.assertEqual(result.details["upgraded_skill_ids"], ["double"])
        self.assertEqual(skill_page.skill_points, 0)
        self.assertEqual(skill_page.full_refresh_count, 1)
        self.assertIn(("full_refresh",), actions)

    def test_viewport_refresh_exposes_upgrade_before_full_rescan(self) -> None:
        actions: list[tuple] = []

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION

            def __init__(self) -> None:
                self.skill_points = 300
                self.purchased = False
                self.upgraded: set[str] = set()
                self.full_refresh_count = 0

            @property
            def offers(self):
                if not self.purchased:
                    return (
                        SkillOffer("single", "冬ウマ娘○", 5, 100, select_enabled=True),
                    )
                result = [SkillOffer("single", "冬ウマ娘○", 5, 100, owned=True)]
                result.append(
                    SkillOffer(
                        "double",
                        "冬ウマ娘◎",
                        5,
                        100,
                        owned="double" in self.upgraded,
                        select_enabled=(
                            "double" not in self.upgraded and self.skill_points >= 100
                        ),
                    )
                )
                return tuple(result)

            def refresh_offers(self, previous_offers=()):
                actions.append(("viewport_refresh",))
                return self.offers

            def refresh_all_offers(self):
                self.full_refresh_count += 1
                actions.append(("full_refresh",))
                return self.offers

            def acquire_with_report(self, skill_ids, *, start_from_current=False):
                ids = tuple(skill_ids)
                actions.append(("acquire", ids))
                if "single" in ids:
                    self.purchased = True
                self.upgraded.update(item for item in ids if item == "double")
                self.skill_points -= 100 * len(ids)
                return self, SkillAcquireReport(requested_ids=ids, selected_ids=ids)

            def back_to_completion_confirm(self):
                return SimplePage(PageKind.COMPLETION_CONFIRM)

        skill_page = SkillPage()

        class CompletionPage:
            page_kind = PageKind.COMPLETION_CONFIRM

            def open_ending_skills(self):
                return skill_page

        preset = EndingSkillPreset(
            preset_id="p",
            account_id="account",
            name="先轻量刷新",
            enabled=True,
            rules=[
                SkillPresetRule(
                    "single",
                    "冬ウマ娘○",
                    priority=1,
                    stage_level=1,
                    kind="purchase",
                ),
                SkillPresetRule(
                    "double",
                    "冬ウマ娘◎",
                    priority=1,
                    stage_level=1,
                    kind="upgrade",
                    upgrade_from_id="single",
                ),
                SkillPresetRule(
                    "missing_upgrade",
                    "本轮不可用双圈◎",
                    priority=1,
                    stage_level=1,
                    kind="upgrade",
                    upgrade_from_id="single",
                ),
            ],
        )

        result = EndingSkillHandler(preset, legacy_learning_enabled=True).run(CompletionPage())

        acquisitions = [item[1] for item in actions if item[0] == "acquire"]
        self.assertEqual(result.status, "completed")
        self.assertEqual(acquisitions, [("single",), ("double",)])
        self.assertEqual(skill_page.full_refresh_count, 1)
        self.assertEqual(result.details["upgraded_skill_ids"], ["double"])
        self.assertGreater(
            actions.index(("full_refresh",)),
            actions.index(("acquire", ("double",))),
        )

    def test_purchase_refresh_does_not_retry_unaffordable_or_owned_double_circle(self) -> None:
        for owned, points, expected_reason in (
            (False, 150, "reserved_or_insufficient_points"),
            (True, 250, "already_owned"),
        ):
            with self.subTest(owned=owned, points=points):
                actions: list[tuple] = []

                class SkillPage:
                    page_kind = PageKind.SKILL_SELECTION

                    def __init__(self) -> None:
                        self.skill_points = points
                        self.initial_double_owned = owned
                        self.single_owned = False

                    @property
                    def offers(self):
                        if self.single_owned:
                            return (
                                SkillOffer("single", "冬ウマ娘○", 5, 100, owned=True),
                                SkillOffer(
                                    "double",
                                    "冬ウマ娘◎",
                                    5,
                                    100,
                                    owned=self.initial_double_owned,
                                    select_enabled=(
                                        not self.initial_double_owned
                                        and self.skill_points >= 100
                                    ),
                                ),
                            )
                        return (
                            SkillOffer(
                                "single",
                                "冬ウマ娘○",
                                5,
                                100,
                                select_enabled=True,
                            ),
                        )

                    def refresh_offers(self, previous_offers=()):
                        return self.offers

                    def acquire_with_report(self, skill_ids, *, start_from_current=False):
                        ids = tuple(skill_ids)
                        actions.append(("acquire", ids))
                        if "single" in ids:
                            self.single_owned = True
                            self.skill_points -= 100
                        return self, SkillAcquireReport(
                            requested_ids=ids,
                            selected_ids=ids,
                        )

                    def back_to_completion_confirm(self):
                        return SimplePage(PageKind.COMPLETION_CONFIRM)

                skill_page = SkillPage()

                class CompletionPage:
                    page_kind = PageKind.COMPLETION_CONFIRM

                    def open_ending_skills(self):
                        return skill_page

                preset = EndingSkillPreset(
                    preset_id="p",
                    account_id="account",
                    name="双圈",
                    enabled=True,
                    rules=[
                        SkillPresetRule(
                            "single",
                            "冬ウマ娘○",
                            priority=1,
                            stage_level=1,
                            kind="purchase",
                        ),
                        SkillPresetRule(
                            "double",
                            "冬ウマ娘◎",
                            priority=1,
                            stage_level=1,
                            kind="upgrade",
                            upgrade_from_id="single",
                        ),
                    ],
                )
                result = EndingSkillHandler(preset, legacy_learning_enabled=True).run(CompletionPage())

                self.assertEqual(result.status, "completed")
                self.assertEqual(result.details["learned_skill_ids"], ["single"])
                self.assertEqual(result.details["upgraded_skill_ids"], [])
                self.assertEqual(result.details["skipped_reasons"].get("double"), expected_reason)
                self.assertEqual(actions, [("acquire", ("single",))])

    def test_skips_missing_optional_targets_without_pausing(self) -> None:
        actions: list[tuple] = []

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = 500

            @property
            def offers(self):
                return (
                    SkillOffer("base", "base", 1, 100),
                    SkillOffer("gold1", "gold1", 1, 100),
                )

            def acquire_with_report(self, skill_ids, *, start_from_current=False):
                ids = tuple(skill_ids)
                actions.append(("acquire_batch", ids, bool(start_from_current)))
                return self, SkillAcquireReport(
                    requested_ids=ids,
                    selected_ids=(ids[0],),
                    skipped={ids[1]: "not_found"},
                )

            def back_to_completion_confirm(self):
                actions.append(("back",))
                return SimplePage(PageKind.COMPLETION_CONFIRM)

        class CompletionPage:
            page_kind = PageKind.COMPLETION_CONFIRM

            def open_ending_skills(self):
                actions.append(("open",))
                return SkillPage()

        preset = EndingSkillPreset(
            preset_id="p",
            account_id="account",
            name="结局技能",
            enabled=True,
            rules=[
                SkillPresetRule("base", "base", priority=1, stage_level=1, kind="purchase"),
                SkillPresetRule("gold1", "gold1", priority=1, stage_level=1, kind="purchase"),
            ],
        )
        result = EndingSkillHandler(preset, legacy_learning_enabled=True).run(CompletionPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["learned_skill_ids"], ["base"])
        self.assertEqual(result.details["skipped_skill_ids"], ["gold1"])
        self.assertEqual(result.details["skipped_reasons"], {"gold1": "not_found"})
        self.assertEqual(
            actions,
            [
                ("open",),
                ("acquire_batch", ("base", "gold1"), True),
                ("back",),
            ],
        )

    def test_retries_not_found_ending_skill_after_full_refresh_rediscovers_it(self) -> None:
        actions: list[tuple] = []

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = 500

            def __init__(self) -> None:
                self.full_refreshed = False
                self.base_owned = False

            @property
            def offers(self):
                return (
                    SkillOffer("base", "base", 1, 100, owned=self.base_owned),
                    SkillOffer("late", "末脚", 1, 100),
                )

            def refresh_offers(self, previous_offers=()):
                return tuple(previous_offers)

            def refresh_all_offers(self):
                self.full_refreshed = True
                actions.append(("full_refresh",))
                return self.offers

            def acquire_with_report(self, skill_ids, *, start_from_current=False):
                ids = tuple(skill_ids)
                actions.append(("acquire_batch", ids, bool(start_from_current)))
                selected = []
                skipped = {}
                for skill_id in ids:
                    if skill_id == "late" and not self.full_refreshed:
                        skipped[skill_id] = "not_found"
                    else:
                        selected.append(skill_id)
                        self.skill_points -= 100
                        if skill_id == "base":
                            self.base_owned = True
                return self, SkillAcquireReport(
                    requested_ids=ids,
                    selected_ids=tuple(selected),
                    skipped=skipped,
                )

            def back_to_completion_confirm(self):
                actions.append(("back",))
                return SimplePage(PageKind.COMPLETION_CONFIRM)

        class CompletionPage:
            page_kind = PageKind.COMPLETION_CONFIRM

            def open_ending_skills(self):
                actions.append(("open",))
                return SkillPage()

        preset = EndingSkillPreset(
            preset_id="p",
            account_id="account",
            name="结局技能",
            enabled=True,
            rules=[
                SkillPresetRule("base", "base", priority=1, stage_level=1, kind="purchase"),
                SkillPresetRule("late", "末脚", priority=1, stage_level=1, kind="purchase"),
            ],
        )

        result = EndingSkillHandler(preset, legacy_learning_enabled=True).run(CompletionPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["learned_skill_ids"], ["base", "late"])
        self.assertEqual(result.details["skipped_reasons"], {})
        self.assertEqual(
            actions,
            [
                ("open",),
                ("acquire_batch", ("base", "late"), True),
                ("full_refresh",),
                ("acquire_batch", ("late",), True),
                ("back",),
            ],
        )

    def test_retries_not_found_skill_when_upgrade_refresh_rediscovers_it(self) -> None:
        actions: list[tuple] = []

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = 500

            def __init__(self) -> None:
                self.full_refreshed = False
                self.owned: set[str] = set()

            @property
            def offers(self):
                result = [
                    SkillOffer("base", "base", 1, 100, owned="base" in self.owned),
                    SkillOffer(
                        "late",
                        "末脚",
                        1,
                        100,
                        owned="late" in self.owned,
                        select_enabled="late" not in self.owned,
                    ),
                ]
                if self.full_refreshed:
                    result.append(
                        SkillOffer(
                            "evolve",
                            "base",
                            1,
                            100,
                            owned="evolve" in self.owned,
                            select_enabled="evolve" not in self.owned,
                        )
                    )
                return tuple(result)

            def refresh_offers(self, previous_offers=()):
                return self.offers

            def refresh_all_offers(self):
                self.full_refreshed = True
                actions.append(("full_refresh",))
                return self.offers

            def acquire_with_report(self, skill_ids, *, start_from_current=False):
                ids = tuple(skill_ids)
                actions.append(("acquire_batch", ids, bool(start_from_current)))
                selected = []
                skipped = {}
                for skill_id in ids:
                    if skill_id == "late" and not self.full_refreshed:
                        skipped[skill_id] = "not_found"
                        continue
                    selected.append(skill_id)
                    self.owned.add(skill_id)
                    self.skill_points -= 100
                return self, SkillAcquireReport(
                    requested_ids=ids,
                    selected_ids=tuple(selected),
                    skipped=skipped,
                )

            def back_to_completion_confirm(self):
                actions.append(("back",))
                return SimplePage(PageKind.COMPLETION_CONFIRM)

        class CompletionPage:
            page_kind = PageKind.COMPLETION_CONFIRM

            def open_ending_skills(self):
                actions.append(("open",))
                return SkillPage()

        preset = EndingSkillPreset(
            preset_id="p",
            account_id="account",
            name="结局技能",
            enabled=True,
            rules=[
                SkillPresetRule("base", "base", priority=1, stage_level=1, kind="purchase"),
                SkillPresetRule("late", "末脚", priority=1, stage_level=1, kind="purchase"),
                SkillPresetRule(
                    "evolve",
                    "base",
                    priority=1,
                    stage_level=1,
                    kind="upgrade",
                    upgrade_from_id="base",
                ),
            ],
        )

        result = EndingSkillHandler(preset, legacy_learning_enabled=True).run(CompletionPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["learned_skill_ids"], ["base", "late"])
        self.assertEqual(result.details["upgraded_skill_ids"], ["evolve"])
        self.assertEqual(result.details["skipped_reasons"], {})
        self.assertIn(("full_refresh",), actions)

    def test_returns_not_required_when_preset_is_disabled(self) -> None:
        preset = EndingSkillPreset("p", "a", "空方案", enabled=False)
        result = EndingSkillHandler(preset, legacy_learning_enabled=True).run(SimplePage(PageKind.COMPLETION_CONFIRM))
        self.assertEqual(result.status, "not_required")

    def test_no_learnable_offers_return_to_completion_without_pausing(self) -> None:
        actions: list[str] = []

        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = 120
            offers = ()

            def acquire(self, skill_ids):
                raise AssertionError("没有可学习技能时不应执行 acquire")

            def back_to_completion_confirm(self):
                actions.append("back")
                return SimplePage(PageKind.COMPLETION_CONFIRM)

        class CompletionPage:
            page_kind = PageKind.COMPLETION_CONFIRM

            def open_ending_skills(self):
                actions.append("open")
                return SkillPage()

        result = EndingSkillHandler(self._preset(), legacy_learning_enabled=True).run(CompletionPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["learned_skill_ids"], [])
        self.assertEqual(result.details["upgraded_skill_ids"], [])
        self.assertEqual(result.details["levels_processed"], [1, 2])
        self.assertEqual(actions, ["open", "back"])

    def test_pauses_when_skill_page_has_no_skill_points(self) -> None:
        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = None
            offers = ()

            def acquire(self, skill_ids):
                raise AssertionError

            def back_to_completion_confirm(self):
                raise AssertionError

        class CompletionPage:
            page_kind = PageKind.COMPLETION_CONFIRM

            def open_ending_skills(self):
                return SkillPage()

        result = EndingSkillHandler(self._preset(), legacy_learning_enabled=True).run(CompletionPage())
        self.assertEqual(result.status, "paused")
        self.assertIn("技能点", result.reason)


class SettlementAdvanceTests(unittest.TestCase):
    def test_clicks_through_known_settlement_pages_to_completion_popup(self) -> None:
        actions: list[tuple] = []

        class CompletionPopup:
            page_kind = PageKind.COMPLETION_POPUP

            def completion_actions(self):
                return CompletionActions(True, True)

            def continue_training(self):
                raise AssertionError

            def return_home(self):
                raise AssertionError

        completion = CompletionPopup()

        class AdvancePage:
            def __init__(self, kind: str, action: str, next_page):
                self.page_kind = kind
                self.action = action
                self.next_page = next_page

            def action_kind(self) -> str:
                return self.action

            def wait_until_action_ready(self) -> bool:
                return True

            def advance(self):
                actions.append((self.page_kind, self.action))
                return self.next_page

        event = AdvancePage(PageKind.EVENT_REWARD, "next", completion)
        reward = AdvancePage(PageKind.RESULT_REWARD, "next", event)
        result_page = AdvancePage(PageKind.RESULT_REWARD, "next", reward)
        title = AdvancePage(PageKind.TITLE_POPUP, "decide", result_page)
        detail = AdvancePage(PageKind.UMA_DETAIL, "close", title)

        result = SettlementAdvanceHandler().run(detail)
        self.assertEqual(result.status, "completed")
        self.assertTrue(result.details["continue_available"])
        self.assertTrue(result.details["home_available"])
        self.assertEqual(
            result.details["handled_pages"],
            [
                PageKind.UMA_DETAIL,
                PageKind.TITLE_POPUP,
                PageKind.RESULT_REWARD,
                PageKind.RESULT_REWARD,
                PageKind.EVENT_REWARD,
            ],
        )
        self.assertEqual(
            result.steps,
            [
                "settlement_click_close",
                "settlement_click_decide",
                "settlement_click_next",
                "settlement_click_next",
                "settlement_click_next",
            ],
        )
        self.assertNotIn((PageKind.COMPLETION_POPUP, "continue"), actions)

    def test_pauses_when_event_reward_button_is_not_ready(self) -> None:
        class EventPage:
            page_kind = PageKind.EVENT_REWARD

            def action_kind(self) -> str:
                return "next"

            def wait_until_action_ready(self) -> bool:
                return False

            def advance(self):
                raise AssertionError

        result = SettlementAdvanceHandler().run(EventPage())
        self.assertEqual(result.status, "paused")
        self.assertIn("尚未可用", result.reason)

    def test_hands_off_to_regained_factor_selection_after_reward_page(self) -> None:
        regained = SimplePage(PageKind.REGAINED_FACTOR_SELECTION)

        class RewardPage:
            page_kind = PageKind.RESULT_REWARD

            def action_kind(self) -> str:
                return "next"

            def wait_until_action_ready(self) -> bool:
                return True

            def advance(self):
                return regained

        result = SettlementAdvanceHandler().run(RewardPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "settlement_handoff")
        self.assertTrue(result.details["settlement_handoff"])
        self.assertEqual(
            result.details["next_page_kind"],
            PageKind.REGAINED_FACTOR_SELECTION,
        )
        self.assertEqual(result.details["handled_pages"], [PageKind.RESULT_REWARD])

    def test_pauses_with_observed_page_kind_when_reward_advance_ends_unknown(self) -> None:
        class RewardPage:
            page_kind = PageKind.RESULT_REWARD

            def action_kind(self) -> str:
                return "next"

            def wait_until_action_ready(self) -> bool:
                return True

            def advance(self):
                return SimplePage("unknown")

        result = SettlementAdvanceHandler().run(RewardPage())

        self.assertEqual(result.status, "paused")
        self.assertEqual(result.details["observed_page_kind"], "unknown")
        self.assertEqual(result.details["handled_pages"], [PageKind.RESULT_REWARD])

    def test_returns_not_required_on_unknown_page(self) -> None:
        result = SettlementAdvanceHandler().run(SimplePage("unknown"))
        self.assertEqual(result.status, "not_required")


class RoundTransitionTests(unittest.TestCase):
    class Popup:
        page_kind = PageKind.COMPLETION_POPUP

        def __init__(self, *, continue_kind=PageKind.TRAINING_MAIN, home_kind=PageKind.HOME):
            self.continue_kind = continue_kind
            self.home_kind = home_kind
            self.actions: list[str] = []

        def completion_actions(self):
            return CompletionActions(True, True)

        def continue_training(self):
            self.actions.append("continue")
            return SimplePage(self.continue_kind)

        def return_home(self):
            self.actions.append("home")
            return SimplePage(self.home_kind)

    def _task(self, max_rounds: int = 3) -> MultiRoundTask:
        return MultiRoundTask(
            task_id="task_loop",
            name="循环任务",
            max_rounds=max_rounds,
            max_alarm_per_run=5,
        )

    def test_run_again_clicks_continue_and_routes_to_training(self) -> None:
        popup = self.Popup()
        result = RoundTransitionHandler(
            self._task(),
            RoundOutcome(1, False, True),
        ).run(popup)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["next_page"], "training_active")
        self.assertEqual(popup.actions, ["continue"])

    def test_run_again_can_route_back_to_training_preparation(self) -> None:
        popup = self.Popup(continue_kind=PageKind.SCENARIO_SELECT)
        result = RoundTransitionHandler(
            self._task(),
            RoundOutcome(1, False, True),
        ).run(popup)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["next_page"], "training_preparation")

    def test_goal_met_returns_home_and_finishes(self) -> None:
        popup = self.Popup()
        result = RoundTransitionHandler(
            self._task(),
            RoundOutcome(1, True, True),
        ).run(popup)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["termination"], "success")
        self.assertEqual(popup.actions, ["home"])

    def test_unsaved_result_pauses_without_popup_click(self) -> None:
        popup = self.Popup()
        result = RoundTransitionHandler(
            self._task(),
            RoundOutcome(1, True, False),
        ).run(popup)
        self.assertEqual(result.status, "paused")
        self.assertEqual(result.reason, "result_not_safely_saved")
        self.assertEqual(popup.actions, [])


class TrainingPreparationTests(unittest.TestCase):
    @staticmethod
    def _task() -> MultiRoundTask:
        return MultiRoundTask(
            task_id="task_prepare",
            name="训练准备",
            max_rounds=1,
        )

    def test_last_used_flow_runs_from_home_to_training_active(self) -> None:
        actions: list[str] = []

        class ActivePage(SimplePage):
            pass

        active = ActivePage(PageKind.TRAINING_ACTIVE)

        class FinalPage:
            page_kind = PageKind.FINAL_CONFIRM

            def open_trainer_ability_settings(self):
                raise AssertionError("未启用训练员能力预设时不应调用")

            def click_start(self):
                actions.append("click_start")
                return active

        final_page = FinalPage()

        class InheritancePage:
            page_kind = PageKind.INHERITANCE_FORMATION

            def continue_with_current(self):
                actions.append("continue_inheritance")
                return final_page

        class StepPage:
            def __init__(self, kind: str, action: str, next_page):
                self.page_kind = kind
                self.action = action
                self.next_page = next_page

            def continue_with_current(self):
                actions.append(self.action)
                return self.next_page

        inheritance = InheritancePage()
        support = StepPage(PageKind.SUPPORT_CONFIRMATION, "continue_support", inheritance)
        character = StepPage(
            PageKind.TRAINING_CHARACTER_SELECT,
            "continue_character",
            support,
        )
        scenario = StepPage(PageKind.SCENARIO_SELECT, "continue_scenario", character)

        class Home:
            page_kind = PageKind.HOME

            def enter_training(self):
                actions.append("enter_training")
                return scenario

        result = TrainingPreparationHandler(self._task()).run(Home())
        self.assertEqual(result.status, "completed")
        self.assertTrue(result.details["entered_training"])
        self.assertFalse(result.details["tp_recovery_used"])
        self.assertEqual(
            actions,
            [
                "enter_training",
                "continue_scenario",
                "continue_character",
                "continue_support",
                "continue_inheritance",
                "click_start",
            ],
        )

    def test_home_entry_is_retried_when_first_click_returns_loading_home(self) -> None:
        actions: list[str] = []
        active = SimplePage(PageKind.TRAINING_ACTIVE)

        class ReadyHome:
            page_kind = PageKind.HOME_MENU

            def enter_training(self):
                actions.append("enter_training_ready")
                return active

        class LoadingHome:
            page_kind = PageKind.HOME_MENU

            def enter_training(self):
                actions.append("enter_training_loading")
                return ReadyHome()

        result = TrainingPreparationHandler(self._task()).run(LoadingHome())

        self.assertEqual(result.status, "completed")
        self.assertEqual(actions, ["enter_training_loading", "enter_training_ready"])

    def test_inheritance_continue_and_default_trainer_ability_confirmation_run_before_start(self) -> None:
        actions: list[str] = []
        active = SimplePage(PageKind.TRAINING_ACTIVE)

        class FinalOnPage:
            page_kind = PageKind.FINAL_CONFIRM
            auto_setting_on = True

            def open_trainer_ability_settings(self):
                raise AssertionError("已经是 ON 时不应打开设置弹窗")

            def click_start(self):
                actions.append("click_start")
                return active

        final_on = FinalOnPage()

        class SettingsPage:
            page_kind = PageKind.TRAINER_ABILITY_SETTINGS

            def confirm_default(self):
                actions.append("confirm_default_trainer_ability")
                return final_on

        class FinalOffPage:
            page_kind = PageKind.FINAL_CONFIRM
            auto_setting_on = False

            def open_trainer_ability_settings(self):
                actions.append("open_trainer_ability_settings")
                return SettingsPage()

            def click_start(self):
                raise AssertionError("应按确认后的 ON 最终确认页开始")

        final_page = FinalOffPage()

        class InheritancePage:
            page_kind = PageKind.INHERITANCE_FORMATION

            def continue_with_current(self):
                actions.append("continue_inheritance")
                return final_page

        result = TrainingPreparationHandler(
            self._task(),
            trainer_ability_enabled=True,
        ).run(InheritancePage())
        self.assertEqual(result.status, "completed")
        self.assertEqual(
            actions,
            [
                "continue_inheritance",
                "open_trainer_ability_settings",
                "confirm_default_trainer_ability",
                "click_start",
            ],
        )

    def test_tp_shortage_is_handled_once_and_then_confirms_active_training(self) -> None:
        actions: list[str] = []

        class StartAfterRecovery:
            page_kind = PageKind.TRAINING_START

            def click_start(self):
                actions.append("click_start_after_tp")
                return SimplePage(PageKind.TRAINING_ACTIVE)

        class Quantity:
            page_kind = PageKind.TP_QUANTITY_CONFIRM

            def __init__(self, recovery_list):
                self.recovery_list = recovery_list

            def confirm_one(self):
                actions.append("tp_confirm_one")
                return self.recovery_list

        class RecoveryList:
            page_kind = PageKind.TP_RECOVERY_LIST

            def __init__(self):
                self.quantity = Quantity(self)

            def use_item_once(self, item_name: str):
                actions.append(f"tp_use:{item_name}")
                return self.quantity

            def close(self):
                actions.append("tp_close")
                return StartAfterRecovery()

        recovery_list = RecoveryList()

        class TpPrompt:
            page_kind = PageKind.TP_SHORTAGE_PROMPT

            def open_recovery_list(self):
                actions.append("tp_open")
                return recovery_list

        class FinalPage:
            page_kind = PageKind.FINAL_CONFIRM

            def open_trainer_ability_settings(self):
                raise AssertionError

            def click_start(self):
                actions.append("click_start_tp_prompt")
                return TpPrompt()

        result = TrainingPreparationHandler(self._task()).run(FinalPage())
        self.assertEqual(result.status, "completed")
        self.assertTrue(result.details["tp_recovery_used"])
        self.assertEqual(
            actions,
            [
                "click_start_tp_prompt",
                "tp_open",
                "tp_use:タフネス30",
                "tp_confirm_one",
                "tp_close",
                "click_start_after_tp",
            ],
        )

    def test_auto_startup_chain_runs_after_final_confirm_before_active(self) -> None:
        actions: list[str] = []

        class AutoRunningMain:
            page_kind = PageKind.TRAINING_MAIN
            auto_running = True

        class AutoDialogPage:
            page_kind = PageKind.AUTO_PLAN_DIALOG

            def start_default_auto_plan(self):
                actions.append("start_default_auto_plan")
                return AutoRunningMain()

        class MainBeforeAuto:
            page_kind = PageKind.TRAINING_MAIN
            auto_running = False

            def open_auto_plan(self):
                actions.append("open_auto_plan")
                return AutoDialogPage()

        class RecallCompletePage:
            page_kind = PageKind.RACE_SCHEDULE_RECALL_CONFIRM

            def confirm_schedule_recall(self):
                actions.append("confirm_schedule_recall:complete")
                return MainBeforeAuto()

        class RecallConfirmPage:
            page_kind = PageKind.RACE_SCHEDULE_RECALL_CONFIRM

            def confirm_schedule_recall(self):
                actions.append("confirm_schedule_recall:confirm")
                return RecallCompletePage()

        class EventShorteningPage:
            page_kind = PageKind.TRAINING_OPENING_SKIP
            stage = "event_shortening"

            def skip_opening(self):
                actions.append("skip_opening:event_shortening")
                return RecallConfirmPage()

        class OpeningStoryPage:
            page_kind = PageKind.TRAINING_OPENING_SKIP
            stage = "story"

            def skip_opening(self):
                actions.append("skip_opening:story")
                return EventShorteningPage()

        class FinalPage:
            page_kind = PageKind.FINAL_CONFIRM

            def open_trainer_ability_settings(self):
                raise AssertionError

            def click_start(self):
                actions.append("click_start")
                return OpeningStoryPage()

        result = TrainingPreparationHandler(self._task()).run(FinalPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(
            actions,
            [
                "click_start",
                "skip_opening:story",
                "skip_opening:event_shortening",
                "confirm_schedule_recall:confirm",
                "confirm_schedule_recall:complete",
                "open_auto_plan",
                "start_default_auto_plan",
            ],
        )

    def test_training_main_unknown_auto_state_pauses(self) -> None:
        class UnknownMain:
            page_kind = PageKind.TRAINING_MAIN
            auto_running = None

            def open_auto_plan(self):
                raise AssertionError

        result = TrainingPreparationHandler(self._task()).run(UnknownMain())
        self.assertEqual(result.status, "paused")
        self.assertIn("おまかせ", result.reason)

    def test_removed_formation_slot_fields_cannot_override_continue_current(self) -> None:
        from types import SimpleNamespace

        class FinalPage:
            page_kind = PageKind.FINAL_CONFIRM

            def click_start(self):
                return SimplePage(PageKind.TRAINING_ACTIVE)

        final_page = FinalPage()

        class InheritancePage:
            page_kind = PageKind.INHERITANCE_FORMATION

            def continue_with_current(self):
                return final_page

            def recall_slot(self, set_index: int, slot_index: int):
                raise AssertionError("不应再按种马编成页面和栏位呼出")

        result = TrainingPreparationHandler(
            SimpleNamespace(
                inheritance_setup_mode="formation_slot",
                inheritance_set_index=6,
                inheritance_slot_index=1,
            )
        ).run(InheritancePage())
        self.assertEqual(result.status, "completed")
        self.assertIn("continue_inheritance_with_current", result.steps)

    def test_already_active_training_returns_not_required(self) -> None:
        result = TrainingPreparationHandler(self._task()).run(
            SimplePage(PageKind.TRAINING_ACTIVE)
        )
        self.assertEqual(result.status, "not_required")


class RegainedFactorTests(unittest.TestCase):
    def _preset(self, *, mode: str = "closest") -> InheritanceFactorPreset:
        return InheritanceFactorPreset(
            preset_id="regained_factor_ui",
            account_id="account",
            name="再获得因子",
            enabled=True,
            targets=[
                InheritanceFactorTarget(
                    factor_id="white_skill",
                    display_name_snapshot="白色技能",
                    priority=1,
                    min_count=1,
                    min_level=3,
                )
            ],
            star_requirements=[
                InheritanceStarRequirement(FactorType.PINK, 2, factor_id="pink_turf"),
                InheritanceStarRequirement(FactorType.GREEN, 1),
            ],
            completion_mode=mode,
        )

    def test_selects_best_candidate_with_unique_color_and_specific_factor_rules(self) -> None:
        actions: list[tuple] = []
        candidates = [
            FactorCandidate(
                "pink_mismatch",
                factors=[
                    FactorValue("white_skill", "白色技能", FactorType.WHITE, level=4),
                    FactorValue("pink_dirt", "ダート", FactorType.PINK, stars=3),
                    FactorValue("green_a", "固有", FactorType.GREEN, stars=2),
                ],
            ),
            FactorCandidate(
                "best",
                factors=[
                    FactorValue("white_skill", "白色技能", FactorType.WHITE, level=4),
                    FactorValue("pink_turf", "芝", FactorType.PINK, stars=2),
                    FactorValue("green_a", "固有", FactorType.GREEN, stars=1),
                ],
            ),
            FactorCandidate(
                "white_missing",
                factors=[
                    FactorValue("pink_turf", "芝", FactorType.PINK, stars=3),
                    FactorValue("green_a", "固有", FactorType.GREEN, stars=2),
                ],
            ),
        ]

        class Page:
            page_kind = PageKind.REGAINED_FACTOR_SELECTION

            def scan_candidates(self):
                actions.append(("scan",))
                return candidates

            def select_candidate(self, candidate_id: str):
                actions.append(("select", candidate_id))
                return SimplePage(PageKind.RESULT_REWARD)

        result = RegainedFactorHandler(self._preset()).run(Page())
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["candidate_id"], "best")
        self.assertTrue(result.details["factor_meets_target"])
        self.assertEqual(actions, [("scan",), ("select", "best")])

    def test_exact_mode_pauses_when_white_targets_are_not_met(self) -> None:
        class Page:
            page_kind = PageKind.REGAINED_FACTOR_SELECTION

            def scan_candidates(self):
                return [
                    FactorCandidate(
                        "only",
                        factors=[
                            FactorValue("pink_turf", "芝", FactorType.PINK, stars=3),
                            FactorValue("green_a", "固有", FactorType.GREEN, stars=2),
                        ],
                    )
                ]

            def select_candidate(self, candidate_id: str):
                raise AssertionError("exact 未达标时不应选择候选")

        result = RegainedFactorHandler(self._preset(mode="exact")).run(Page())
        self.assertEqual(result.status, "paused")
        self.assertFalse(result.details["factor_meets_target"])

    def test_duplicate_color_factor_candidate_is_rejected(self) -> None:
        class Page:
            page_kind = PageKind.REGAINED_FACTOR_SELECTION

            def scan_candidates(self):
                return [
                    FactorCandidate(
                        "duplicate_pink",
                        factors=[
                            FactorValue("white_skill", "白色技能", FactorType.WHITE, level=4),
                            FactorValue("pink_turf", "芝", FactorType.PINK, stars=2),
                            FactorValue("pink_dirt", "ダート", FactorType.PINK, stars=2),
                            FactorValue("green_a", "固有", FactorType.GREEN, stars=1),
                        ],
                    )
                ]

            def select_candidate(self, candidate_id: str):
                raise AssertionError("同色重复候选不应被选择")

        result = RegainedFactorHandler(self._preset()).run(Page())
        self.assertEqual(result.status, "paused")
        self.assertIn("硬性", result.reason)


if __name__ == "__main__":
    unittest.main()
