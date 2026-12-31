from __future__ import annotations

import unittest
from pathlib import Path

import numpy as np

from uma_assistant.assets.ui_pack import UiPack
from uma_assistant.devices.base import CapturedViewport
from uma_assistant.recognition.windows_ocr import OcrLine, OcrResult, OcrWord
from uma_assistant.workflows.page_contracts import PageKind
from uma_assistant.workflows.page_contracts import DescriptionOmissionState
from uma_assistant.workflows.task_page_adapters import (
    AwakeningSelectionPageAdapter,
    FactorSelectionPageAdapter,
    RegainedFactorPageAdapter,
    SkillSelectionPageAdapter,
)
from uma_assistant.workflows.task_page_classifier import PageClassification
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


class SimplePage:
    def __init__(self, page_kind: str) -> None:
        self.page_kind = page_kind


class FakeBackend:
    def __init__(self, actions: list[str]) -> None:
        self.actions = actions
        self.drags: list[tuple[tuple[float, float], tuple[float, float]]] = []

    def drag(self, start, end, duration_ms: int = 300) -> None:
        self.actions.append("drag")
        self.drags.append(((start.x, start.y), (end.x, end.y)))


class FakeObserver:
    def __init__(self, actions: list[str], refreshed: list[TaskScreenObservation] | None = None) -> None:
        self.actions = actions
        self.refreshed = list(refreshed or [])

    def before_action(self, *, observed_layout_key=None):
        self.actions.append("before_action")

    def observe(self):
        self.actions.append("observe")
        if self.refreshed:
            return self.refreshed.pop(0)
        return None


class FakeClickExecutor:
    def __init__(self, actions: list[str], *, backend=None) -> None:
        self.actions = actions
        self.backend = backend
        self.settle_seconds = 0
        self.clicks: list[tuple[float, float, str]] = []

    def click(self, point, *, action_id, label, expected_page):
        self.actions.append("click")
        self.clicks.append((point.x, point.y, action_id))


class FakeSource:
    def __init__(self, actions: list[str], next_page) -> None:
        self.actions = actions
        self.next_page = next_page
        self.sleep = lambda _seconds: None

    def current_page(self):
        self.actions.append("current_page")
        return self.next_page


def _pack() -> UiPack:
    return UiPack(
        root=Path("."),
        manifest={"display_mode": "landscape"},
        points={
            "task.skill_selection.decide": (0.545, 0.86),
            "task.skill_selection.description_toggle": (0.174, 0.796),
            "task.awakening.selection.decide": (0.358, 0.945),
            "task.factor.selection.decide": (0.358, 0.940),
            "task.regained_factor.next_candidate": (0.419, 0.120),
            "task.regained_factor.confirm": (0.289, 0.945),
            "task.regained_factor.confirmation_confirm": (0.358, 0.945),
        },
        boxes={
            "task.alarm_skill.list": (0.18, 0.36, 0.28, 0.39),
            "task.regained_factor.list": (0.135, 0.14, 0.31, 0.64),
        },
    )


def _line(text: str, x: float, y: float, width: float, height: float = 12) -> OcrLine:
    return OcrLine(text, [OcrWord(text, x, y, width, height)])


def _observation(
    lines: list[OcrLine],
    *,
    text: str = "",
    bgr: np.ndarray | None = None,
) -> TaskScreenObservation:
    height, width = (bgr.shape[0], bgr.shape[1]) if bgr is not None else (600, 1000)
    return TaskScreenObservation(
        captured=CapturedViewport(width, height, width * 4, "BGRA", bytes(width * height * 4)),
        bgr=bgr,
        image_path="",
        ocr=OcrResult("ja", width, height, lines),
        ocr_text=text,
        ocr_page_hint="",
        ocr_error="",
        visual=None,
        anchor_hit=None,
        retained_image=False,
        duration_ms=0,
    )


