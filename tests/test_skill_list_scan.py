from __future__ import annotations

import unittest
from dataclasses import replace
from pathlib import Path

import numpy as np

from uma_assistant.assets.ui_pack import UiPack
from uma_assistant.devices.base import CapturedViewport
from uma_assistant.engines.skills import SkillOffer
from uma_assistant.recognition.skill_refiner import SkillRefinementResult
from uma_assistant.recognition.windows_ocr import OcrLine, OcrResult, OcrWord
from uma_assistant.workflows.page_contracts import DescriptionOmissionState
from uma_assistant.workflows.skill_dynamic_state_resolver import (
    ResolvedSkillDynamicState,
    SkillDynamicStateResolver,
)
from uma_assistant.workflows.skill_identity_resolver import (
    ResolvedSkillIdentity,
    SkillIdentityResolver,
)
from uma_assistant.workflows.skill_list_row_parser import (
    DEFAULT_ALARM_SKILL_LAYOUT,
    SkillListRowCandidate,
    parse_skill_list_page,
)
from uma_assistant.workflows.skill_list_scan import (
    ListStillnessWaiter,
    ScannedSkillRow,
    SkillListIntegrityError,
    SkillListPageSnapshot,
    SkillListScanSession,
    SkillListScrollbarGeometry,
    SkillListStitcher,
    SkillListWheelConfig,
    SkillListWheelScanner,
    ScrollbarDragController,
    WheelController,
    detect_skill_list_scrollbar,
)
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


def _line(text: str, x: float, y: float, width: float, height: float = 14) -> OcrLine:
    return OcrLine(text, [OcrWord(text, x, y, width, height)])


def _observation(
    lines: list[OcrLine] | None,
    *,
    bgr: np.ndarray | None = None,
) -> TaskScreenObservation:
    width, height = 1000, 562
    image = bgr if bgr is not None else np.zeros((height, width, 3), dtype=np.uint8)
    return TaskScreenObservation(
        captured=CapturedViewport(
            width=width,
            height=height,
            stride=width * 4,
            pixel_format="BGRA",
            data=bytes(width * height * 4),
        ),
        bgr=image,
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
        points={},
        boxes={"task.alarm_skill.list": (0.18, 0.36, 0.28, 0.39)},
    )


def _page_lines(names: list[str], points: int = 792) -> list[OcrLine]:
    lines = [
        _line("説明省略ON", 155, 430, 90),
        _line(f"現在のスキルPt {points}", 260, 175, 120),
    ]
    for index, name in enumerate(names):
        y = 225 + index * 45
        lines.extend(
            [
                _line(name, 200, y, 100),
                _line("ヒントLv4", 380, y - 5, 75),
                _line("80", 390, y + 18, 25),
            ]
        )
    return lines


def _scanned_row(
    skill_id: str,
    *,
    row_index: int,
    y: float,
    price: int = 80,
    selected: bool = False,
) -> ScannedSkillRow:
    candidate = SkillListRowCandidate(
        raw_text=skill_id,
        normalized_text=skill_id,
        compact_text=skill_id,
        x=200,
        y=y - 7,
        width=100,
        height=14,
        row_index=row_index,
        row_center_y=y,
        select_point=(0.4155, y / 562 + 0.0195),
        price_if_present=price if price > 0 else None,
        hint_level_if_present=4,
        owned_if_present=False,
        selected_if_present=selected,
        button_active_if_present=True,
    )
    identity = ResolvedSkillIdentity(
        raw_name_key=skill_id.casefold(),
        skill_id=skill_id,
        display_name=skill_id,
        identity_confirmed=True,
    )
    offer = SkillOffer(
        skill_id=skill_id,
        name=skill_id,
        hint_level=4,
        price=price,
        available=price > 0,
        selected=selected,
        select_enabled=True,
    )
    state = ResolvedSkillDynamicState(
        offer=offer,
        click_point=(0.25, y / 562),
        select_point=candidate.select_point,
        select_enabled=True,
    )
    return ScannedSkillRow(candidate=candidate, identity=identity, state=state)


def _page(page_index: int, rows: list[tuple[str, int]], *, y_start: int = 200):
    scanned = tuple(
        _scanned_row(skill_id, row_index=index, y=y)
        for index, (skill_id, y) in enumerate(rows)
    )
    return SkillListPageSnapshot(
        page_index=page_index,
        rows=scanned,
        confirmed_rows=scanned,
        list_image=np.zeros((100, 100, 3), dtype=np.uint8),
    )


def _unknown_row(
    text: str,
    *,
    row_index: int,
    y: float,
    refined_name: str = "",
) -> ScannedSkillRow:
    row = _scanned_row(text, row_index=row_index, y=y)
    return replace(
        row,
        identity=replace(
            row.identity,
            skill_id=text.casefold(),
            identity_confirmed=False,
            refinement_status="ok" if refined_name else "not_needed",
            refined_name=refined_name,
        ),
    )


def _page_from_rows(
    page_index: int,
    rows: list[ScannedSkillRow],
) -> SkillListPageSnapshot:
    row_tuple = tuple(rows)
    return SkillListPageSnapshot(
        page_index=page_index,
        rows=row_tuple,
        confirmed_rows=tuple(row for row in row_tuple if row.confirmed),
        list_image=np.zeros((100, 100, 3), dtype=np.uint8),
    )


class _FakeRefiner:
    def __init__(self, candidates: list[str]) -> None:
        self.candidates = tuple(candidates)
        self.calls: list[object] = []

    def refine(self, request):
        self.calls.append(request)
        return SkillRefinementResult(
            status="ok",
            candidates=self.candidates,
            raw_text=self.candidates[0] if self.candidates else "",
            model_version="test",
            text_confidence=0.99,
        )


class _FocusedEngine:
    def __init__(self, line_text: str) -> None:
        self.line_text = line_text
        self.calls: list[dict] = []

    def recognize(self, image_path, *, language="ja", crop=None, scale=1.0):
        self.calls.append({"crop": crop, "scale": scale})
        width = int(crop[2]) if crop else 1000
        height = int(crop[3]) if crop else 562
        return OcrResult(
            language,
            width,
            height,
            [_line(self.line_text, 0, 0, width, height)],
        )


