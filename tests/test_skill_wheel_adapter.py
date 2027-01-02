from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from uma_assistant.assets.ui_pack import UiPack, UiTemplate
from uma_assistant.devices.base import CapturedViewport
from uma_assistant.domain.models import EndingSkillPreset, SkillPresetRule
from uma_assistant.engines.skills import SkillOffer
from uma_assistant.recognition.windows_ocr import OcrLine, OcrResult, OcrWord
from uma_assistant.workflows.alarm_skill_reader import SkillAcquireReport
from uma_assistant.workflows.ending_skill import EndingSkillHandler
from uma_assistant.workflows.page_contracts import PageKind
from uma_assistant.workflows.skill_list_scan import PageAnchorVerifier, SkillListIntegrityError
from uma_assistant.workflows.task_page_adapters import SkillSelectionPageAdapter
from uma_assistant.workflows.task_page_classifier import PageClassification
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


PAGES = [
    ["技能A", "技能B", "技能C", "技能D"],
    ["技能B", "技能C", "技能D", "技能E"],
    ["技能C", "技能D", "技能E", "技能F"],
]
NAME_TO_ID = {name: f"skill_{chr(ord('a') + index)}" for index, name in enumerate(
    ["技能A", "技能B", "技能C", "技能D", "技能E", "技能F"]
)}
PRICE = 80


def _line(text: str, x: float, y: float, width: float, height: float = 14) -> OcrLine:
    return OcrLine(text, [OcrWord(text, x, y, width, height)])


def _observation(
    lines: list[OcrLine] | None,
    *,
    bgr: np.ndarray,
) -> TaskScreenObservation:
    width, height = 1000, 562
    return TaskScreenObservation(
        captured=CapturedViewport(
            width=width,
            height=height,
            stride=width * 4,
            pixel_format="BGRA",
            data=bytes(width * height * 4),
        ),
        bgr=bgr,
        image_path="",
        ocr=(OcrResult("ja", width, height, list(lines or [])) if lines is not None else None),
        ocr_text="",
        ocr_page_hint="",
        ocr_error="",
        visual=None,
        anchor_hit=None,
        retained_image=False,
        duration_ms=0,
    )


def _pack() -> UiPack:
    return UiPack(
        root=Path("."),
        manifest={"display_mode": "landscape"},
        templates={
            "Task.SkillSelection.SortDefault": UiTemplate(
                "Task.SkillSelection.SortDefault",
                "sort-default.png",
                "skill_sort_control",
                threshold=0.88,
            ),
            "Task.SkillSelection.SortAscending": UiTemplate(
                "Task.SkillSelection.SortAscending",
                "sort-asc.png",
                "skill_sort_control",
                threshold=0.88,
            ),
            "Task.SkillSelection.SortDescending": UiTemplate(
                "Task.SkillSelection.SortDescending",
                "sort-desc.png",
                "skill_sort_control",
                threshold=0.88,
            ),
        },
        points={
            "task.skill_selection.decide": (0.358, 0.945),
            "task.skill_selection.back": (0.1, 0.9),
            "task.skill_selection.sort_order": (0.412236, 0.776365),
        },
        boxes={"task.alarm_skill.list": (0.18, 0.36, 0.28, 0.39)},
    )


