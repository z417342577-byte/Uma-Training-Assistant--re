from __future__ import annotations

import unittest

import numpy as np

from uma_assistant.devices.base import CapturedViewport
from uma_assistant.recognition.windows_ocr import OcrLine, OcrResult, OcrWord
from uma_assistant.workflows.task_dynamic_readers import (
    AwakeningSelectionReader,
    FactorSelectionReader,
    RegainedFactorReader,
)
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


def _line(text: str, x: float, y: float, width: float, height: float) -> OcrLine:
    return OcrLine(text, [OcrWord(text, x, y, width, height)])


def _observation(lines: list[OcrLine], *, bgr: np.ndarray | None = None, text: str = "") -> TaskScreenObservation:
    height, width = (bgr.shape[0], bgr.shape[1]) if bgr is not None else (600, 1000)
    image = bgr if bgr is not None else np.full((height, width, 3), 240, dtype=np.uint8)
    return TaskScreenObservation(
        captured=CapturedViewport(width, height, width * 4, "BGRA", bytes(width * height * 4)),
        bgr=image,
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


def _circle(image: np.ndarray, cx: float, cy: float, color_bgr: tuple[int, int, int], radius: float = 0.012) -> None:
    height, width = image.shape[:2]
    yy, xx = np.indices((height, width))
    mask = ((xx / width - cx) ** 2 + (yy / height - cy) ** 2) <= radius**2
    image[mask] = color_bgr


class DynamicReaderTests(unittest.TestCase):
    def test_awakening_reader_returns_each_no_evolution_group_with_unique_keys(self) -> None:
        image = np.full((600, 1000, 3), (242, 242, 242), dtype=np.uint8)
        _circle(image, 0.157, 0.299, (35, 190, 75))
        _circle(image, 0.157, 0.711, (190, 190, 195))
        observation = _observation(
            [
                _line("進化しない", 180, 173, 90, 14),
                _line("進化しない", 180, 420, 90, 14),
            ],
            bgr=image,
        )

        snapshot = AwakeningSelectionReader().read(observation)

        negatives = [item for item in snapshot.options if item.is_negative]
        self.assertEqual(len(negatives), 2)
        self.assertNotEqual(negatives[0].key, negatives[1].key)
        self.assertEqual(negatives[0].state, "selected")
        self.assertEqual(negatives[1].state, "enabled")
        self.assertIn(negatives[0].key, snapshot.click_points)
        self.assertIn(negatives[1].key, snapshot.click_points)

    def test_awakening_reader_reads_option_title_and_selected_radio(self) -> None:
        image = np.full((600, 1000, 3), (242, 242, 242), dtype=np.uint8)
        _circle(image, 0.157, 0.376, (35, 190, 75))
        observation = _observation(
            [
                _line("暗い夜道もお任せを！", 230, 190, 190, 12),
                _line("説明の本文", 235, 225, 180, 8),
                _line("進化しない", 180, 292, 80, 11),
            ],
            bgr=image,
        )

        snapshot = AwakeningSelectionReader().read(observation)

        self.assertEqual(len(snapshot.options), 1)
        self.assertEqual(snapshot.options[0].state, "selected")
        self.assertIn("暗い夜道", snapshot.options[0].label)
        self.assertIn(snapshot.options[0].key, snapshot.click_points)

    def test_awakening_reader_supports_scenario_evolution_checkbox_layout(self) -> None:
        image = np.full((600, 1000, 3), (240, 240, 240), dtype=np.uint8)
        checkbox_y = 196 / 600 - 0.036
        _circle(image, 0.157, checkbox_y, (35, 190, 75))
        observation = _observation(
            [
                _line("シナリオスキル進化選択", 210, 20, 220, 14),
                _line("バリカタ、一丁上がり！", 238, 190, 220, 12),
                _line("これ以上選択できません", 200, 500, 260, 12),
            ],
            bgr=image,
            text="シナリオスキル進化選択",
        )

        snapshot = AwakeningSelectionReader().read(observation)

        self.assertEqual(snapshot.context, "scenario")
        self.assertEqual(len(snapshot.options), 1)
        self.assertEqual(snapshot.options[0].state, "selected")
        point = snapshot.click_points[snapshot.options[0].key]
        self.assertAlmostEqual(point[0], 0.157)
        self.assertAlmostEqual(point[1], checkbox_y)

    def test_factor_reader_reads_enabled_disabled_and_selected_radios(self) -> None:
        image = np.full((600, 1000, 3), (140, 140, 140), dtype=np.uint8)
        _circle(image, 0.158, 0.194, (215, 215, 220))
        _circle(image, 0.285, 0.443, (135, 135, 140))
        _circle(image, 0.285, 0.677, (35, 190, 75))
        _circle(image, 0.158, 0.350, (210, 210, 215))
        observation = _observation(
            [
                _line("〇 スピード", 179, 110, 80, 14),
                _line("0 ダート", 306, 255, 70, 14),
                _line("0 先行", 306, 400, 70, 14),
            ],
            bgr=image,
        )

        options = {item.factor_id: item for item in FactorSelectionReader().read(observation)}

        self.assertTrue(options["blue_speed"].selectable)
        self.assertTrue(options["blue_wisdom"].selectable)
        self.assertFalse(options["pink_dirt"].selectable)
        self.assertTrue(options["pink_senko"].selectable)
        self.assertTrue(options["pink_senko"].selected)
        self.assertFalse(options["pink_short"].selectable)

    def test_regained_factor_reader_parses_color_stars_and_mapping(self) -> None:
        image = np.full((600, 1000, 3), (205, 205, 205), dtype=np.uint8)
        image[103:145, 245:330] = (230, 165, 75)
        image[155:197, 245:330] = (190, 105, 235)
        image[207:249, 245:330] = (80, 190, 95)
        for x in (376, 394):
            _circle(image, x / 1000, 112 / 600, (35, 160, 235), radius=0.008)
        observation = _observation(
            [
                _line("再獲得因子6", 240, 70, 150, 16),
                _line("0 スピード", 150, 105, 120, 14),
                _line("0 先行指定", 150, 155, 130, 14),
                _line("Joy to the World", 150, 208, 170, 14),
                _line("因子確定", 260, 540, 80, 16),
            ],
            bgr=image,
        )

        snapshot = RegainedFactorReader(
            factor_ids_by_name={"スピード": "blue_speed", "Joy to the World": "skill_joy"}
        ).read(observation)

        self.assertEqual(snapshot.mode, "selection")
        self.assertEqual(snapshot.candidate_id, "regained_6")
        by_name = {item.name: item for item in snapshot.factors}
        self.assertEqual(by_name["スピード"].factor_id, "blue_speed")
        self.assertEqual(by_name["スピード"].factor_type.value, "blue")
        self.assertEqual(by_name["先行"].factor_type.value, "pink")
        self.assertEqual(by_name["JoytotheWorld"].factor_type.value, "green")
        self.assertNotIn("因子確定", by_name)

    def test_regained_factor_entry_page_is_not_parsed_as_factor_rows(self) -> None:
        observation = _observation(
            [_line("獲得する因子を選択してください", 220, 260, 360, 18)],
            text="獲得する因子を選択してください",
        )

        snapshot = RegainedFactorReader().read(observation)

        self.assertEqual(snapshot.mode, "entry")
        self.assertEqual(snapshot.factors, ())

    def test_regained_factor_reader_treats_original_group_as_selectable(self) -> None:
        observation = _observation(
            [
                _line("元因子", 240, 70, 100, 16),
                _line("0 スピード", 150, 105, 120, 14),
                _line("Joy to the World", 150, 155, 170, 14),
            ],
            text="因子選択 元因子 獲得する因子を選択してください",
        )

        snapshot = RegainedFactorReader(
            factor_ids_by_name={"スピード": "blue_speed", "Joy to the World": "skill_joy"}
        ).read(observation)

        self.assertEqual(snapshot.mode, "selection")
        self.assertEqual(snapshot.candidate_id, "original")
        self.assertEqual(
            [item.factor_id for item in snapshot.factors],
            ["blue_speed", "skill_joy"],
        )

    def test_skill_reader_exposes_row_click_points_for_batch_selection(self) -> None:
        observation = _observation(
            [
                _line("説明省略ON", 155, 455, 90, 12),
                _line("現在のスキルPt 792", 260, 190, 120, 12),
                _line("攻めの姿勢", 200, 260, 100, 12),
                _line("ヒントLv5", 390, 258, 60, 10),
                _line("180", 390, 276, 30, 12),
            ],
            text="説明省略ON",
        )

        from uma_assistant.workflows.alarm_skill_reader import AlarmSkillCompactReader

        snapshot = AlarmSkillCompactReader(skill_ids_by_name={"攻めの姿勢": "skill_attack"}).read(
            observation
        )

        self.assertEqual(snapshot.offer_rows[0].offer.skill_id, "skill_attack")
        self.assertAlmostEqual(snapshot.offer_rows[0].click_point[0], 0.25)
        self.assertAlmostEqual(snapshot.offer_rows[0].click_point[1], 266 / 600)


if __name__ == "__main__":
    unittest.main()
