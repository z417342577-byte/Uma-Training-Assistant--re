from __future__ import annotations

import unittest

from uma_assistant.workflows.page_contracts import PageActionError, PageKind
from uma_assistant.workflows.task_trainer_ability import TrainerAbilityPreparationHandler


class FakeEventLog:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict]] = []

    def write(self, kind: str, message: str, **details) -> None:
        self.events.append((kind, message, details))


class TrainerAbilityPreparationHandlerTests(unittest.TestCase):
    def test_auto_setting_already_on_skips_dialog(self) -> None:
        events = FakeEventLog()

        class FinalPage:
            page_kind = PageKind.FINAL_CONFIRM
            auto_setting_on = True

            def open_trainer_ability_settings(self):
                raise AssertionError("已经是 ON 时不应打开弹窗")

        page = FinalPage()
        result = TrainerAbilityPreparationHandler(event_log=events).run(page)

        self.assertTrue(result.completed)
        self.assertEqual(result.reason, "auto_setting_already_on")
        self.assertIs(result.page, page)
        self.assertEqual(result.steps, [])
        self.assertEqual(
            events.events[0][0],
            "task.trainer_ability.auto_setting_already_on",
        )

    def test_off_opens_dialog_and_confirms_game_defaults(self) -> None:
        events = FakeEventLog()
        actions: list[str] = []

        class FinalOnPage:
            page_kind = PageKind.FINAL_CONFIRM
            auto_setting_on = True

        final_on = FinalOnPage()

        class SettingsPage:
            page_kind = PageKind.TRAINER_ABILITY_SETTINGS

            def confirm_default(self):
                actions.append("confirm_default")
                return final_on

        class FinalOffPage:
            page_kind = PageKind.FINAL_CONFIRM
            auto_setting_on = False

            def open_trainer_ability_settings(self):
                actions.append("open_settings")
                return SettingsPage()

        result = TrainerAbilityPreparationHandler(event_log=events).run(FinalOffPage())

        self.assertTrue(result.completed)
        self.assertEqual(result.reason, "auto_setting_enabled_with_defaults")
        self.assertIs(result.page, final_on)
        self.assertEqual(
            result.steps,
            [
                "open_trainer_ability_settings",
                "confirm_default_trainer_ability",
            ],
        )
        self.assertEqual(actions, ["open_settings", "confirm_default"])
        self.assertTrue(result.details["defaults_unchanged"])
        self.assertIn(
            "task.trainer_ability.default_auto_enabled",
            [event[0] for event in events.events],
        )

    def test_unknown_auto_setting_state_pauses_without_opening_dialog(self) -> None:
        class FinalPage:
            page_kind = PageKind.FINAL_CONFIRM
            auto_setting_on = None

            def open_trainer_ability_settings(self):
                raise AssertionError("无法识别状态时不应打开弹窗")

        result = TrainerAbilityPreparationHandler().run(FinalPage())

        self.assertTrue(result.pause)
        self.assertIn("无法识别", result.reason)
        self.assertEqual(result.steps, [])

    def test_still_off_after_default_confirmation_pauses(self) -> None:
        class StillOffPage:
            page_kind = PageKind.FINAL_CONFIRM
            auto_setting_on = False

        class SettingsPage:
            page_kind = PageKind.TRAINER_ABILITY_SETTINGS

            def confirm_default(self):
                return StillOffPage()

        class FinalPage:
            page_kind = PageKind.FINAL_CONFIRM
            auto_setting_on = False

            def open_trainer_ability_settings(self):
                return SettingsPage()

        result = TrainerAbilityPreparationHandler().run(FinalPage())

        self.assertTrue(result.pause)
        self.assertIn("仍未显示自動設定ON", result.reason)
        self.assertEqual(
            result.steps,
            [
                "open_trainer_ability_settings",
                "confirm_default_trainer_ability",
            ],
        )

    def test_open_settings_failure_pauses_as_page_action_error(self) -> None:
        class FinalPage:
            page_kind = PageKind.FINAL_CONFIRM
            auto_setting_on = False

            def open_trainer_ability_settings(self):
                raise PageActionError("点击自动发动设置失败")

        result = TrainerAbilityPreparationHandler().run(FinalPage())

        self.assertTrue(result.pause)
        self.assertEqual(result.reason, "点击自动发动设置失败")

    def test_invalid_return_page_pauses(self) -> None:
        class WrongPage:
            page_kind = PageKind.TRAINING_MAIN

        class SettingsPage:
            page_kind = PageKind.TRAINER_ABILITY_SETTINGS

            def confirm_default(self):
                return WrongPage()

        class FinalPage:
            page_kind = PageKind.FINAL_CONFIRM
            auto_setting_on = False

            def open_trainer_ability_settings(self):
                return SettingsPage()

        result = TrainerAbilityPreparationHandler().run(FinalPage())

        self.assertTrue(result.pause)
        self.assertIn("未返回最终确认页", result.reason)


if __name__ == "__main__":
    unittest.main()