class _World:
    def __init__(
        self,
        *,
        locked: set[str] | None = None,
        upgrade_prereqs: dict[str, str] | None = None,
    ) -> None:
        self.index = 0
        self.pending_scrolls = 0
        self.selected: set[str] = set()
        self.owned: set[str] = set()
        self.points = 500
        self.scroll_calls: list[tuple[str, int]] = []
        self.drag_calls = 0
        self.before_actions = 0
        self.ocr_calls = 0
        self.clicks: list[tuple[float, float, str]] = []
        self.back_requested = False
        self.locked = set(locked or ())
        self.upgrade_prereqs = dict(upgrade_prereqs or {})
        self.sort_state = "descending"

    def image(self) -> np.ndarray:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        for row_index in range(4):
            y = 225 + row_index * 45
            image[y : y + 12, 200:300] = 255
        # Keep page identity outside the name strip so dynamic owned/selected
        # markers can change without invalidating visual page anchors.
        image[210:415, 340:455] = (
            40 + self.index * 50,
            30 + self.index * 40,
            20 + self.index * 30,
        )
        for row_index, name in enumerate(PAGES[self.index]):
            skill_id = NAME_TO_ID[name]
            if skill_id in self.owned or skill_id in self.selected:
                continue
            prerequisite = self.upgrade_prereqs.get(skill_id)
            if prerequisite is not None and prerequisite not in self.owned:
                continue
            if skill_id in self.locked:
                continue
            center_y = round((232 + row_index * 45) / 562 * 562 + 0.0195 * 562)
            image[center_y - 10 : center_y + 10, 407:425] = (45, 200, 130)
        if self.selected:
            image[452:486, 240:345] = (45, 200, 130)
        return image

    def lines(self) -> list[OcrLine]:
        lines = [
            _line("説明省略ON", 155, 430, 90),
            _line(f"現在のスキルPt {self.points}", 260, 175, 120),
        ]
        for row_index, name in enumerate(PAGES[self.index]):
            skill_id = NAME_TO_ID[name]
            y = 225 + row_index * 45
            lines.append(_line(name, 200, y, 100))
            if skill_id in self.owned:
                lines.append(_line("ヒントLv最大", 380, y - 5, 80))
                lines.append(_line("獲得済", 380, y + 14, 55))
            else:
                lines.append(_line("ヒントLv4", 380, y - 5, 75))
                if skill_id in self.selected:
                    lines.append(_line("選択中", 370, y + 13, 55))
                lines.append(_line(str(PRICE), 390, y + 22, 25))
        return lines


class _Backend:
    def __init__(self, world: _World) -> None:
        self.world = world

    def drag(self, start, end, duration_ms=300):
        self.world.drag_calls += 1

    def scroll(self, point, direction, amount=1):
        world = self.world
        world.scroll_calls.append((direction, amount))
        world.pending_scrolls += 1
        if world.pending_scrolls < 2:
            return
        world.pending_scrolls = 0
        if direction == "down":
            world.index = min(len(PAGES) - 1, world.index + 1)
        else:
            world.index = max(0, world.index - 1)


class _SortMatcher:
    def __init__(self, world: _World) -> None:
        self.world = world

    def match(self, _image, template):
        if template.name == "Task.SkillSelection.SortDefault":
            score = 0.99
        elif template.name == "Task.SkillSelection.SortAscending":
            score = 0.99 if self.world.sort_state == "ascending" else 0.81
        elif template.name == "Task.SkillSelection.SortDescending":
            score = 0.99 if self.world.sort_state == "descending" else 0.81
        else:
            score = 0.0
        return SimpleNamespace(score=score, matched=score >= template.threshold)


class _Observer:
    def __init__(self, world: _World, *, template_matcher=None) -> None:
        self.world = world
        self.event_log = None
        self.template_matcher = template_matcher

    def before_action(self, *, observed_layout_key=None):
        self.world.before_actions += 1

    def observe(
        self,
        captured=None,
        *,
        bgr=None,
        anchor_hit=None,
        retain_image=False,
        run_ocr=True,
    ):
        image = self.world.image()
        if not run_ocr:
            return _observation(None, bgr=image)
        self.world.ocr_calls += 1
        return _observation(self.world.lines(), bgr=image)


class _ClickExecutor:
    def __init__(self, world: _World, backend: _Backend) -> None:
        self.world = world
        self.backend = backend
        self.settle_seconds = 0

    def click(self, point, *, action_id, label, expected_page):
        world = self.world
        world.clicks.append((point.x, point.y, action_id))
        if action_id == "task.skill_selection.select":
            row_index = min(
                range(len(PAGES[world.index])),
                key=lambda index: abs(
                    point.y - ((232 + index * 45) / 562 + 0.0195)
                ),
            )
            skill_id = NAME_TO_ID[PAGES[world.index][row_index]]
            if skill_id not in world.selected:
                world.selected.add(skill_id)
                world.points -= PRICE
        elif action_id == "task.skill_selection.decide":
            world.owned.update(world.selected)
            world.selected.clear()
        elif action_id == "task.skill_selection.sort_order":
            world.sort_state = (
                "descending" if world.sort_state == "ascending" else "ascending"
            )
        elif action_id == "task.skill_selection.back_to_completion":
            world.back_requested = True