class DynamicAdapterTests(unittest.TestCase):
    @staticmethod
    def _awakening_image(*, selected_groups: set[int]) -> np.ndarray:
        image = np.full((600, 1000, 3), (242, 242, 242), dtype=np.uint8)
        yy, xx = np.indices((600, 1000))
        for group, radio_y in ((1, 0.299), (2, 0.711)):
            mask = (((xx / 1000 - 0.157) / 0.012) ** 2 + ((yy / 600 - radio_y) / 0.012) ** 2) <= 1
            color = (35, 190, 75) if group in selected_groups else (190, 190, 195)
            image[mask] = color
        return image

    def test_awakening_adapter_selects_every_group_no_evolution_while_scrolling(self) -> None:
        actions: list[str] = []
        lines = [
            _line("進化しない", 180, 173, 90, 14),
            _line("進化しない", 180, 420, 90, 14),
        ]
        initial = _observation(lines, bgr=self._awakening_image(selected_groups=set()))
        first_selected = _observation(lines, bgr=self._awakening_image(selected_groups={1}))
        both_selected = _observation(lines, bgr=self._awakening_image(selected_groups={1, 2}))
        observer = FakeObserver(
            actions,
            refreshed=[initial, first_selected, both_selected, both_selected],
        )
        backend = FakeBackend(actions)
        clicker = FakeClickExecutor(actions, backend=backend)
        adapter = AwakeningSelectionPageAdapter(
            initial,
            PageClassification(PageKind.AWAKENING_SELECTION, 0.9, "ocr"),
            FakeSource(actions, SimplePage(PageKind.AWAKENING_CONFIRM)),
            observer,
            clicker,
            _pack(),
        )

        found = adapter.select_no_evolution()

        self.assertTrue(found)
        self.assertEqual(
            [click[2] for click in clicker.clicks],
            [
                "task.awakening.select_no_evolution",
                "task.awakening.select_no_evolution",
            ],
        )
        self.assertEqual(len(backend.drags), 2)

    def test_skill_selection_toggle_refreshes_in_place_without_waiting_for_page_change(self) -> None:
        actions: list[str] = []
        off = _observation([_line("説明省略OFF", 155, 468, 90)])
        on = _observation(
            [
                _line("説明省略ON", 155, 468, 90),
                _line("現在のスキルPt 792", 260, 190, 120),
                _line("攻めの姿勢", 200, 260, 100),
                _line("ヒントLv5", 390, 258, 60, 10),
                _line("80", 390, 278, 30),
            ]
        )
        observer = FakeObserver(actions, refreshed=[on])
        clicker = FakeClickExecutor(actions)
        source = FakeSource(actions, SimplePage(PageKind.HOME))
        adapter = SkillSelectionPageAdapter(
            off,
            PageClassification(PageKind.SKILL_SELECTION, 0.9, "ocr"),
            source,
            observer,
            clicker,
            _pack(),
            skill_ids_by_name={"攻めの姿勢": "skill_attack"},
        )

        result = adapter.enable_description_omission()

        self.assertIs(result, adapter)
        self.assertEqual(result.page_kind, PageKind.SKILL_SELECTION)
        self.assertEqual(result.description_omission, DescriptionOmissionState.ON)
        self.assertEqual([offer.skill_id for offer in result.offers], ["skill_attack"])
        self.assertEqual(actions, ["before_action", "click", "observe"])
        self.assertEqual(clicker.clicks[0][2], "task.skill_selection.enable_description_omission")

    def test_skill_selection_batch_acquire_selects_row_and_dismisses_popups(self) -> None:
        actions: list[str] = []
        calls: list[str] = []

        class CompletePage:
            page_kind = PageKind.SKILL_ACQUIRE_COMPLETE

            def close(self):
                calls.append("complete.close")
                return SimplePage(PageKind.ALARM_DIALOG)

        class ConfirmPage:
            page_kind = PageKind.SKILL_ACQUIRE_CONFIRM

            def confirm_acquire(self):
                calls.append("confirm")
                return CompletePage()

        observation = _observation(
            [
                _line("説明省略ON", 155, 455, 90),
                _line("現在のスキルPt 792", 260, 190, 120),
                _line("攻めの姿勢", 200, 260, 100),
                _line("ヒントLv5", 390, 258, 60, 10),
                _line("80", 390, 278, 30),
            ]
        )
        observer = FakeObserver(actions)
        clicker = FakeClickExecutor(actions)
        source = FakeSource(actions, ConfirmPage())
        adapter = SkillSelectionPageAdapter(
            observation,
            PageClassification(PageKind.SKILL_SELECTION, 0.9, "ocr"),
            source,
            observer,
            clicker,
            _pack(),
            skill_ids_by_name={"攻めの姿勢": "skill_attack"},
        )

        result = adapter.acquire(["skill_attack"])

        self.assertEqual(result.page_kind, PageKind.ALARM_DIALOG)
        self.assertEqual(calls, ["confirm", "complete.close"])
        self.assertEqual(
            [item[2] for item in clicker.clicks],
            [
                "task.skill_selection.select",
                "task.skill_selection.decide",
            ],
        )
        self.assertAlmostEqual(clicker.clicks[0][0], 0.25)
        self.assertAlmostEqual(clicker.clicks[0][1], 266 / 600)

    def test_skill_selection_scans_lower_pages_and_batches_the_target(self) -> None:
        actions: list[str] = []

        def page(name: str):
            return _observation(
                [
                    _line("説明省略ON", 155, 455, 90, 12),
                    _line("現在のスキルPt 792", 260, 190, 120, 12),
                    _line(name, 200, 260, 100, 12),
                    _line("ヒントLv5", 390, 258, 60, 10),
                    _line("80", 390, 278, 30, 12),
                ]
            )

        pages = [page("攻めの姿勢"), page("探求心")]

        class ScrollBackend(FakeBackend):
            index = 0

            def drag(self, start, end, duration_ms: int = 300) -> None:
                super().drag(start, end, duration_ms)
                if start.y > end.y:
                    self.index = min(len(pages) - 1, self.index + 1)
                else:
                    self.index = max(0, self.index - 1)

        class ScrollObserver(FakeObserver):
            def observe(self):
                self.actions.append("observe")
                return pages[backend.index]

        backend = ScrollBackend(actions)
        observer = ScrollObserver(actions)
        clicker = FakeClickExecutor(actions, backend=backend)
        source = FakeSource(actions, SimplePage(PageKind.ALARM_DIALOG))
        adapter = SkillSelectionPageAdapter(
            pages[0],
            PageClassification(PageKind.SKILL_SELECTION, 0.9, "ocr"),
            source,
            observer,
            clicker,
            _pack(),
            skill_ids_by_name={"攻めの姿勢": "skill_attack", "探求心": "skill_search"},
        )

        offers = adapter.offers
        result = adapter.acquire(["skill_search"])

        self.assertEqual({item.skill_id for item in offers}, {"skill_attack", "skill_search"})
        self.assertEqual(result.page_kind, PageKind.ALARM_DIALOG)
        self.assertEqual(
            [item[2] for item in clicker.clicks],
            ["task.skill_selection.select", "task.skill_selection.decide"],
        )

    def test_awakening_selection_chooses_option_and_submits(self) -> None:
        actions: list[str] = []
        next_page = SimplePage(PageKind.AWAKENING_CONFIRM)
        observation = _observation([_line("暗い夜道もお任せを！", 230, 190, 190)])
        adapter = AwakeningSelectionPageAdapter(
            observation,
            PageClassification(PageKind.AWAKENING_SELECTION, 0.9, "ocr"),
            FakeSource(actions, next_page),
            FakeObserver(actions),
            clicker := FakeClickExecutor(actions),
            _pack(),
        )

        option = adapter.evolution_options[0]
        adapter.select_evolution_option(option.key)
        result = adapter.submit()

        self.assertIs(result, next_page)
        self.assertEqual(
            [item[2] for item in clicker.clicks],
            ["task.awakening.select_evolution", "task.awakening.submit"],
        )

    def test_factor_selection_reports_availability_and_confirms_choice(self) -> None:
        actions: list[str] = []
        next_page = SimplePage(PageKind.FACTOR_CONFIRM)
        observation = _observation([_line("〇 スピード", 179, 110, 80, 14)])
        adapter = FactorSelectionPageAdapter(
            observation,
            PageClassification(PageKind.FACTOR_SELECTION, 0.9, "ocr"),
            FakeSource(actions, next_page),
            FakeObserver(actions),
            clicker := FakeClickExecutor(actions),
            _pack(),
        )

        self.assertTrue(adapter.is_factor_selectable("blue_speed"))
        self.assertFalse(adapter.is_factor_selectable("pink_senko"))
        result = adapter.select_factor("blue_speed")

        self.assertIs(result, next_page)
        self.assertEqual(
            [item[2] for item in clicker.clicks],
            ["task.factor_selection.select", "task.factor_selection.decide"],
        )

    def test_regained_factor_adapter_scans_group_and_confirms_selection(self) -> None:
        actions: list[str] = []
        selection = _observation(
            [
                _line("再獲得因子6", 240, 70, 150, 16),
                _line("0 スピード", 150, 110, 120, 14),
                _line("因子確定", 260, 540, 80, 16),
            ],
            text="再獲得因子6",
        )
        confirm = _observation(
            [
                _line("因子選択確認", 240, 40, 150, 16),
                _line("再獲得因子6", 240, 70, 150, 16),
            ],
            text="因子選択確認 この因子で確定してよろしいですか",
        )
        backend = FakeBackend(actions)
        clicker = FakeClickExecutor(actions, backend=backend)
        observer = FakeObserver(actions, [selection, selection, confirm])
        next_page = SimplePage(PageKind.UMA_DETAIL)
        adapter = RegainedFactorPageAdapter(
            selection,
            PageClassification(PageKind.REGAINED_FACTOR_SELECTION, 0.9, "ocr", substate="selection"),
            FakeSource(actions, next_page),
            observer,
            clicker,
            _pack(),
            factor_ids_by_name={"スピード": "blue_speed"},
        )

        candidates = adapter.scan_candidates()
        result = adapter.select_candidate(candidates[0].candidate_id)

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].factors[0].factor_id, "blue_speed")
        self.assertIs(result, next_page)
        self.assertTrue(any(action == "drag" for action in actions))
        self.assertEqual(
            [item[2] for item in clicker.clicks],
            [
                "task.regained_factor.next_candidate",
                "task.regained_factor.confirm",
                "task.regained_factor.confirmation_confirm",
            ],
        )


if __name__ == "__main__":
    unittest.main()
