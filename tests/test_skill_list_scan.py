from __future__ import annotations

import unittest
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
    SkillListStitcher,
    SkillListWheelConfig,
    SkillListWheelScanner,
    WheelController,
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

    def test_new_skill_before_known_tail_fails_closed(self) -> None:
        with self.assertRaises(SkillListIntegrityError):
            self.stitcher.stitch(
                self.catalog,
                _page(1, [("B", 100), ("E", 200), ("C", 300), ("D", 400)]),
                direction="down",
            )

    def test_wrong_scroll_direction_fails_closed(self) -> None:
        with self.assertRaises(SkillListIntegrityError):
            self.stitcher.stitch(
                self.catalog,
                _page(1, [("B", 300), ("C", 400), ("D", 500), ("E", 600)]),
                direction="down",
            )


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


if __name__ == "__main__":
    unittest.main()