class SkillListRowAndIdentityTests(unittest.TestCase):
    def test_row_parser_preserves_coordinates_and_direct_dynamic_fields(self) -> None:
        observation = _observation(
            [
                _line("現在のスキルPt 792", 260, 175, 120),
                _line("説明省略ON", 155, 430, 90),
                _line("攻めの姿勢", 200, 225, 100),
                _line("ヒントLv最大", 380, 220, 90),
                _line("獲得済", 380, 240, 55),
                _line("探求心", 200, 275, 60),
                _line("ヒントLv4", 380, 270, 75),
                _line("選択中", 380, 290, 55),
                _line("78", 390, 293, 25),
            ]
        )

        parsed = parse_skill_list_page(observation)

        self.assertEqual(parsed.description_omission, DescriptionOmissionState.ON)
        self.assertEqual(parsed.skill_points_if_present, 792)
        self.assertEqual(len(parsed.rows), 2)
        first, second = parsed.rows
        self.assertEqual(first.raw_text, "攻めの姿勢")
        self.assertEqual(first.row_index, 0)
        self.assertTrue(first.owned_if_present)
        self.assertEqual(first.hint_level_if_present, 5)
        self.assertEqual(second.price_if_present, 78)
        self.assertTrue(second.selected_if_present)
        self.assertAlmostEqual(second.select_point[0], DEFAULT_ALARM_SKILL_LAYOUT.select_button_x)

    def test_identity_refinement_reuses_crop_cache_across_dynamic_changes(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        image[:, :] = (10, 20, 30)
        first_obs = _observation(
            [
                _line("説明省略ON", 155, 430, 90),
                _line("各ウマ娘◎", 200, 275, 110),
                _line("ヒントLv最大", 380, 270, 90),
                _line("66", 390, 293, 25),
            ],
            bgr=image,
        )
        second_obs = _observation(
            [
                _line("説明省略ON", 155, 430, 90),
                _line("各ウマ娘◎", 260, 275, 110),
                _line("ヒントLv4", 440, 270, 90),
                _line("90", 450, 293, 25),
            ],
            bgr=image,
        )
        refiner = _FakeRefiner(["冬ウマ娘◎"])
        resolver = SkillIdentityResolver(
            skill_ids_by_name={"冬ウマ娘◎": "skill_winter"},
            name_refiner=refiner,
        )
        first_candidate = parse_skill_list_page(first_obs).rows[0]
        second_candidate = parse_skill_list_page(second_obs).rows[0]

        first = resolver.resolve(first_candidate, first_obs)
        second = resolver.resolve(second_candidate, second_obs)

        self.assertEqual(first.skill_id, "skill_winter")
        self.assertEqual(second.skill_id, "skill_winter")
        self.assertTrue(second.identity_confirmed)
        self.assertEqual(len(refiner.calls), 1)

    def test_identity_resolver_shadow_never_confirms_identity(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        image[:, :] = (10, 20, 30)
        observation = _observation(
            [
                _line("説明省略ON", 155, 430, 90),
                _line("各ウマ娘◎", 200, 275, 110),
            ],
            bgr=image,
        )
        resolver = SkillIdentityResolver(
            skill_ids_by_name={"冬ウマ娘◎": "skill_winter"},
            name_refiner=_FakeRefiner(["冬ウマ娘◎"]),
            name_refiner_shadow=True,
        )
        candidate = parse_skill_list_page(observation).rows[0]

        result = resolver.resolve(candidate, observation)

        self.assertFalse(result.identity_confirmed)
        self.assertNotEqual(result.skill_id, "skill_winter")

    def test_scan_session_refines_inactive_button_row_for_anchor_identity(self) -> None:
        # No green + button is drawn, so button_active_if_present is False.
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        observation = _observation(
            [
                _line("現在のスキルPt 792", 260, 175, 120),
                _line("説明省略ON", 155, 430, 90),
                _line("レースの真題・カ", 200, 275, 110),
                _line("ヒントLv3", 380, 270, 75),
                _line("180", 390, 293, 25),
            ],
            bgr=image,
        )
        refiner = _FakeRefiner(["レースの真髄・カ"])
        resolver = SkillIdentityResolver(
            skill_ids_by_name={"レースの真髄・力": "skill_210111"},
            name_refiner=refiner,
        )
        session = SkillListScanSession(
            layout=DEFAULT_ALARM_SKILL_LAYOUT,
            identity_resolver=resolver,
            dynamic_state_resolver=SkillDynamicStateResolver(),
        )

        page = session.parse_page(observation, 0)

        self.assertEqual(len(page.rows), 1)
        row = page.rows[0]
        self.assertEqual(row.identity.skill_id, "skill_210111")
        self.assertTrue(row.identity.identity_confirmed)
        self.assertFalse(row.state.select_enabled)
        self.assertEqual(len(page.confirmed_rows), 1)
        self.assertEqual(len(refiner.calls), 1)

    def test_scan_session_keeps_refined_name_for_catalog_outside_row(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        observation = _observation(
            [
                _line("現在のスキルPt 792", 260, 175, 120),
                _line("説明省略ON", 155, 430, 90),
                _line("ぶっちきり!", 200, 275, 110),
                _line("ヒントLv4", 380, 270, 75),
                _line("144", 390, 293, 25),
            ],
            bgr=image,
        )
        resolver = SkillIdentityResolver(
            skill_ids_by_name={},
            name_refiner=_FakeRefiner(["ぷっちぎＵ！"]),
        )
        session = SkillListScanSession(
            layout=DEFAULT_ALARM_SKILL_LAYOUT,
            identity_resolver=resolver,
            dynamic_state_resolver=SkillDynamicStateResolver(),
        )

        page = session.parse_page(observation, 0)

        self.assertEqual(len(page.rows), 1)
        row = page.rows[0]
        self.assertFalse(row.confirmed)
        self.assertEqual(row.identity.refined_name, "ぷっちぎＵ！")
        self.assertEqual(row.identity.refinement_status, "ok")
        self.assertEqual(len(page.confirmed_rows), 0)


class SkillDynamicStateResolverTests(unittest.TestCase):
    def test_local_price_and_points_ocr_are_deferred_until_explicitly_allowed(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        image[276:296, 407:425] = (45, 200, 130)
        observation = _observation(
            [
                _line("現在のスキルPt", 260, 175, 120),
                _line("説明省略ON", 155, 430, 90),
                _line("好戦的", 200, 275, 80),
                _line("ヒントLv4", 380, 270, 75),
            ],
            bgr=image,
        )
        parsed = parse_skill_list_page(observation)
        engine = _FocusedEngine("117")
        resolver = SkillDynamicStateResolver(ocr_engine=engine)
        identity = ResolvedSkillIdentity("好戦的", "skill_fight", "好戦的", True)
        candidate = parsed.rows[0]

        direct_points = resolver.resolve_skill_points(
            observation,
            parsed,
            allow_local_ocr=False,
        )
        no_fallback = resolver.resolve_row(
            candidate,
            identity,
            observation,
            width=parsed.width,
            height=parsed.height,
            allow_price_fallback=False,
            allow_price_cache=False,
        )
        with_fallback = resolver.resolve_row(
            candidate,
            identity,
            observation,
            width=parsed.width,
            height=parsed.height,
            allow_price_fallback=True,
            allow_price_cache=False,
        )

        self.assertIsNone(direct_points)
        self.assertEqual(no_fallback.offer.price, 0)
        self.assertFalse(no_fallback.offer.available)
        self.assertEqual(with_fallback.offer.price, 117)
        self.assertTrue(with_fallback.offer.available)
        self.assertEqual(len(engine.calls), 1)


class SkillListStitcherTests(unittest.TestCase):
    def setUp(self) -> None:
        self.stitcher = SkillListStitcher(SkillListWheelConfig())
        all_rows = ["A", "B", "C", "D"]
        self.catalog = self.stitcher.start(_page(0, [(name, 200 + i * 100) for i, name in enumerate(all_rows)]))

    def test_three_row_overlap_appends_only_new_tail(self) -> None:
        page = _page(
            1,
            [("B", 100), ("C", 200), ("D", 300), ("E", 400)],
        )

        result = self.stitcher.stitch(self.catalog, page, direction="down")

        self.assertEqual([entry.skill_id for entry in result.skills], ["A", "B", "C", "D", "E"])

    def test_one_missing_overlap_row_is_tolerated_with_two_anchors(self) -> None:
        page = _page(1, [("C", 200), ("D", 300), ("E", 400)])

        result = self.stitcher.stitch(self.catalog, page, direction="down")

        self.assertEqual([entry.skill_id for entry in result.skills], ["A", "B", "C", "D", "E"])

    def test_insufficient_anchor_count_fails_closed(self) -> None:
        page = _page(1, [("D", 300), ("E", 400)])

        with self.assertRaises(SkillListIntegrityError):
            self.stitcher.stitch(self.catalog, page, direction="down")

    def test_order_conflict_and_duplicate_ids_fail_closed(self) -> None:
        with self.assertRaises(SkillListIntegrityError):
            self.stitcher.stitch(
                self.catalog,
                _page(1, [("C", 200), ("B", 300), ("E", 400)]),
                direction="down",
            )
        with self.assertRaises(SkillListIntegrityError):
            self.stitcher.stitch(
                self.catalog,
                _page(1, [("C", 200), ("C", 300)]),
                direction="down",
            )

    def test_new_confirmed_row_with_enough_visible_anchors_is_added(self) -> None:
        result = self.stitcher.stitch(
            self.catalog,
            _page(1, [("B", 100), ("E", 200), ("C", 300), ("D", 400)]),
            direction="down",
        )

        self.assertIn("E", [entry.skill_id for entry in result.skills])
        self.assertEqual(len(result.skills), 5)

    def test_wrong_scroll_direction_fails_closed(self) -> None:
        with self.assertRaises(SkillListIntegrityError):
            self.stitcher.stitch(
                self.catalog,
                _page(1, [("B", 300), ("C", 400), ("D", 500), ("E", 600)]),
                direction="down",
            )

    def test_unknown_row_can_supply_second_anchor_without_entering_catalog(self) -> None:
        stitcher = SkillListStitcher(SkillListWheelConfig())
        page0 = _page_from_rows(
            0,
            [
                _scanned_row("A", row_index=0, y=200),
                _scanned_row("B", row_index=1, y=300),
                _unknown_row("ぶっちきり!", row_index=2, y=400),
            ],
        )
        catalog = stitcher.start(page0)
        page1 = _page_from_rows(
            1,
            [
                _scanned_row("B", row_index=0, y=200),
                _unknown_row("ぶっちきり!", row_index=1, y=300),
                _scanned_row("C", row_index=2, y=400),
            ],
        )

        result = stitcher.stitch(catalog, page1, direction="down")

        self.assertEqual([entry.skill_id for entry in result.skills], ["A", "B", "C"])
        self.assertNotIn("ぶっちきり!", result.by_id)

    def test_stationary_unknown_row_does_not_count_as_overlap_anchor(self) -> None:
        stitcher = SkillListStitcher(SkillListWheelConfig())
        page0 = _page_from_rows(
            0,
            [
                _scanned_row("A", row_index=0, y=200),
                _scanned_row("B", row_index=1, y=300),
                _unknown_row("ぶっちきり!", row_index=2, y=400),
            ],
        )
        catalog = stitcher.start(page0)
        page1 = _page_from_rows(
            1,
            [
                _scanned_row("B", row_index=0, y=200),
                _unknown_row("ぶっちきり!", row_index=1, y=400),
                _scanned_row("C", row_index=2, y=500),
            ],
        )

        with self.assertRaisesRegex(SkillListIntegrityError, "重叠锚点"):
            stitcher.stitch(catalog, page1, direction="down")

    def test_unknown_only_overlap_can_bridge_to_new_confirmed_row(self) -> None:
        stitcher = SkillListStitcher(SkillListWheelConfig())
        page0 = _page_from_rows(
            0,
            [
                _scanned_row("A", row_index=0, y=200),
                _unknown_row("未知一", row_index=1, y=300),
                _unknown_row("未知二", row_index=2, y=400),
            ],
        )
        catalog = stitcher.start(page0)
        page1 = _page_from_rows(
            1,
            [
                _unknown_row("未知一", row_index=0, y=200),
                _unknown_row("未知二", row_index=1, y=300),
                _scanned_row("B", row_index=2, y=400),
            ],
        )

        result = stitcher.stitch(catalog, page1, direction="down")

        self.assertEqual([entry.skill_id for entry in result.skills], ["A", "B"])

    def test_unknown_overlap_does_not_require_any_confirmed_anchor(self) -> None:
        stitcher = SkillListStitcher(SkillListWheelConfig())
        page0 = _page_from_rows(
            0,
            [
                _unknown_row("未知一", row_index=0, y=300),
                _unknown_row("未知二", row_index=1, y=400),
            ],
        )
        catalog = stitcher.start(page0)
        page1 = _page_from_rows(
            1,
            [
                _unknown_row("未知一", row_index=0, y=200),
                _unknown_row("未知二", row_index=1, y=300),
                _scanned_row("目标技能", row_index=2, y=400),
            ],
        )

        result = stitcher.stitch(catalog, page1, direction="down")

        self.assertEqual([entry.skill_id for entry in result.skills], ["目标技能"])
        self.assertEqual(len(result.pages), 2)

    def test_refined_visible_name_matches_across_raw_ocr_differences(self) -> None:
        stitcher = SkillListStitcher(SkillListWheelConfig())
        page0 = _page_from_rows(
            0,
            [
                _scanned_row("A", row_index=0, y=200),
                _unknown_row(
                    "ぶっちきり!",
                    row_index=1,
                    y=300,
                    refined_name="ぷっちぎＵ！",
                ),
            ],
        )
        catalog = stitcher.start(page0)
        page1 = _page_from_rows(
            1,
            [
                _scanned_row("A", row_index=0, y=100),
                _unknown_row(
                    "ぶっちぎり?",
                    row_index=1,
                    y=200,
                    refined_name="ぷっちぎＵ！",
                ),
                _scanned_row("B", row_index=2, y=300),
            ],
        )

        result = stitcher.stitch(catalog, page1, direction="down")

        self.assertEqual([entry.skill_id for entry in result.skills], ["A", "B"])
        self.assertNotIn("ぶっちぎり!", result.by_id)

    def test_single_unknown_row_without_confirmed_anchor_fails_closed(self) -> None:
        stitcher = SkillListStitcher(SkillListWheelConfig())
        page0 = _page_from_rows(
            0,
            [
                _scanned_row("A", row_index=0, y=200),
                _unknown_row("未知一", row_index=1, y=300),
            ],
        )
        catalog = stitcher.start(page0)
        page1 = _page_from_rows(
            1,
            [
                _unknown_row("未知一", row_index=0, y=200),
                _scanned_row("B", row_index=1, y=300),
            ],
        )

        with self.assertRaisesRegex(SkillListIntegrityError, "重叠锚点"):
            stitcher.stitch(catalog, page1, direction="down")


class SkillListWheelScannerTests(unittest.TestCase):
    def test_wheel_controller_sends_two_single_notch_events(self) -> None:
        class Backend:
            def __init__(self) -> None:
                self.calls = []

            def scroll(self, point, direction, amount=1):
                self.calls.append((point.x, point.y, direction, amount))

        backend = Backend()
        controller = WheelController(
            backend,
            _pack(),
            config=SkillListWheelConfig(wheel_event_gap_seconds=0),
            sleep=lambda _seconds: None,
        )

        controller.step("down")

        self.assertEqual([call[2:] for call in backend.calls], [("down", 1), ("down", 1)])
        self.assertTrue(all(0.18 <= call[0] <= 0.46 for call in backend.calls))
        self.assertTrue(all(0.36 <= call[1] <= 0.75 for call in backend.calls))

    def test_scanner_reuses_initial_ocr_and_runs_one_ocr_per_moved_page(self) -> None:
        pages = [
            ["技能A", "技能B", "技能C", "技能D"],
            ["技能B", "技能C", "技能D", "技能E"],
            ["技能C", "技能D", "技能E", "技能F"],
        ]
        images = []
        for index in range(len(pages)):
            image = np.zeros((562, 1000, 3), dtype=np.uint8)
            image[250 + index * 35 : 260 + index * 35, 200:430] = 255
            images.append(image)
        initial = _observation(_page_lines(pages[0]), bgr=images[0])
        state = {"index": 0, "pending": 0, "ocr": 0, "still_obs": []}

        class PairScrollBackend:
            def __init__(self) -> None:
                self.calls = []

            def scroll(self, point, direction, amount=1):
                self.calls.append((direction, amount))
                state["pending"] += 1
                if state["pending"] < 2:
                    return
                state["pending"] = 0
                if direction == "down":
                    state["index"] = min(len(pages) - 1, state["index"] + 1)
                else:
                    state["index"] = max(0, state["index"] - 1)

        backend = PairScrollBackend()

        def no_ocr_capture():
            observation = _observation(None, bgr=images[state["index"]])
            state["still_obs"].append(observation)
            return observation

        def observe_with_ocr(still):
            state["ocr"] += 1
            return _observation(_page_lines(pages[state["index"]]), bgr=still.bgr)

        reader_resolver = SkillIdentityResolver(
            skill_ids_by_name={name: f"id_{index}" for name, index in zip(pages[0] + ["技能E", "技能F"], range(6))}
        )
        dynamic = SkillDynamicStateResolver()
        session = SkillListScanSession(
            layout=DEFAULT_ALARM_SKILL_LAYOUT,
            identity_resolver=reader_resolver,
            dynamic_state_resolver=dynamic,
        )
        config = SkillListWheelConfig(
            wheel_event_gap_seconds=0,
            still_poll_seconds=0,
            max_still_polls=4,
        )
        wheel = WheelController(
            backend,
            _pack(),
            config=config,
            sleep=lambda _seconds: None,
        )
        stillness = ListStillnessWaiter(
            no_ocr_capture,
            lambda observation: observation.bgr[round(0.36 * 562) : round(0.75 * 562), round(0.18 * 1000) : round(0.46 * 1000)],
            config=config,
            sleep=lambda _seconds: None,
        )
        scanner = SkillListWheelScanner(
            session,
            wheel,
            stillness,
            observe_with_ocr,
            lambda observation: observation.bgr[round(0.36 * 562) : round(0.75 * 562), round(0.18 * 1000) : round(0.46 * 1000)],
            config=config,
        )

        catalog = scanner.scan(initial_observation=initial)

        self.assertEqual(
            [entry.name for entry in catalog.skills],
            ["技能A", "技能B", "技能C", "技能D", "技能E", "技能F"],
        )
        self.assertEqual(len(catalog.pages), 3)
        self.assertTrue(catalog.reached_bottom)
        self.assertEqual(state["ocr"], 2)
        self.assertTrue(catalog.diagnostics["reused_initial_ocr"])
        self.assertEqual(catalog.diagnostics["ocr_count"], 2)
        self.assertTrue(all(amount == 1 for _direction, amount in backend.calls))
        self.assertTrue(all(observation.ocr is None for observation in state["still_obs"]))

    def test_scanner_rejects_stationary_unknown_page_without_movement(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        initial = _observation(
            _page_lines(["未知技能A", "未知技能B", "未知技能C", "未知技能D"]),
            bgr=image,
        )
        state = {"scrolls": 0, "ocr": 0}

        class NoopScrollBackend:
            def scroll(self, point, direction, amount=1):
                state["scrolls"] += 1

        def no_ocr_capture():
            return _observation(None, bgr=image)

        def observe_with_ocr(still):
            state["ocr"] += 1
            return _observation(
                _page_lines(["未知技能A", "未知技能B", "未知技能C", "未知技能D"]),
                bgr=still.bgr,
            )

        session = SkillListScanSession(
            layout=DEFAULT_ALARM_SKILL_LAYOUT,
            identity_resolver=SkillIdentityResolver(skill_ids_by_name={}),
            dynamic_state_resolver=SkillDynamicStateResolver(),
        )
        config = SkillListWheelConfig(
            wheel_event_gap_seconds=0,
            still_poll_seconds=0,
            max_still_polls=4,
        )
        wheel = WheelController(
            NoopScrollBackend(),
            _pack(),
            config=config,
            sleep=lambda _seconds: None,
        )
        stillness = ListStillnessWaiter(
            no_ocr_capture,
            lambda observation: observation.bgr[
                round(0.36 * 562) : round(0.75 * 562),
                round(0.18 * 1000) : round(0.46 * 1000),
            ],
            config=config,
            sleep=lambda _seconds: None,
        )
        scanner = SkillListWheelScanner(
            session,
            wheel,
            stillness,
            observe_with_ocr,
            lambda observation: observation.bgr[
                round(0.36 * 562) : round(0.75 * 562),
                round(0.18 * 1000) : round(0.46 * 1000),
            ],
            config=config,
        )

        with self.assertRaisesRegex(SkillListIntegrityError, "未产生任何已确认位移"):
            scanner.scan(initial_observation=initial)

        self.assertEqual(state["ocr"], 0)
        self.assertEqual(state["scrolls"], 4)

    def test_scanner_accepts_catalog_outside_rows_when_list_scrolls(self) -> None:
        pages = [
            ["未知A", "未知B", "未知C", "未知D"],
            ["未知C", "未知D", "未知E", "未知F"],
        ]
        images = []
        for index in range(len(pages)):
            image = np.zeros((562, 1000, 3), dtype=np.uint8)
            image[250 + index * 35 : 260 + index * 35, 200:430] = 255
            images.append(image)
        initial = _observation(_page_lines(pages[0]), bgr=images[0])
        state = {"index": 0, "pending": 0, "ocr": 0}

        class PairScrollBackend:
            def scroll(self, point, direction, amount=1):
                state["pending"] += 1
                if state["pending"] < 2:
                    return
                state["pending"] = 0
                if direction == "down":
                    state["index"] = min(len(pages) - 1, state["index"] + 1)
                else:
                    state["index"] = max(0, state["index"] - 1)

        def no_ocr_capture():
            return _observation(None, bgr=images[state["index"]])

        def observe_with_ocr(still):
            state["ocr"] += 1
            return _observation(_page_lines(pages[state["index"]]), bgr=still.bgr)

        list_crop = lambda observation: observation.bgr[
            round(0.36 * 562) : round(0.75 * 562),
            round(0.18 * 1000) : round(0.46 * 1000),
        ]
        session = SkillListScanSession(
            layout=DEFAULT_ALARM_SKILL_LAYOUT,
            identity_resolver=SkillIdentityResolver(skill_ids_by_name={}),
            dynamic_state_resolver=SkillDynamicStateResolver(),
        )
        config = SkillListWheelConfig(
            wheel_event_gap_seconds=0,
            still_poll_seconds=0,
            max_still_polls=4,
        )
        wheel = WheelController(
            PairScrollBackend(),
            _pack(),
            config=config,
            sleep=lambda _seconds: None,
        )
        stillness = ListStillnessWaiter(
            no_ocr_capture,
            list_crop,
            config=config,
            sleep=lambda _seconds: None,
        )
        scanner = SkillListWheelScanner(
            session,
            wheel,
            stillness,
            observe_with_ocr,
            list_crop,
            config=config,
        )

        catalog = scanner.scan(initial_observation=initial)

        self.assertEqual(catalog.skills, ())
        self.assertEqual(len(catalog.pages), 2)
        self.assertTrue(catalog.reached_bottom)
        self.assertEqual(state["ocr"], 1)

    def test_scanner_rejects_noop_wheel_even_with_confirmed_initial_page(self) -> None:
        names = ["技能A", "技能B", "技能C", "技能D"]
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        image[250:260, 200:430] = 255
        initial = _observation(_page_lines(names), bgr=image)

        class NoopScrollBackend:
            def scroll(self, point, direction, amount=1):
                return None

        def no_ocr_capture():
            return _observation(None, bgr=image)

        session = SkillListScanSession(
            layout=DEFAULT_ALARM_SKILL_LAYOUT,
            identity_resolver=SkillIdentityResolver(
                skill_ids_by_name={name: f"id_{index}" for index, name in enumerate(names)}
            ),
            dynamic_state_resolver=SkillDynamicStateResolver(),
        )
        config = SkillListWheelConfig(
            wheel_event_gap_seconds=0,
            still_poll_seconds=0,
            max_still_polls=4,
        )
        wheel = WheelController(
            NoopScrollBackend(),
            _pack(),
            config=config,
            sleep=lambda _seconds: None,
        )
        list_crop = lambda observation: observation.bgr[
            round(0.36 * 562) : round(0.75 * 562),
            round(0.18 * 1000) : round(0.46 * 1000),
        ]
        stillness = ListStillnessWaiter(
            no_ocr_capture,
            list_crop,
            config=config,
            sleep=lambda _seconds: None,
        )
        scanner = SkillListWheelScanner(
            session,
            wheel,
            stillness,
            lambda still: _observation(_page_lines(names), bgr=still.bgr),
            list_crop,
            config=config,
        )

        with self.assertRaisesRegex(SkillListIntegrityError, "未产生任何已确认位移"):
            scanner.scan(initial_observation=initial)

    def test_scanner_recovers_overscrolled_page_with_single_notch_backtrack(self) -> None:
        names = [f"技能{index:02d}" for index in range(12)]
        name_to_id = {name: f"skill_{index:02d}" for index, name in enumerate(names)}
        total_rows = len(names)
        max_offset = float(total_rows - 4)
        state = {"offset": 0.0, "first_down_events": 0}

        def visible_rows() -> list[int]:
            start = max(0, min(total_rows - 4, int(state["offset"] + 1e-9)))
            return list(range(start, min(total_rows, start + 4)))

        def image() -> np.ndarray:
            image = np.zeros((562, 1000, 3), dtype=np.uint8)
            for row_index in visible_rows():
                y = round(225 + (row_index - state["offset"]) * 45)
                if 190 <= y <= 410:
                    right = 210 + row_index * 14
                    image[max(0, y - 6) : min(562, y + 6), 200:right] = 255
            return image

        def lines() -> list[OcrLine]:
            page_lines = [
                _line("説明省略ON", 155, 430, 90),
                _line("現在のスキルPt 792", 260, 175, 120),
            ]
            for row_index in visible_rows():
                y = 225 + (row_index - state["offset"]) * 45
                page_lines.extend(
                    [
                        _line(names[row_index], 200, y, 100),
                        _line("ヒントLv4", 380, y - 5, 75),
                        _line("80", 390, y + 18, 25),
                    ]
                )
            return page_lines

        class OverscrollBackend:
            def __init__(self) -> None:
                self.calls: list[tuple[str, int]] = []

            def scroll(self, point, direction, amount=1):
                self.calls.append((direction, amount))
                if direction == "down":
                    if state["first_down_events"] < 2:
                        state["first_down_events"] += 1
                        state["offset"] = min(max_offset, state["offset"] + 1.25)
                    else:
                        state["offset"] = min(max_offset, state["offset"] + 0.5)
                else:
                    state["offset"] = max(0.0, state["offset"] - 0.5)

        def no_ocr_capture():
            return _observation(None, bgr=image())

        def list_crop(observation):
            return observation.bgr[
                round(0.36 * 562) : round(0.75 * 562),
                round(0.18 * 1000) : round(0.46 * 1000),
            ]

        session = SkillListScanSession(
            layout=DEFAULT_ALARM_SKILL_LAYOUT,
            identity_resolver=SkillIdentityResolver(skill_ids_by_name=name_to_id),
            dynamic_state_resolver=SkillDynamicStateResolver(),
        )
        config = SkillListWheelConfig(
            wheel_event_gap_seconds=0,
            still_poll_seconds=0,
            max_still_polls=4,
            overlap_recovery_nudges=3,
            max_overlap_recoveries=2,
        )
        wheel = WheelController(
            OverscrollBackend(),
            _pack(),
            config=config,
            sleep=lambda _seconds: None,
        )
        stillness = ListStillnessWaiter(
            no_ocr_capture,
            list_crop,
            config=config,
            sleep=lambda _seconds: None,
        )
        scanner = SkillListWheelScanner(
            session,
            wheel,
            stillness,
            lambda still: _observation(lines(), bgr=still.bgr),
            list_crop,
            config=config,
        )

        catalog = scanner.scan(initial_observation=_observation(lines(), bgr=image()))

        self.assertEqual([entry.name for entry in catalog.skills], names)
        self.assertTrue(catalog.reached_bottom)
        self.assertEqual(wheel.nudge_count, 1)
        self.assertEqual(catalog.diagnostics["overlap_recoveries"], 1)
        self.assertEqual(catalog.diagnostics["wheel_nudges"], 1)


def _scrollbar_image(
    *,
    width: int = 1000,
    height: int = 562,
    x: int = 440,
    track_top: int = 210,
    track_bottom: int = 440,
    thumb_top: int = 300,
    thumb_bottom: int = 323,
) -> np.ndarray:
    image = np.full((height, width, 3), 255, dtype=np.uint8)
    # A few card-like colored and short gray bands to the left of the scrollbar.
    image[216:250, 200:410] = (200, 180, 60)
    image[270:304, 200:410] = (60, 180, 230)
    image[324:350, 200:410] = (190, 190, 190)
    image[track_top : track_bottom + 1, x - 1 : x + 2] = (217, 210, 211)
    image[thumb_top : thumb_bottom + 1, x - 1 : x + 2] = (140, 121, 123)
    return image


class SkillListScrollbarTests(unittest.TestCase):
    def test_detector_recomputes_track_and_thumb_geometry_for_changing_list_sizes(self) -> None:
        cases = [
            (440, 210, 440, 211, 234),
            (438, 240, 399, 320, 331),
        ]
        for x, track_top, track_bottom, thumb_top, thumb_bottom in cases:
            with self.subTest(
                x=x,
                track=(track_top, track_bottom),
                thumb=(thumb_top, thumb_bottom),
            ):
                image = _scrollbar_image(
                    x=x,
                    track_top=track_top,
                    track_bottom=track_bottom,
                    thumb_top=thumb_top,
                    thumb_bottom=thumb_bottom,
                )

                geometry = detect_skill_list_scrollbar(image)

                self.assertIsNotNone(geometry)
                assert geometry is not None
                self.assertEqual(geometry.x, x)
                self.assertEqual(geometry.track_top, track_top)
                self.assertEqual(geometry.track_bottom, track_bottom)
                self.assertEqual(geometry.thumb_top, thumb_top)
                self.assertEqual(geometry.thumb_bottom, thumb_bottom)
                self.assertEqual(geometry.track_height, track_bottom - track_top + 1)
                self.assertEqual(geometry.thumb_height, thumb_bottom - thumb_top + 1)

    def test_detector_returns_none_without_vertical_scrollbar(self) -> None:
        image = np.full((562, 1000, 3), 255, dtype=np.uint8)
        image[220:400, 200:410] = (60, 180, 230)

        self.assertIsNone(detect_skill_list_scrollbar(image))

    def test_detector_ignores_warm_panel_border_above_scrollbar_track(self) -> None:
        image = _scrollbar_image(
            track_top=210,
            track_bottom=440,
            thumb_top=211,
            thumb_bottom=234,
        )
        # Same warm beige border color observed above the track in the game UI.
        image[185:210, 430:450] = (126, 145, 154)

        geometry = detect_skill_list_scrollbar(image)

        self.assertIsNotNone(geometry)
        assert geometry is not None
        self.assertEqual(geometry.track_top, 210)
        self.assertEqual(geometry.track_bottom, 440)
        self.assertEqual(geometry.thumb_top, 211)
        self.assertEqual(geometry.thumb_bottom, 234)

    def test_step_distance_scales_with_thumb_height_not_fixed_track_length(self) -> None:
        long_track = SkillListScrollbarGeometry(
            x=440,
            track_top=210,
            track_bottom=440,
            thumb_top=300,
            thumb_bottom=323,
            frame_width=1000,
            frame_height=562,
        )
        short_track = SkillListScrollbarGeometry(
            x=440,
            track_top=210,
            track_bottom=350,
            thumb_top=280,
            thumb_bottom=303,
            frame_width=1000,
            frame_height=562,
        )
        smaller_thumb = SkillListScrollbarGeometry(
            x=440,
            track_top=210,
            track_bottom=440,
            thumb_top=300,
            thumb_bottom=315,
            frame_width=1000,
            frame_height=562,
        )

        long_target, long_drag = long_track.step_target_y("down", 0.5)
        short_target, short_drag = short_track.step_target_y("down", 0.5)
        small_target, small_drag = smaller_thumb.step_target_y("down", 0.5)

        self.assertTrue(long_drag and short_drag and small_drag)
        self.assertEqual(long_target - long_track.thumb_center_y, 12)
        self.assertEqual(short_target - short_track.thumb_center_y, 12)
        self.assertEqual(small_target - smaller_thumb.thumb_center_y, 8)
        self.assertEqual(long_track.top_clamp_y, 186)
        nudge_target, nudge_drag = long_track.nudge_target_y("up", 0.25)
        self.assertTrue(nudge_drag)
        self.assertEqual(nudge_target, long_track.thumb_center_y - 6)

    def test_scrollbar_controller_drags_current_geometry_without_wheel(self) -> None:
        image = _scrollbar_image(thumb_top=300, thumb_bottom=323)

        class DragBackend:
            def __init__(self) -> None:
                self.drags: list[tuple[float, float, float, float, int]] = []
                self.scroll_calls = 0

            def drag(self, start, end, duration_ms=300):
                self.drags.append((start.x, start.y, end.x, end.y, duration_ms))

            def scroll(self, *_args, **_kwargs):
                self.scroll_calls += 1

        backend = DragBackend()
        config = SkillListWheelConfig(
            scrollbar_step_fraction=0.5,
            scrollbar_nudge_fraction=0.25,
            scrollbar_drag_duration_ms=420,
            scrollbar_nudge_duration_ms=260,
        )
        controller = ScrollbarDragController(
            backend,
            _pack(),
            config=config,
            capture_frame=lambda: image.copy(),
            sleep=lambda _seconds: None,
        )

        controller.step("down")
        start_x, start_y, end_x, end_y, duration_ms = backend.drags[-1]
        self.assertAlmostEqual(start_x, 440 / 999)
        self.assertAlmostEqual(end_x, 440 / 999)
        self.assertAlmostEqual(start_y, 311 / 561)
        self.assertAlmostEqual(end_y, 323 / 561)
        self.assertEqual(duration_ms, 420)

        controller.step("up")
        _sx, _sy, _ex, up_end_y, _duration = backend.drags[-1]
        self.assertAlmostEqual(up_end_y, 299 / 561)

        controller.nudge("up")
        _sx, _sy, _ex, nudge_end_y, nudge_duration = backend.drags[-1]
        self.assertAlmostEqual(nudge_end_y, 305 / 561)
        self.assertEqual(nudge_duration, 260)

        self.assertTrue(controller.move_to_top())
        _sx, _sy, _ex, top_end_y, _duration = backend.drags[-1]
        self.assertAlmostEqual(top_end_y, 186 / 561)
        self.assertEqual(backend.scroll_calls, 0)
        self.assertEqual(controller.nudge_count, 1)
        self.assertEqual(controller.step_count, 3)
        self.assertEqual(controller.diagnostics()["scroll_strategy"], "scrollbar_drag")
        self.assertIn("scrollbar", controller.diagnostics())

    def test_scrollbar_controller_retries_through_transient_track_occlusion(self) -> None:
        clean = _scrollbar_image(thumb_top=300, thumb_bottom=323)
        occluded = clean.copy()
        occluded[260:281, 430:451] = (255, 240, 200)

        class DragBackend:
            def __init__(self) -> None:
                self.drags: list[tuple[float, float, float, float, int]] = []

            def drag(self, start, end, duration_ms=300):
                self.drags.append((start.x, start.y, end.x, end.y, duration_ms))

        backend = DragBackend()
        sleep_log: list[float] = []
        controller = ScrollbarDragController(
            backend,
            _pack(),
            config=SkillListWheelConfig(
                scrollbar_geometry_retry_delay_seconds=0.01,
                scrollbar_geometry_max_retries=4,
                scrollbar_step_fraction=0.5,
            ),
            capture_frame=lambda: clean.copy(),
            sleep=lambda seconds: sleep_log.append(seconds),
        )
        controller.current_geometry()
        sleep_log.clear()
        frames = [occluded.copy(), occluded.copy(), clean.copy()]
        controller.capture_frame = lambda: frames.pop(0) if frames else clean.copy()

        controller.step("down")

        self.assertEqual(len(backend.drags), 1)
        _sx, start_y, _ex, end_y, _duration = backend.drags[0]
        self.assertAlmostEqual(start_y, 311 / 561)
        self.assertAlmostEqual(end_y, 323 / 561)
        self.assertGreaterEqual(
            sum(1 for seconds in sleep_log if abs(seconds - 0.01) < 1e-9),
            2,
        )

    def test_scrollbar_controller_fails_closed_on_persistent_occlusion(self) -> None:
        clean = _scrollbar_image(thumb_top=300, thumb_bottom=323)
        occluded = clean.copy()
        occluded[260:281, 430:451] = (255, 240, 200)

        class DragBackend:
            def __init__(self) -> None:
                self.drags = 0

            def drag(self, start, end, duration_ms=300):
                self.drags += 1

        backend = DragBackend()
        controller = ScrollbarDragController(
            backend,
            _pack(),
            config=SkillListWheelConfig(
                scrollbar_geometry_retry_delay_seconds=0,
                scrollbar_geometry_max_retries=2,
            ),
            capture_frame=lambda: clean.copy(),
            sleep=lambda _seconds: None,
        )
        controller.current_geometry()
        controller.capture_frame = lambda: occluded.copy()

        with self.assertRaisesRegex(SkillListIntegrityError, "滚动条"):
            controller.step("down")
        self.assertEqual(backend.drags, 0)

    def test_default_scrollbar_step_uses_quarter_thumb_for_dense_overlap(self) -> None:
        image = _scrollbar_image(thumb_top=300, thumb_bottom=323)

        class DragBackend:
            def __init__(self) -> None:
                self.drags: list[tuple[float, float, float, float, int]] = []

            def drag(self, start, end, duration_ms=300):
                self.drags.append((start.x, start.y, end.x, end.y, duration_ms))

        backend = DragBackend()
        controller = ScrollbarDragController(
            backend,
            _pack(),
            config=SkillListWheelConfig(),
            capture_frame=lambda: image.copy(),
            sleep=lambda _seconds: None,
        )

        controller.step("down")

        _sx, start_y, _ex, end_y, _duration = backend.drags[-1]
        self.assertAlmostEqual(start_y, 311 / 561)
        self.assertAlmostEqual(end_y, 317 / 561)
        self.assertEqual(controller.config.scrollbar_step_fraction, 0.25)
        self.assertEqual(controller.config.scrollbar_nudge_fraction, 0.15)

    def test_scrollbar_controller_confirms_top_and_bottom_boundaries(self) -> None:
        mid_image = _scrollbar_image(thumb_top=300, thumb_bottom=323)
        top_observation = _observation(
            None,
            bgr=_scrollbar_image(thumb_top=211, thumb_bottom=234),
        )
        bottom_observation = _observation(
            None,
            bgr=_scrollbar_image(thumb_top=416, thumb_bottom=439),
        )
        middle_observation = _observation(None, bgr=mid_image)

        class Backend:
            def drag(self, start, end, duration_ms=300):
                return None

        controller = ScrollbarDragController(
            Backend(),
            _pack(),
            config=SkillListWheelConfig(),
            capture_frame=lambda: mid_image.copy(),
            sleep=lambda _seconds: None,
        )

        self.assertTrue(controller.at_boundary("up", top_observation))
        self.assertFalse(controller.at_boundary("up", middle_observation))
        self.assertTrue(controller.at_boundary("down", bottom_observation))
        self.assertFalse(controller.at_boundary("down", middle_observation))

    def test_scrollbar_controller_records_normalized_position_and_drags_to_target(self) -> None:
        top_observation = _observation(
            None,
            bgr=_scrollbar_image(thumb_top=211, thumb_bottom=234),
        )
        middle_observation = _observation(
            None,
            bgr=_scrollbar_image(thumb_top=300, thumb_bottom=323),
        )
        state = {"thumb_top": 211, "drags": []}

        def frame() -> np.ndarray:
            return _scrollbar_image(
                thumb_top=state["thumb_top"],
                thumb_bottom=state["thumb_top"] + 23,
            )

        class DragBackend:
            def drag(self, start, end, duration_ms=300):
                start_px = round(start.y * 561)
                end_px = round(end.y * 561)
                delta = end_px - start_px
                actual = max(0, delta - 1) if delta > 0 else min(0, delta + 1)
                state["thumb_top"] = max(
                    210,
                    min(440 - 23, int(state["thumb_top"]) + actual),
                )
                state["drags"].append((start.x, start.y, end.x, end.y, duration_ms))

        controller = ScrollbarDragController(
            DragBackend(),
            _pack(),
            config=SkillListWheelConfig(
                scrollbar_drag_duration_ms=420,
                scrollbar_position_max_attempts=4,
            ),
            capture_frame=frame,
            sleep=lambda _seconds: None,
        )

        self.assertEqual(controller.scroll_position(top_observation), 0.0)
        middle_position = controller.scroll_position(middle_observation)
        self.assertIsNotNone(middle_position)
        assert middle_position is not None
        self.assertGreater(middle_position, 0.4)
        self.assertLess(middle_position, 0.45)

        self.assertTrue(controller.drag_to_position(middle_position))
        final_center = int(state["thumb_top"]) + 23 // 2
        self.assertLessEqual(abs(final_center - 311), 2)
        _sx, start_y, _ex, _end_y, duration_ms = state["drags"][0]
        self.assertAlmostEqual(start_y, 222 / 561)
        self.assertEqual(duration_ms, 420)
        drag_count = len(state["drags"])
        self.assertFalse(controller.drag_to_position(middle_position))
        self.assertEqual(len(state["drags"]), drag_count)

    def test_scrollbar_controller_fails_closed_when_scrollbar_is_missing(self) -> None:
        class Backend:
            def drag(self, start, end, duration_ms=300):
                return None

        controller = ScrollbarDragController(
            Backend(),
            _pack(),
            config=SkillListWheelConfig(),
            capture_frame=lambda: np.full((562, 1000, 3), 255, dtype=np.uint8),
            sleep=lambda _seconds: None,
        )

        with self.assertRaisesRegex(SkillListIntegrityError, "滚动条"):
            controller.step("down")

    def test_scanner_rejects_no_movement_when_scrollbar_is_not_at_bottom(self) -> None:
        names = ["技能A", "技能B", "技能C", "技能D"]
        image = _scrollbar_image()
        initial = _observation(_page_lines(names), bgr=image)

        class NoopBoundaryController:
            strategy = "scrollbar_drag"

            def __init__(self) -> None:
                self.step_count = 0
                self.nudge_count = 0

            def step(self, direction: str) -> None:
                self.step_count += 1

            def nudge(self, direction: str) -> None:
                self.nudge_count += 1

            def at_boundary(self, direction: str, _observation) -> bool:
                return direction == "up"

        list_crop = lambda observation: observation.bgr[
            round(0.36 * 562) : round(0.75 * 562),
            round(0.18 * 1000) : round(0.46 * 1000),
        ]
        session = SkillListScanSession(
            layout=DEFAULT_ALARM_SKILL_LAYOUT,
            identity_resolver=SkillIdentityResolver(
                skill_ids_by_name={name: f"id_{index}" for index, name in enumerate(names)}
            ),
            dynamic_state_resolver=SkillDynamicStateResolver(),
        )
        config = SkillListWheelConfig(still_poll_seconds=0, max_still_polls=4)
        stillness = ListStillnessWaiter(
            lambda: _observation(None, bgr=image.copy()),
            list_crop,
            config=config,
            sleep=lambda _seconds: None,
        )
        scanner = SkillListWheelScanner(
            session,
            NoopBoundaryController(),
            stillness,
            lambda still: _observation(_page_lines(names), bgr=still.bgr),
            list_crop,
            config=config,
        )

        with self.assertRaisesRegex(SkillListIntegrityError, "未确认到达底部"):
            scanner.scan(initial_observation=initial)


if __name__ == "__main__":
    unittest.main()
