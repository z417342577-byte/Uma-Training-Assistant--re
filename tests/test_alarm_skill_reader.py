from __future__ import annotations

import unittest

import numpy as np

from uma_assistant.devices.base import CapturedViewport
from uma_assistant.recognition.windows_ocr import OcrLine, OcrResult, OcrWord
from uma_assistant.workflows.alarm_skill_reader import (
    AlarmSkillCompactReader,
    AlarmSkillPageSnapshot,
    AlarmSkillSelectionPage,
)
from uma_assistant.workflows.page_contracts import DescriptionOmissionState, PageKind
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


def _line(text: str, x: float, y: float, width: float, height: float = 14) -> OcrLine:
    return OcrLine(
        text,
        [OcrWord(text, x, y, width, height)],
    )


def _observation(
    lines: list[OcrLine],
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
        ocr=OcrResult("ja", width, height, lines),
        ocr_text="",
        ocr_page_hint="",
        ocr_error="",
        visual=None,
        anchor_hit=None,
        retained_image=False,
        duration_ms=0,
    )


class AlarmSkillCompactReaderTests(unittest.TestCase):
    def test_reads_off_state_and_keeps_off_layout_out_of_compact_parser(self) -> None:
        observation = _observation(
            [
                _line("792", 380, 180, 35),
                _line("説明省略OFF", 155, 430, 90),
                _line("攻めの姿勢", 200, 225, 100),
            ]
        )

        snapshot = AlarmSkillCompactReader().read(observation)

        self.assertEqual(snapshot.description_omission, DescriptionOmissionState.OFF)
        self.assertEqual(snapshot.skill_points, 792)
        self.assertEqual(snapshot.offers, ())

    def test_reads_on_state_from_green_toggle_when_ocr_label_is_mangled(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        image[420:450, 145:210] = (30, 205, 120)
        observation = _observation(
            [_line("説明省笋-丿", 160, 430, 90)],
            bgr=image,
        )

        snapshot = AlarmSkillCompactReader().read(observation)

        self.assertEqual(snapshot.description_omission, DescriptionOmissionState.ON)

    def test_green_active_control_takes_priority_over_ocr_off_label(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        image[420:450, 145:210] = (30, 205, 120)
        observation = _observation(
            [_line("説明省略OFF", 160, 430, 90)],
            bgr=image,
        )

        snapshot = AlarmSkillCompactReader().read(observation)

        self.assertEqual(snapshot.description_omission, DescriptionOmissionState.ON)

    def test_neutral_toggle_baseline_reads_off_without_ocr_label(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        image[415:452, 125:225] = (230, 230, 230)
        observation = _observation([], bgr=image)

        snapshot = AlarmSkillCompactReader().read(observation)

        self.assertEqual(snapshot.description_omission, DescriptionOmissionState.OFF)
        self.assertEqual(snapshot.offers, ())

    def test_ocr_on_state_overrides_neutral_baseline_when_theme_is_not_green(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        image[415:452, 125:225] = (230, 230, 230)
        observation = _observation(
            [_line("説明省略ON", 160, 430, 90)],
            bgr=image,
        )

        snapshot = AlarmSkillCompactReader().read(observation)

        self.assertEqual(snapshot.description_omission, DescriptionOmissionState.ON)

    def test_parses_name_price_hint_and_owned_state_from_compact_list(self) -> None:
        observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("792", 380, 180, 35),
                _line("説明省略ON", 155, 430, 90),
                _line("攻めの姿勢", 200, 225, 100),
                _line("ヒントLv最大", 380, 218, 90),
                _line("獲得済", 380, 238, 55),
                _line("探求心", 200, 275, 60),
                _line("ヒントLv4", 380, 267, 75),
                _line("78", 390, 287, 25),
                _line("品行方正", 200, 326, 80),
                _line("ヒントLv最大", 380, 319, 90),
                _line("獲得済", 380, 339, 55),
                _line("飛躍の予感", 200, 377, 105),
                _line("ヒントLv4", 380, 369, 75),
                _line("117", 390, 388, 35),
            ]
        )
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={
                "攻めの姿勢": "skill_attack",
                "探求心": "skill_search",
                "品行方正": "skill_honesty",
                "飛躍の予感": "skill_jump",
            }
        )

        snapshot = reader.read(observation)

        self.assertEqual(snapshot.description_omission, DescriptionOmissionState.ON)
        self.assertEqual(snapshot.skill_points, 792)
        by_name = {offer.name: offer for offer in snapshot.offers}
        self.assertEqual(set(by_name), {"攻めの姿勢", "探求心", "品行方正", "飛躍の予感"})
        self.assertEqual(by_name["攻めの姿勢"].skill_id, "skill_attack")
        self.assertEqual(by_name["攻めの姿勢"].hint_level, 5)
        self.assertTrue(by_name["攻めの姿勢"].owned)
        self.assertFalse(by_name["攻めの姿勢"].available)
        self.assertEqual(by_name["探求心"].skill_id, "skill_search")
        self.assertEqual(by_name["探求心"].hint_level, 4)
        self.assertEqual(by_name["探求心"].price, 78)
        self.assertTrue(by_name["探求心"].available)
        self.assertFalse(by_name["探求心"].owned)
        self.assertEqual(by_name["飛躍の予感"].price, 117)

    def test_unknown_toggle_state_does_not_guess(self) -> None:
        observation = _observation([_line("???", 160, 430, 40)])

        snapshot = AlarmSkillCompactReader().read(observation)

        self.assertEqual(snapshot.description_omission, DescriptionOmissionState.UNKNOWN)
        self.assertEqual(snapshot.offers, ())


class AlarmSkillSelectionPageTests(unittest.TestCase):
    def test_enable_description_omission_checks_viewport_clicks_and_refreshes(self) -> None:
        actions: list[str] = []
        off = _observation([_line("説明省略OFF", 155, 430, 90)])
        on = _observation([
            _line("説明省略ON", 155, 430, 90),
            _line("探求心", 200, 275, 60),
            _line("ヒントLv4", 380, 267, 75),
            _line("78", 390, 287, 25),
        ])

        class Reader:
            def read(self, observation):
                state = (
                    DescriptionOmissionState.ON
                    if any("ON" in line.text for line in observation.ocr.lines)
                    else DescriptionOmissionState.OFF
                )
                return AlarmSkillPageSnapshot(state, 792, ())

        class Observer:
            def before_action(self, *, observed_layout_key=None):
                actions.append("before_action")

        class RefreshedPage:
            page_kind = PageKind.SKILL_SELECTION
            description_omission = DescriptionOmissionState.ON

        refreshed = RefreshedPage()
        reader = Reader()
        page = AlarmSkillSelectionPage(
            off,
            reader=reader,
            observer=Observer(),
            click_description_toggle=lambda: actions.append("click_toggle"),
            refresh_stable_page=lambda: actions.append("refresh_stable") or refreshed,
            acquire_skills=lambda _ids: (_ for _ in ()).throw(AssertionError),
            leave_skill_page=lambda: (_ for _ in ()).throw(AssertionError),
        )

        result = page.enable_description_omission()

        self.assertIs(result, refreshed)
        self.assertEqual(
            actions,
            ["before_action", "click_toggle", "refresh_stable"],
        )
        self.assertEqual(page.description_omission, DescriptionOmissionState.OFF)

    def test_viewport_failure_stops_before_description_toggle_click(self) -> None:
        actions: list[str] = []
        off = _observation([_line("説明省略OFF", 155, 430, 90)])

        class Reader:
            def read(self, _observation):
                return AlarmSkillPageSnapshot(DescriptionOmissionState.OFF, 792, ())

        class FailingObserver:
            def before_action(self, *, observed_layout_key=None):
                actions.append("before_action_failed")
                raise RuntimeError("viewport changed")

        page = AlarmSkillSelectionPage(
            off,
            reader=Reader(),
            observer=FailingObserver(),
            click_description_toggle=lambda: actions.append("click_toggle"),
            refresh_stable_page=lambda: (_ for _ in ()).throw(AssertionError),
            acquire_skills=lambda _ids: (_ for _ in ()).throw(AssertionError),
            leave_skill_page=lambda: (_ for _ in ()).throw(AssertionError),
        )

        with self.assertRaisesRegex(RuntimeError, "viewport changed"):
            page.enable_description_omission()

        self.assertEqual(actions, ["before_action_failed"])


if __name__ == "__main__":
    unittest.main()
