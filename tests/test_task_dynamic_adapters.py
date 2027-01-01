from __future__ import annotations

import shutil
import unittest
import uuid
from pathlib import Path

import numpy as np

from uma_assistant.assets.ui_pack import UiPack
from uma_assistant.devices.base import CapturedViewport
from uma_assistant.recognition.windows_ocr import OcrLine, OcrResult, OcrWord
from uma_assistant.workflows.page_contracts import DescriptionOmissionState, PageActionError, PageKind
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


def _paint_green(image: np.ndarray, box: tuple[float, float, float, float]) -> None:
    height, width = image.shape[:2]
    x, y, box_width, box_height = box
    left = max(0, round(width * x))
    top = max(0, round(height * y))
    right = min(width, round(width * (x + box_width)))
    bottom = min(height, round(height * (y + box_height)))
    image[top:bottom, left:right] = (45, 200, 130)


def _skill_bgr(
    *,
    plus_name_y: float | None = None,
    decide: bool = False,
) -> np.ndarray:
    image = np.zeros((600, 1000, 3), dtype=np.uint8)
    if plus_name_y is not None:
        center_y = (plus_name_y + 6) / 600 + 0.0195
        _paint_green(image, (0.4155 - 0.009, center_y - 0.018, 0.018, 0.036))
    if decide:
        _paint_green(image, (0.24, 0.805, 0.105, 0.06))
    return image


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

    def test_skill_selection_refresh_merges_new_double_circle_and_button_state(self) -> None:
        actions: list[str] = []
        initial = _observation(
            [
                _line("説明省略ON", 155, 455, 90),
                _line("現在のスキルPt 250", 260, 190, 120),
                _line("冬ウマ娘○", 200, 260, 110),
                _line("ヒントLv5", 390, 258, 70, 10),
                _line("100", 390, 278, 30),
            ],
            bgr=_skill_bgr(plus_name_y=260),
        )
        refreshed = _observation(
            [
                _line("説明省略ON", 155, 455, 90),
                _line("現在のスキルPt 150", 260, 190, 120),
                _line("冬ウマ娘◎", 200, 260, 110),
                _line("ヒントLv5", 390, 258, 70, 10),
                _line("100", 390, 278, 30),
            ],
            bgr=_skill_bgr(plus_name_y=None),
        )
        observer = FakeObserver(actions, refreshed=[refreshed])
        adapter = SkillSelectionPageAdapter(
            initial,
            PageClassification(PageKind.SKILL_SELECTION, 0.9, "ocr"),
            FakeSource(actions, SimplePage(PageKind.ALARM_DIALOG)),
            observer,
            FakeClickExecutor(actions),
            _pack(),
            skill_ids_by_name={
                "冬ウマ娘○": "winter_single",
                "冬ウマ娘◎": "winter_double",
            },
        )
        previous = adapter.offers
        merged = adapter.refresh_offers(previous)
        by_id = {offer.skill_id: offer for offer in merged}

        self.assertEqual(set(by_id), {"winter_single", "winter_double"})
        self.assertTrue(by_id["winter_double"].available)
        self.assertFalse(by_id["winter_double"].select_enabled)
        self.assertEqual(adapter.skill_points, 150)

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

        lines = [
            _line("説明省略ON", 155, 455, 90),
            _line("現在のスキルPt 792", 260, 190, 120),
            _line("攻めの姿勢", 200, 260, 100),
            _line("ヒントLv5", 390, 258, 60, 10),
            _line("80", 390, 278, 30),
        ]
        observation = _observation(
            lines,
            bgr=_skill_bgr(plus_name_y=260),
        )
        selected = _observation(
            lines,
            bgr=_skill_bgr(plus_name_y=None, decide=True),
        )
        observer = FakeObserver(actions, refreshed=[selected])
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
        self.assertAlmostEqual(clicker.clicks[0][0], 0.4155)
        self.assertAlmostEqual(clicker.clicks[0][1], 266 / 600 + 0.0195)

    def test_skill_selection_adapter_reads_missing_points_with_observer_ocr_engine(self) -> None:
        actions: list[str] = []
        work_dir = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        work_dir.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, work_dir, ignore_errors=True)

        class FocusEngine:
            def __init__(self) -> None:
                self.calls: list[tuple[bool, object, float]] = []

            def recognize(self, image_path, *, language: str = "ja", crop=None, scale: float = 1.0):
                self.calls.append((Path(image_path).is_file(), crop, scale))
                return OcrResult(language, 100, 100, [_line("1557", 0, 0, 60, 14)])

        observation = _observation(
            [
                _line("説明省略ON", 155, 455, 90),
                _line("現在のスキルPt", 260, 190, 120),
                _line("攻めの姿勢", 200, 260, 100),
                _line("ヒントLv5", 390, 258, 60, 10),
                _line("80", 390, 278, 30),
            ],
            bgr=np.zeros((600, 1000, 3), dtype=np.uint8),
        )
        observer = FakeObserver(actions)
        engine = FocusEngine()
        observer.ocr_engine = engine
        observer.screenshots_dir = work_dir
        adapter = SkillSelectionPageAdapter(
            observation,
            PageClassification(PageKind.SKILL_SELECTION, 0.9, "ocr"),
            FakeSource(actions, SimplePage(PageKind.ALARM_DIALOG)),
            observer,
            FakeClickExecutor(actions),
            _pack(),
            skill_ids_by_name={"攻めの姿勢": "skill_attack"},
        )

        self.assertEqual(adapter.skill_points, 1557)
        self.assertEqual(len(engine.calls), 1)
        self.assertTrue(engine.calls[0][0])
        self.assertEqual(list(work_dir.iterdir()), [])

    def test_skill_selection_scans_lower_pages_and_batches_the_target(self) -> None:
        actions: list[str] = []

        def page(name: str, *, plus: bool = True, decide: bool = False):
            return _observation(
                [
                    _line("説明省略ON", 155, 455, 90, 12),
                    _line("現在のスキルPt 792", 260, 190, 120, 12),
                    _line(name, 200, 260, 100, 12),
                    _line("ヒントLv5", 390, 258, 60, 10),
                    _line("80", 390, 278, 30, 12),
                ],
                bgr=_skill_bgr(plus_name_y=260 if plus else None, decide=decide),
            )

        pages = [page("攻めの姿勢"), page("探求心")]
        selected_page = page("探求心", plus=False, decide=True)
        selection_state = {"selected": False}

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
                if selection_state["selected"] and backend.index == 1:
                    return selected_page
                return pages[backend.index]

        class ScrollClicker(FakeClickExecutor):
            def click(self, point, *, action_id, label, expected_page):
                super().click(
                    point,
                    action_id=action_id,
                    label=label,
                    expected_page=expected_page,
                )
                if action_id == "task.skill_selection.select":
                    selection_state["selected"] = True

        backend = ScrollBackend(actions)
        observer = ScrollObserver(actions)
        clicker = ScrollClicker(actions, backend=backend)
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

    def test_skill_selection_waits_for_moving_list_to_settle_before_clicking(self) -> None:
        actions: list[str] = []

        def observation(*, name: str | None = None, name_y: float = 260, plus: bool = True, decide: bool = False):
            lines = [
                _line("説明省略ON", 155, 455, 90),
                _line("現在のスキルPt 792", 260, 190, 120),
            ]
            if name is not None:
                lines.extend(
                    [
                        _line(name, 200, name_y, 100),
                        _line("ヒントLv4", 390, name_y - 2, 60, 10),
                        _line("80", 390, name_y + 18, 30),
                    ]
                )
            return _observation(
                lines,
                bgr=_skill_bgr(plus_name_y=name_y if plus else None, decide=decide),
            )

        top = observation(name="ウマ好み", name_y=260)
        moving = observation(name="探求心", name_y=300)
        settled = observation(name="探求心", name_y=240)
        selected = observation(name="探求心", name_y=240, plus=False, decide=True)
        observer = FakeObserver(actions, refreshed=[top, top, moving, settled, settled, selected])
        backend = FakeBackend(actions)
        clicker = FakeClickExecutor(actions, backend=backend)
        adapter = SkillSelectionPageAdapter(
            top,
            PageClassification(PageKind.SKILL_SELECTION, 0.9, "ocr"),
            FakeSource(actions, SimplePage(PageKind.ALARM_DIALOG)),
            observer,
            clicker,
            _pack(),
            skill_ids_by_name={"ウマ好み": "skill_love", "探求心": "skill_search"},
        )

        adapter.acquire(["skill_search"])

        select_clicks = [click for click in clicker.clicks if click[2] == "task.skill_selection.select"]
        self.assertEqual(len(select_clicks), 1)
        self.assertAlmostEqual(select_clicks[0][0], 0.4155)
        self.assertAlmostEqual(select_clicks[0][1], 246 / 600 + 0.0195)
        self.assertNotAlmostEqual(select_clicks[0][1], 306 / 600 + 0.0195)

    def test_skill_selection_stabilizes_when_list_image_stops_but_ocr_names_flicker(self) -> None:
        actions: list[str] = []

        def frame(name: str, bar_y: int) -> TaskScreenObservation:
            bgr = np.zeros((600, 1000, 3), dtype=np.uint8)
            bgr[bar_y : bar_y + 20, 200:420] = 255
            return _observation(
                [
                    _line("説明省略ON", 155, 455, 90),
                    _line("現在のスキルPt 792", 260, 190, 120),
                    _line(f"{name}甲", 200, 260, 100),
                    _line("ヒントLv4", 390, 258, 60, 10),
                    _line("80", 390, 278, 30),
                    _line(f"{name}乙", 200, 330, 100),
                    _line("ヒントLv4", 390, 328, 60, 10),
                    _line("80", 390, 348, 30),
                ],
                bgr=bgr,
            )

        observer = FakeObserver(
            actions,
            refreshed=[
                frame("技能移动中", 300),
                frame("技能已停止A", 240),
                frame("技能已停止B", 240),
            ],
        )
        adapter = SkillSelectionPageAdapter(
            frame("技能初始", 260),
            PageClassification(PageKind.SKILL_SELECTION, 0.9, "ocr"),
            FakeSource(actions, SimplePage(PageKind.ALARM_DIALOG)),
            observer,
            FakeClickExecutor(actions),
            _pack(),
        )

        snapshot = adapter._wait_for_stable_view()

        self.assertEqual(snapshot.offer_rows[0].offer.name, "技能已停止B甲")
        self.assertEqual(len(observer.refreshed), 0)

    def test_skill_selection_scan_detects_bottom_when_ocr_names_flicker_on_static_image(self) -> None:
        actions: list[str] = []

        def page(index: int, variant: int = 0) -> TaskScreenObservation:
            bgr = np.zeros((600, 1000, 3), dtype=np.uint8)
            bgr[230 + index * 20 : 250 + index * 20, 200:420] = 255
            suffix = "" if variant == 0 else "变体"
            return _observation(
                [
                    _line("説明省略ON", 155, 455, 90),
                    _line("現在のスキルPt 792", 260, 190, 120),
                    _line(f"技能{index}甲{suffix}", 200, 260, 100),
                    _line("ヒントLv4", 390, 258, 60, 10),
                    _line("80", 390, 278, 30),
                    _line(f"技能{index}乙{suffix}", 200, 330, 100),
                    _line("ヒントLv4", 390, 328, 60, 10),
                    _line("80", 390, 348, 30),
                ],
                bgr=bgr,
            )

        pages = [page(0), page(1), page(1, variant=1)]

        class TwoPageBackend(FakeBackend):
            index = 0
            observations = 0

            def drag(self, start, end, duration_ms: int = 300) -> None:
                super().drag(start, end, duration_ms)
                if start.y > end.y:
                    self.index = min(1, self.index + 1)
                elif self.index > 0:
                    self.index -= 1

        class FlickeringObserver(FakeObserver):
            def observe(self):
                self.actions.append("observe")
                backend.observations += 1
                if backend.index == 1 and backend.observations % 2 == 0:
                    return pages[2]
                return pages[backend.index]

        backend = TwoPageBackend(actions)
        adapter = SkillSelectionPageAdapter(
            pages[0],
            PageClassification(PageKind.SKILL_SELECTION, 0.9, "ocr"),
            FakeSource(actions, SimplePage(PageKind.ALARM_DIALOG)),
            FlickeringObserver(actions),
            FakeClickExecutor(actions, backend=backend),
            _pack(),
        )

        offers = adapter.offers

        self.assertTrue(any(name.startswith("技能0") for name in {offer.name for offer in offers}))
        self.assertTrue(any(name.startswith("技能1") for name in {offer.name for offer in offers}))

    def test_skill_selection_skips_disabled_plus_without_clicking_decide(self) -> None:
        actions: list[str] = []
        observation = _observation(
            [
                _line("説明省略ON", 155, 455, 90),
                _line("現在のスキルPt 126", 260, 190, 140),
                _line("Cascading Might", 200, 260, 140),
                _line("ヒントLv3", 390, 258, 60, 10),
                _line("140", 390, 278, 30),
            ],
            bgr=_skill_bgr(),
        )
        clicker = FakeClickExecutor(actions)
        adapter = SkillSelectionPageAdapter(
            observation,
            PageClassification(PageKind.SKILL_SELECTION, 0.9, "ocr"),
            FakeSource(actions, SimplePage(PageKind.ALARM_DIALOG)),
            FakeObserver(actions),
            clicker,
            _pack(),
            skill_ids_by_name={"Cascading Might": "skill_cascade"},
        )

        page, report = adapter.acquire_with_report(["skill_cascade"])

        self.assertIs(page, adapter)
        self.assertEqual(report.selected_ids, ())
        self.assertEqual(report.skipped, {"skill_cascade": "button_disabled"})
        self.assertEqual(clicker.clicks, [])

    def test_skill_selection_skips_disabled_target_but_still_learns_others(self) -> None:
        actions: list[str] = []
        lines = [
            _line("説明省略ON", 155, 455, 90),
            _line("現在のスキルPt 126", 260, 190, 140),
            _line("右回り○", 200, 260, 100),
            _line("ヒントLv最大", 390, 258, 70, 10),
            _line("54", 390, 278, 30),
            _line("Cascading Might", 200, 360, 140),
            _line("ヒントLv3", 390, 358, 60, 10),
            _line("140", 390, 378, 30),
        ]
        observation = _observation(lines, bgr=_skill_bgr(plus_name_y=260))
        selected = _observation(lines, bgr=_skill_bgr(plus_name_y=None, decide=True))
        observer = FakeObserver(actions, refreshed=[selected, selected])
        clicker = FakeClickExecutor(actions)
        adapter = SkillSelectionPageAdapter(
            observation,
            PageClassification(PageKind.SKILL_SELECTION, 0.9, "ocr"),
            FakeSource(actions, SimplePage(PageKind.ALARM_DIALOG)),
            observer,
            clicker,
            _pack(),
            skill_ids_by_name={"右回り○": "skill_right", "Cascading Might": "skill_cascade"},
        )

        page, report = adapter.acquire_with_report(["skill_right", "skill_cascade"])

        self.assertEqual(page.page_kind, PageKind.ALARM_DIALOG)
        self.assertEqual(report.selected_ids, ("skill_right",))
        self.assertEqual(report.skipped, {"skill_cascade": "button_disabled"})
        self.assertEqual(
            [item[2] for item in clicker.clicks],
            ["task.skill_selection.select", "task.skill_selection.decide"],
        )

    def test_skill_selection_stops_before_gray_decide_button(self) -> None:
        actions: list[str] = []
        lines = [
            _line("説明省略ON", 155, 455, 90),
            _line("現在のスキルPt 126", 260, 190, 140),
            _line("右回り○", 200, 260, 100),
            _line("ヒントLv最大", 390, 258, 70, 10),
            _line("54", 390, 278, 30),
        ]
        observation = _observation(lines, bgr=_skill_bgr(plus_name_y=260))
        but_decide_still_gray = _observation(
            lines,
            bgr=_skill_bgr(plus_name_y=None, decide=False),
        )
        observer = FakeObserver(actions, refreshed=[but_decide_still_gray])
        clicker = FakeClickExecutor(actions)
        adapter = SkillSelectionPageAdapter(
            observation,
            PageClassification(PageKind.SKILL_SELECTION, 0.9, "ocr"),
            FakeSource(actions, SimplePage(PageKind.ALARM_DIALOG)),
            observer,
            clicker,
            _pack(),
            skill_ids_by_name={"右回り○": "skill_right_turn"},
        )

        with self.assertRaisesRegex(PageActionError, "决定按钮仍为灰色"):
            adapter.acquire(["skill_right_turn"])

        self.assertEqual(
            [item[2] for item in clicker.clicks],
            ["task.skill_selection.select"],
        )

    def test_skill_selection_skips_row_overlapped_by_sort_toolbar(self) -> None:
        actions: list[str] = []
        observation = _observation(
            [
                _line("説明省略ON", 155, 455, 90),
                _line("現在のスキルPt 126", 260, 190, 140),
                _line("真っ向勝員", 200, 430, 110),
                _line("ヒントLv最大", 390, 428, 70, 10),
                _line("108", 390, 448, 30),
            ],
            bgr=_skill_bgr(plus_name_y=430, decide=False),
        )
        clicker = FakeClickExecutor(actions)
        adapter = SkillSelectionPageAdapter(
            observation,
            PageClassification(PageKind.SKILL_SELECTION, 0.9, "ocr"),
            FakeSource(actions, SimplePage(PageKind.ALARM_DIALOG)),
            FakeObserver(actions),
            clicker,
            _pack(),
            skill_ids_by_name={"真っ向勝員": "skill_head_on"},
        )

        page, report = adapter.acquire_with_report(["skill_head_on"])

        self.assertIs(page, adapter)
        self.assertEqual(report.skipped, {"skill_head_on": "not_found"})
        self.assertEqual(clicker.clicks, [])

    def test_skill_selection_does_not_treat_disappeared_row_as_selected(self) -> None:
        actions: list[str] = []
        lines = [
            _line("説明省略ON", 155, 455, 90),
            _line("現在のスキルPt 126", 260, 190, 140),
            _line("技能B", 200, 260, 100),
            _line("ヒントLv4", 390, 258, 60, 10),
            _line("80", 390, 278, 30),
        ]
        observation = _observation(
            lines,
            bgr=_skill_bgr(plus_name_y=260, decide=True),
        )
        reordered = _observation(
            [
                _line("説明省略ON", 155, 455, 90),
                _line("現在のスキルPt 126", 260, 190, 140),
                _line("技能A", 200, 260, 100),
                _line("ヒントLv4", 390, 258, 60, 10),
                _line("80", 390, 278, 30),
            ],
            bgr=_skill_bgr(plus_name_y=None, decide=True),
        )
        observer = FakeObserver(actions, refreshed=[reordered, reordered])
        clicker = FakeClickExecutor(actions)
        adapter = SkillSelectionPageAdapter(
            observation,
            PageClassification(PageKind.SKILL_SELECTION, 0.9, "ocr"),
            FakeSource(actions, SimplePage(PageKind.ALARM_DIALOG)),
            observer,
            clicker,
            _pack(),
        )
        row = adapter.reader.read(observation).offer_rows[0]

        verified = adapter._click_and_verify_select(
            "技能b",
            row,
            action_id="task.skill_selection.select",
        )

        self.assertFalse(verified)
        self.assertEqual(len(clicker.clicks), 1)

    def test_skill_selection_acquire_with_report_skips_missing_targets(self) -> None:
        actions: list[str] = []
        pages = [
            _observation(
                [
                    _line("説明省略ON", 155, 455, 90),
                    _line("現在のスキルPt 126", 260, 190, 140),
                    _line("技能A", 200, 260, 100),
                    _line("ヒントLv4", 390, 258, 60, 10),
                    _line("80", 390, 278, 30),
                ],
                bgr=_skill_bgr(),
            )
        ]

        class SinglePageBackend(FakeBackend):
            def drag(self, start, end, duration_ms: int = 300) -> None:
                super().drag(start, end, duration_ms)

        class StaticObserver(FakeObserver):
            def observe(self):
                self.actions.append("observe")
                return pages[0]

        backend = SinglePageBackend(actions)
        clicker = FakeClickExecutor(actions, backend=backend)
        adapter = SkillSelectionPageAdapter(
            pages[0],
            PageClassification(PageKind.SKILL_SELECTION, 0.9, "ocr"),
            FakeSource(actions, SimplePage(PageKind.ALARM_DIALOG)),
            StaticObserver(actions),
            clicker,
            _pack(),
        )

        page, report = adapter.acquire_with_report(["skill_missing"])

        self.assertIs(page, adapter)
        self.assertEqual(report.selected_ids, ())
        self.assertEqual(report.skipped, {"skill_missing": "not_found"})
        self.assertEqual(clicker.clicks, [])

    def test_skill_selection_acquire_batch_starts_from_scanned_bottom(self) -> None:
        actions: list[str] = []

        def make_page(index: int, *, selected: bool = False):
            return _observation(
                [
                    _line("説明省略ON", 155, 455, 90),
                    _line("現在のスキルPt 792", 260, 190, 120),
                    _line(f"技能{index}", 200, 260, 100),
                    _line("ヒントLv4", 390, 258, 60, 10),
                    _line("80", 390, 278, 30),
                ],
                bgr=_skill_bgr(
                    plus_name_y=None if selected else 260,
                    decide=selected,
                ),
            )

        pages = [make_page(index) for index in range(3)]
        selected_pages = [make_page(index, selected=True) for index in range(3)]
        state = {"selected": False}

        class BottomScanBackend(FakeBackend):
            index = 0

            def drag(self, start, end, duration_ms: int = 300) -> None:
                super().drag(start, end, duration_ms)
                if start.y > end.y:
                    self.index = min(len(pages) - 1, self.index + 1)
                else:
                    self.index = max(0, self.index - 1)

        class StatefulObserver(FakeObserver):
            def observe(self):
                self.actions.append("observe")
                if state["selected"]:
                    return selected_pages[backend.index]
                return pages[backend.index]

        class StatefulClicker(FakeClickExecutor):
            def click(self, point, *, action_id, label, expected_page):
                super().click(
                    point,
                    action_id=action_id,
                    label=label,
                    expected_page=expected_page,
                )
                if action_id == "task.skill_selection.select":
                    state["selected"] = True

        backend = BottomScanBackend(actions)
        clicker = StatefulClicker(actions, backend=backend)
        adapter = SkillSelectionPageAdapter(
            pages[0],
            PageClassification(PageKind.SKILL_SELECTION, 0.9, "ocr"),
            FakeSource(actions, SimplePage(PageKind.ALARM_DIALOG)),
            StatefulObserver(actions),
            clicker,
            _pack(),
            skill_ids_by_name={"技能0": "skill_0", "技能1": "skill_1", "技能2": "skill_2"},
        )

        offers = adapter.offers
        self.assertEqual(len(offers), 3)
        self.assertEqual(backend.index, 2)
        drags_before_batch = len(backend.drags)

        page, report = adapter.acquire_with_report(["skill_2"], start_from_current=True)

        self.assertEqual(page.page_kind, PageKind.ALARM_DIALOG)
        self.assertEqual(report.selected_ids, ("skill_2",))
        self.assertEqual(report.search_direction, "up")
        self.assertEqual(len(backend.drags), drags_before_batch)
        self.assertEqual(
            [item[2] for item in clicker.clicks],
            ["task.skill_selection.select", "task.skill_selection.decide"],
        )

    def test_skill_selection_scan_reaches_bottom_beyond_ten_pages(self) -> None:
        actions: list[str] = []
        pages = [
            _observation(
                [
                    _line("説明省略ON", 155, 455, 90),
                    _line("現在のスキルPt 792", 260, 190, 120),
                    _line(f"技能{index:02d}", 200, 260, 100),
                    _line("ヒントLv4", 390, 258, 60, 10),
                    _line("80", 390, 278, 30),
                ]
            )
            for index in range(14)
        ]

        class LongListBackend(FakeBackend):
            index = 0

            def drag(self, start, end, duration_ms: int = 300) -> None:
                super().drag(start, end, duration_ms)
                if start.y > end.y:
                    self.index = min(len(pages) - 1, self.index + 1)
                else:
                    self.index = max(0, self.index - 1)

        class LongListObserver(FakeObserver):
            def observe(self):
                self.actions.append("observe")
                return pages[backend.index]

        backend = LongListBackend(actions)
        observer = LongListObserver(actions)
        adapter = SkillSelectionPageAdapter(
            pages[0],
            PageClassification(PageKind.SKILL_SELECTION, 0.9, "ocr"),
            FakeSource(actions, SimplePage(PageKind.ALARM_DIALOG)),
            observer,
            FakeClickExecutor(actions, backend=backend),
            _pack(),
        )

        offers = adapter.offers

        self.assertEqual(len(offers), 14)
        self.assertEqual({offer.name for offer in offers}, {f"技能{index:02d}" for index in range(14)})
        self.assertGreaterEqual(len(backend.drags), 14)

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

    def test_regained_factor_adapter_scans_original_group_before_wrapping(self) -> None:
        actions: list[str] = []
        regained_one = _observation(
            [
                _line("再獲得因子1", 240, 70, 150, 16),
                _line("0 スピード", 150, 110, 120, 14),
            ],
            text="再獲得因子1",
        )
        original = _observation(
            [
                _line("元因子", 240, 70, 100, 16),
                _line("Joy to the World", 150, 110, 170, 14),
            ],
            text="元因子 獲得する因子を選択してください",
        )
        backend = FakeBackend(actions)
        clicker = FakeClickExecutor(actions, backend=backend)
        observer = FakeObserver(
            actions,
            [regained_one, original, original, regained_one],
        )
        adapter = RegainedFactorPageAdapter(
            regained_one,
            PageClassification(PageKind.REGAINED_FACTOR_SELECTION, 0.9, "ocr", substate="selection"),
            FakeSource(actions, SimplePage(PageKind.UMA_DETAIL)),
            observer,
            clicker,
            _pack(),
            factor_ids_by_name={
                "スピード": "blue_speed",
                "Joy to the World": "skill_joy",
            },
        )

        candidates = adapter.scan_candidates()

        self.assertEqual([item.candidate_id for item in candidates], ["regained_1", "original"])
        original_candidates = [item for item in candidates if item.candidate_id == "original"]
        self.assertEqual(len(original_candidates), 1)
        self.assertEqual(
            [item.factor_id for item in original_candidates[0].factors],
            ["skill_joy"],
        )

    def test_regained_factor_adapter_waits_for_loading_after_entry_click(self) -> None:
        actions: list[str] = []
        entry = _observation(
            [_line("獲得する因子を選択してください", 220, 260, 360, 18)],
            text="獲得する因子を選択してください",
        )
        loading = _observation(
            [_line("Now Loading", 380, 500, 180, 20)],
            text="Now Loading",
        )
        selection = _observation(
            [
                _line("再獲得因子1", 240, 70, 150, 16),
                _line("0 スピード", 150, 110, 120, 14),
            ],
            text="再獲得因子1",
        )
        backend = FakeBackend(actions)
        clicker = FakeClickExecutor(actions, backend=backend)
        observer = FakeObserver(
            actions,
            [loading, selection, selection, selection],
        )
        adapter = RegainedFactorPageAdapter(
            entry,
            PageClassification(PageKind.REGAINED_FACTOR_SELECTION, 0.9, "ocr", substate="entry"),
            FakeSource(actions, SimplePage(PageKind.UMA_DETAIL)),
            observer,
            clicker,
            _pack(),
            factor_ids_by_name={"スピード": "blue_speed"},
        )

        candidates = adapter.scan_candidates()

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].candidate_id, "regained_1")
        self.assertEqual(candidates[0].factors[0].factor_id, "blue_speed")
        self.assertEqual(
            [item[2] for item in clicker.clicks],
            [
                "task.regained_factor.entry_next",
                "task.regained_factor.next_candidate",
            ],
        )


if __name__ == "__main__":
    unittest.main()