class _Source:
    def __init__(self, world: _World) -> None:
        self.world = world
        self.next_page = None
        self.sleep = lambda _seconds: None

    def current_page(self):
        return self.next_page

    def wait_for_page_change(self, page_kind, substate="", **kwargs):
        if self.world.back_requested:
            class Completion:
                page_kind = PageKind.COMPLETION_CONFIRM

            return Completion()
        return self.next_page


class SkillWheelAdapterTests(unittest.TestCase):
    def _adapter(self, *, world: _World | None = None, with_sort_matcher: bool = False):
        world = world or _World()
        backend = _Backend(world)
        observer = _Observer(
            world,
            template_matcher=_SortMatcher(world) if with_sort_matcher else None,
        )
        clicker = _ClickExecutor(world, backend)
        source = _Source(world)
        initial = _observation(world.lines(), bgr=world.image())
        adapter = SkillSelectionPageAdapter(
            initial,
            PageClassification(PageKind.SKILL_SELECTION, 0.9, "ocr"),
            source,
            observer,
            clicker,
            _pack(),
            skill_ids_by_name={name: NAME_TO_ID[name] for name in NAME_TO_ID},
        )
        source.next_page = adapter
        return world, backend, observer, clicker, adapter

    def test_wheel_scan_and_cached_acquire_use_no_drag_and_one_ocr_per_verified_page(self) -> None:
        world, backend, observer, clicker, adapter = self._adapter()

        catalog = adapter.scan_skill_catalog_wheel()

        self.assertEqual(
            [entry.name for entry in catalog.skills],
            ["技能A", "技能B", "技能C", "技能D", "技能E", "技能F"],
        )
        self.assertEqual(world.drag_calls, 0)
        self.assertEqual(world.ocr_calls, 2)
        self.assertTrue(all(amount == 1 for _direction, amount in world.scroll_calls))

        returned, report = adapter.acquire_with_report_cached(
            ["skill_a", "skill_b", "skill_c", "skill_d", "skill_e", "skill_f"]
        )

        self.assertEqual(returned.page_kind, PageKind.SKILL_SELECTION)
        self.assertEqual(set(report.selected_ids), set(NAME_TO_ID.values()))
        self.assertEqual(report.skipped, {})
        self.assertEqual(world.drag_calls, 0)
        self.assertEqual(world.points, 500 - 6 * PRICE)
        self.assertEqual(world.ocr_calls, 5)
        self.assertEqual(int(returned.skill_points), 500 - 6 * PRICE)
        self.assertTrue(all(offer.owned for offer in returned.offers))
        select_clicks = [click for click in world.clicks if click[2] == "task.skill_selection.select"]
        self.assertEqual(len(select_clicks), 6)
        self.assertEqual(world.clicks[-1][2], "task.skill_selection.decide")

    def test_adapter_wheel_step_sends_two_single_notches_and_stillness_has_no_ocr(self) -> None:
        world, _backend, observer, _clicker, adapter = self._adapter()

        adapter._wheel_step("down")
        observation, image = adapter._wait_for_list_still()

        self.assertEqual(world.scroll_calls, [("down", 1), ("down", 1)])
        self.assertIsNotNone(image)
        self.assertIsNone(observation.ocr)
        self.assertEqual(world.ocr_calls, 0)

    def test_page_anchor_ignores_right_side_dynamic_state_changes(self) -> None:
        cached = np.zeros((100, 100, 3), dtype=np.uint8)
        cached[20:30, 10:35] = 255
        cached[50:60, 10:40] = 255
        current = cached.copy()
        current[:, 70:] = (40, 200, 120)

        self.assertFalse(np.array_equal(cached, current))
        page = type(None)

        class Snapshot:
            list_image = cached

        self.assertTrue(PageAnchorVerifier.matches(Snapshot(), current))

    def test_alarm_legacy_offers_still_use_drag_path(self) -> None:
        world, _backend, _observer, _clicker, adapter = self._adapter()

        offers = adapter.offers

        self.assertGreater(world.drag_calls, 0)
        self.assertEqual(world.scroll_calls, [])
        self.assertIn("skill_a", {offer.skill_id for offer in offers})

    def test_window_message_alarm_legacy_offers_still_use_drag_path(self) -> None:
        world = _World()

        class DragScrollingBackend(_Backend):
            def __init__(self, target_world: _World) -> None:
                super().__init__(target_world)
                self.click_mode = "window_message"

            def drag(self, start, end, duration_ms=300):
                self.world.drag_calls += 1
                if end.y < start.y - 1e-4:
                    self.world.index = min(len(PAGES) - 1, self.world.index + 1)
                elif end.y > start.y + 1e-4:
                    self.world.index = max(0, self.world.index - 1)

        backend = DragScrollingBackend(world)
        observer = _Observer(world)
        clicker = _ClickExecutor(world, backend)
        source = _Source(world)
        source.next_page = None
        adapter = SkillSelectionPageAdapter(
            _observation(world.lines(), bgr=world.image()),
            PageClassification(PageKind.SKILL_SELECTION, 0.9, "ocr"),
            source,
            observer,
            clicker,
            _pack(),
            skill_ids_by_name={name: NAME_TO_ID[name] for name in NAME_TO_ID},
        )
        source.next_page = adapter

        offers = adapter.offers

        self.assertEqual(world.scroll_calls, [])
        self.assertGreater(world.drag_calls, 0)
        self.assertIn("skill_a", {offer.skill_id for offer in offers})
        self.assertIsNone(adapter._wheel_catalog)
        self.assertIsNone(adapter._scrollbar_controller)

    def test_revalidate_cached_button_uses_navigation_and_zero_ocr(self) -> None:
        world, _backend, _observer, _clicker, adapter = self._adapter(
            world=_World(locked={"skill_b"})
        )
        catalog = adapter.scan_skill_catalog_wheel()
        self.assertFalse(catalog.by_id["skill_b"].offer.select_enabled)
        ocr_after_scan = world.ocr_calls
        world.locked.clear()

        active = adapter.revalidate_cached_skill_buttons(["skill_b"])

        self.assertEqual(active, ("skill_b",))
        self.assertEqual(world.ocr_calls, ocr_after_scan)
        self.assertTrue(adapter.offers[1].select_enabled)

    def test_ending_upgrade_revalidates_unlocked_button_without_full_rescan(self) -> None:
        world = _World(upgrade_prereqs={"skill_c": "skill_b"})
        _world, _backend, _observer, _clicker, adapter = self._adapter(world=world)
        preset = EndingSkillPreset(
            preset_id="upgrade",
            account_id="account",
            name="升级",
            enabled=True,
            rules=[
                SkillPresetRule(
                    "skill_b",
                    "技能B",
                    priority=1,
                    stage_level=1,
                    kind="purchase",
                ),
                SkillPresetRule(
                    "skill_c",
                    "技能C",
                    priority=1,
                    stage_level=1,
                    kind="upgrade",
                    upgrade_from_id="skill_b",
                ),
            ],
        )

        class Completion:
            page_kind = PageKind.COMPLETION_CONFIRM

            def open_ending_skills(self):
                return adapter

        result = EndingSkillHandler(
            preset,
            legacy_learning_enabled=True,
        ).run(Completion())

        self.assertEqual(result.status, "completed", f"{result.reason} steps={result.steps} owned={world.owned}")
        self.assertEqual(result.details["learned_skill_ids"], ["skill_b"])
        self.assertEqual(result.details["upgraded_skill_ids"], ["skill_c"])
        self.assertEqual(world.drag_calls, 0)
        self.assertEqual(world.ocr_calls, 4)
        self.assertTrue({"skill_b", "skill_c"} <= world.owned)

    def test_ending_scan_normalizes_ascending_sort_to_descending(self) -> None:
        world = _World()
        world.sort_state = "ascending"
        world, _backend, _observer, _clicker, adapter = self._adapter(
            world=world,
            with_sort_matcher=True,
        )

        adapter.scan_skill_catalog_wheel()

        self.assertEqual(world.sort_state, "descending")
        sort_clicks = [
            click for click in world.clicks if click[2] == "task.skill_selection.sort_order"
        ]
        self.assertEqual(len(sort_clicks), 1)

    def test_ending_scan_keeps_already_descending_sort_without_click(self) -> None:
        world = _World()
        world.sort_state = "descending"
        world, _backend, _observer, _clicker, adapter = self._adapter(
            world=world,
            with_sort_matcher=True,
        )

        adapter.scan_skill_catalog_wheel()

        self.assertEqual(world.sort_state, "descending")
        sort_clicks = [
            click for click in world.clicks if click[2] == "task.skill_selection.sort_order"
        ]
        self.assertEqual(sort_clicks, [])

    def test_window_message_mode_uses_scrollbar_drag_for_scan_and_cached_navigation(self) -> None:
        world = _World()

        def scrollbar_image() -> np.ndarray:
            image = world.image()
            image[210:441, 439:442] = (217, 210, 211)
            thumb_top = (211, 314, 416)[world.index]
            image[thumb_top : thumb_top + 24, 439:442] = (140, 121, 123)
            return image

        class ScrollbarBackend(_Backend):
            def __init__(self, target_world: _World) -> None:
                super().__init__(target_world)
                self.click_mode = "window_message"

            def drag(self, start, end, duration_ms=300):
                self.world.drag_calls += 1
                if end.y > start.y + 1e-4:
                    self.world.index = min(len(PAGES) - 1, self.world.index + 1)
                elif end.y < start.y - 1e-4:
                    self.world.index = max(0, self.world.index - 1)

        class ScrollbarObserver(_Observer):
            def observe(
                self,
                captured=None,
                *,
                bgr=None,
                anchor_hit=None,
                retain_image=False,
                run_ocr=True,
            ):
                image = scrollbar_image()
                if not run_ocr:
                    return _observation(None, bgr=image)
                self.world.ocr_calls += 1
                return _observation(self.world.lines(), bgr=image)

        backend = ScrollbarBackend(world)
        observer = ScrollbarObserver(world)
        clicker = _ClickExecutor(world, backend)
        source = _Source(world)
        initial = _observation(world.lines(), bgr=scrollbar_image())
        adapter = SkillSelectionPageAdapter(
            initial,
            PageClassification(PageKind.SKILL_SELECTION, 0.9, "ocr"),
            source,
            observer,
            clicker,
            _pack(),
            skill_ids_by_name={name: NAME_TO_ID[name] for name in NAME_TO_ID},
        )
        source.next_page = adapter

        catalog = adapter.scan_skill_catalog_wheel()

        self.assertEqual(
            [entry.name for entry in catalog.skills],
            ["技能A", "技能B", "技能C", "技能D", "技能E", "技能F"],
        )
        self.assertEqual(world.scroll_calls, [])
        self.assertGreater(world.drag_calls, 0)
        self.assertEqual(world.ocr_calls, 2)
        self.assertEqual(catalog.diagnostics["scroll_strategy"], "scrollbar_drag")
        self.assertEqual(catalog.diagnostics["page_count"], 3)
        self.assertTrue(all(page.scroll_position is not None for page in catalog.pages))

        returned, report = adapter.acquire_with_report_cached(["skill_a"])

        self.assertEqual(returned.page_kind, PageKind.SKILL_SELECTION)
        self.assertEqual(report.selected_ids, ("skill_a",))
        self.assertEqual(world.scroll_calls, [])
        self.assertGreater(world.drag_calls, 0)


if __name__ == "__main__":
    unittest.main()
