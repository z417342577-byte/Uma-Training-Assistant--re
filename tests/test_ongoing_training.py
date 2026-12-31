from __future__ import annotations

import unittest

from uma_assistant.workflows.ongoing_training import OngoingTrainingAttachHandler
from uma_assistant.workflows.page_contracts import PageKind


class SimplePage:
    def __init__(self, page_kind: str) -> None:
        self.page_kind = page_kind


class RunningMainPage:
    page_kind = PageKind.TRAINING_MAIN
    auto_entry_visible = True
    auto_running = True


class BeforeAutoMainPage:
    page_kind = PageKind.TRAINING_MAIN
    auto_entry_visible = True
    auto_running = False

    def __init__(self, dialog) -> None:
        self.dialog = dialog
        self.opened = 0

    def open_auto_plan(self):
        self.opened += 1
        return self.dialog


class AutoDialog:
    page_kind = PageKind.AUTO_PLAN_DIALOG

    def __init__(self, next_page) -> None:
        self.next_page = next_page
        self.started = 0

    def start_default_auto_plan(self):
        self.started += 1
        return self.next_page


class AdvancingPage:
    page_kind = PageKind.TRAINING_OPENING_SKIP

    def __init__(self, next_page) -> None:
        self.next_page = next_page
        self.calls = 0

    def advance_toward_auto_entry(self):
        self.calls += 1
        return self.next_page


class OngoingTrainingAttachHandlerTests(unittest.TestCase):
    def test_visible_auto_entry_opens_default_plan_and_verifies_running(self) -> None:
        running = RunningMainPage()
        dialog = AutoDialog(running)
        main = BeforeAutoMainPage(dialog)

        result = OngoingTrainingAttachHandler().run(main)

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "ongoing_training_auto_started")
        self.assertEqual(result.steps, ["open_auto_plan", "start_default_auto_plan"])
        self.assertEqual(main.opened, 1)
        self.assertEqual(dialog.started, 1)
        self.assertTrue(result.details["auto_plan_started"])
        self.assertFalse(result.details["auto_already_running"])
        self.assertTrue(result.details["auto_running"])

    def test_already_running_auto_needs_no_click(self) -> None:
        result = OngoingTrainingAttachHandler().run(RunningMainPage())

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.reason, "ongoing_training_auto_already_running")
        self.assertEqual(result.steps, [])
        self.assertTrue(result.details["auto_already_running"])

    def test_safe_advance_page_is_followed_until_auto_entry(self) -> None:
        advancing = AdvancingPage(RunningMainPage())

        result = OngoingTrainingAttachHandler().run(advancing)

        self.assertEqual(result.status, "completed")
        self.assertEqual(advancing.calls, 1)
        self.assertEqual(result.steps, ["advance_from_training_opening_skip"])

    def test_unknown_no_auto_page_pauses_without_click(self) -> None:
        result = OngoingTrainingAttachHandler().run(SimplePage(PageKind.UMA_DETAIL))

        self.assertEqual(result.status, "paused")
        self.assertIn("未实现安全推进", result.reason)
        self.assertEqual(result.steps, [])

    def test_training_main_without_detected_auto_button_pauses(self) -> None:
        class MissingAutoButton:
            page_kind = PageKind.TRAINING_MAIN
            auto_entry_visible = False
            auto_running = False

            def open_auto_plan(self):
                raise AssertionError("未检测到 Auto 按钮时不能点击")

        result = OngoingTrainingAttachHandler().run(MissingAutoButton())

        self.assertEqual(result.status, "paused")
        self.assertIn("未检测到 Auto", result.reason)


if __name__ == "__main__":
    unittest.main()
