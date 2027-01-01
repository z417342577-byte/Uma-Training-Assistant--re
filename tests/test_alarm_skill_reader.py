from __future__ import annotations

import shutil
import unittest
import uuid
from pathlib import Path

import numpy as np

from uma_assistant.devices.base import CapturedViewport
from uma_assistant.recognition.skill_refiner import SkillRefinementResult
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


class _FocusedOcrEngine:
    def __init__(
        self,
        lines: list[str] | None = None,
        *,
        scale_lines: dict[float, list[str]] | None = None,
        mask_lines: list[str] | None = None,
    ) -> None:
        self.lines = list(lines or [])
        self.scale_lines = {
            round(float(key), 3): list(value)
            for key, value in (scale_lines or {}).items()
        }
        self.mask_lines = mask_lines
        self.calls: list[dict[str, object]] = []

    def recognize(self, image_path, *, language: str = "ja", crop=None, scale: float = 1.0):
        path = Path(image_path)
        self.calls.append(
            {
                "path": path,
                "exists": path.is_file(),
                "language": language,
                "crop": crop,
                "scale": scale,
                "mask": crop is None,
            }
        )
        if crop is None:
            texts = self.mask_lines if self.mask_lines is not None else self.lines
        elif self.scale_lines:
            texts = self.scale_lines.get(round(float(scale), 3), [])
        else:
            texts = self.lines
        crop_width = int(crop[2]) if crop else 1000
        crop_height = int(crop[3]) if crop else 562
        width = max(1, round(crop_width * scale))
        height = max(1, round(crop_height * scale))
        return OcrResult(
            language,
            width,
            height,
            [OcrLine(text, [OcrWord(text, 0.0, 0.0, float(width), float(height))]) for text in texts],
        )


class _FakeNameRefiner:
    def __init__(self, candidates: list[str], *, symbol: str = "none") -> None:
        self.candidates = tuple(candidates)
        self.symbol = symbol
        self.calls: list[object] = []

    def refine(self, request):
        self.calls.append(request)
        return SkillRefinementResult(
            status="ok",
            candidates=self.candidates,
            raw_text=self.candidates[0] if self.candidates else "",
            body_text=self.candidates[0][:-1] if self.candidates else "",
            symbol=self.symbol,
            symbol_confidence=0.99,
            text_confidence=0.98,
            model_version="test-model",
            elapsed_ms=1.0,
        )


class AlarmSkillCompactReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.work_dir = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, self.work_dir, ignore_errors=True)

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

    def test_double_circle_and_single_circle_map_to_distinct_skills(self) -> None:
        observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("792", 380, 180, 35),
                _line("説明省略ON", 155, 430, 90),
                _line("冬ウマ娘◎", 200, 225, 100),
                _line("ヒントLv最大", 380, 218, 90),
                _line("110", 390, 238, 35),
                _line("冬ウマ娘○", 200, 275, 100),
                _line("ヒントLv4", 380, 267, 75),
                _line("78", 390, 287, 25),
            ]
        )
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={
                "冬ウマ娘◎": "skill_200201",
                "冬ウマ娘○": "skill_200202",
            }
        )

        snapshot = reader.read(observation)

        by_name = {offer.name: offer.skill_id for offer in snapshot.offers}
        self.assertEqual(by_name["冬ウマ娘◎"], "skill_200201")
        self.assertEqual(by_name["冬ウマ娘○"], "skill_200202")

    def test_double_circle_completion_requires_acquired_marker(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        image[280:307, 403:428] = (45, 200, 130)
        observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("89", 380, 180, 35),
                _line("説明省略ON", 155, 430, 90),
                _line("秋ウマ娘◎", 200, 275, 100),
                _line("ヒントLv最大", 380, 267, 90),
                _line("66", 390, 287, 25),
                _line("冬ウマ娘◎", 200, 330, 100),
                _line("ヒントLv最大", 380, 322, 90),
                _line("獲得済", 380, 340, 55),
            ],
            bgr=image,
        )
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={
                "秋ウマ娘◎": "skill_200191",
                "冬ウマ娘◎": "skill_200201",
            }
        )

        snapshot = reader.read(observation)

        by_name = {row.offer.name: row for row in snapshot.offer_rows}
        autumn = by_name["秋ウマ娘◎"]
        winter = by_name["冬ウマ娘◎"]
        self.assertFalse(autumn.offer.owned)
        self.assertTrue(autumn.offer.available)
        self.assertTrue(autumn.select_enabled)
        self.assertEqual(autumn.offer.price, 66)
        self.assertTrue(winter.offer.owned)
        self.assertFalse(winter.offer.available)
        self.assertFalse(winter.select_enabled)

    def test_refiner_recovers_winter_from_kaku_confusion(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        image[335:362, 403:428] = (45, 200, 130)
        observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("89", 380, 180, 35),
                _line("説明省略ON", 155, 430, 90),
                _line("各ウマ始◎", 200, 330, 110),
                _line("ヒントLv最大", 380, 322, 90),
                _line("66", 390, 342, 25),
            ],
            bgr=image,
        )
        engine = _FocusedOcrEngine(["各ウマ娘◎"])
        refiner = _FakeNameRefiner(["冬ウマ娘◎"], symbol="◎")
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={
                "冬ウマ娘◎": "skill_200201",
                "夏ウマ娘◎": "skill_200181",
                "秋ウマ娘◎": "skill_200191",
            },
            ocr_engine=engine,
            ocr_work_dir=self.work_dir,
            name_refiner=refiner,
        )

        snapshot = reader.read(observation)

        self.assertEqual(snapshot.offers[0].skill_id, "skill_200201")
        self.assertEqual(snapshot.offers[0].name, "冬ウマ娘◎")
        self.assertEqual(snapshot.offers[0].price, 66)
        self.assertEqual(len(refiner.calls), 1)
        self.assertEqual(engine.calls, [])

    def test_refiner_uses_canonical_catalog_display_name(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        image[280:307, 403:428] = (45, 200, 130)
        observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("89", 380, 180, 35),
                _line("説明省略ON", 155, 430, 90),
                _line("レースの真?・力", 200, 275, 130),
                _line("ヒントLv最大", 380, 267, 90),
                _line("108", 390, 287, 25),
            ],
            bgr=image,
        )
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={"レースの真髄・力": "skill_210111"},
            name_refiner=_FakeNameRefiner(["レースの真髄・カ"]),
        )

        snapshot = reader.read(observation)

        self.assertEqual(snapshot.offers[0].skill_id, "skill_210111")
        self.assertEqual(snapshot.offers[0].name, "レースの真髄・力")

    def test_refiner_does_not_map_kaku_uma_to_winter(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        image[280:307, 403:428] = (45, 200, 130)
        observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("89", 380, 180, 35),
                _line("説明省略ON", 155, 430, 90),
                _line("各ウマ娘○", 200, 275, 110),
                _line("ヒントLv最大", 380, 267, 90),
                _line("108", 390, 287, 25),
            ],
            bgr=image,
        )
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={
                "冬ウマ娘○": "skill_200202",
                "夏ウマ娘○": "skill_200182",
                "秋ウマ娘○": "skill_200192",
            },
            name_refiner=_FakeNameRefiner(["各ウマ娘○"]),
        )

        snapshot = reader.read(observation)

        self.assertNotIn(
            snapshot.offers[0].skill_id,
            {"skill_200202", "skill_200182", "skill_200192"},
        )

    def test_strict_name_match_rejects_fuzzy_ocr_variants(self) -> None:
        observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("792", 380, 180, 35),
                _line("説明省略ON", 155, 430, 90),
                _line("破方の評び声", 200, 275, 100),
                _line("ヒントLv3", 380, 267, 75),
                _line("140", 390, 287, 25),
            ]
        )
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={
                "彼方の呼び声": "skill_210402",
                "破竹の筋肉": "skill_407051",
                "破竹の勢い": "skill_202111",
            }
        )

        snapshot = reader.read(observation)

        self.assertEqual(snapshot.offers[0].skill_id, "破方の評び声")
        self.assertEqual(snapshot.offers[0].price, 140)

    def test_relaxed_fuzzy_match_rejects_ambiguous_candidates(self) -> None:
        observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("792", 380, 180, 35),
                _line("説明省略ON", 155, 430, 90),
                _line("ABCX", 200, 275, 60),
                _line("ヒントLv3", 380, 267, 75),
                _line("140", 390, 287, 25),
            ]
        )
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={
                "ABCD": "skill_a",
                "ABCY": "skill_b",
            }
        )

        snapshot = reader.read(observation)

        self.assertEqual(snapshot.offers[0].skill_id, "abcx")

    def test_target_scoped_fallback_recovers_configured_ocr_failures(self) -> None:
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={
                "阿吽の呼吸": "skill_204322",
                "憂いなし": "skill_204412",
                "迷いなし": "skill_other",
            }
        )

        self.assertEqual(
            reader._resolve_skill_id("国吽の評吸"),
            "国吽の評吸",
        )
        self.assertEqual(
            reader._resolve_skill_id("長いなし"),
            "長いなし",
        )

        reader.set_target_skill_ids(["skill_204322", "skill_204412"])

        self.assertEqual(
            reader._resolve_skill_id("国吽の評吸"),
            "国吽の評吸",
        )
        self.assertEqual(
            reader._resolve_skill_id("長いなし"),
            "長いなし",
        )

    def test_target_scoped_fallback_rejects_ambiguous_target_names(self) -> None:
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={
                "憂いなし": "skill_a",
                "迷いなし": "skill_b",
            }
        )
        reader.set_target_skill_ids(["skill_a", "skill_b"])

        self.assertEqual(
            reader._resolve_skill_id("いなし"),
            "いなし",
        )

    def test_skill_name_normalization_folds_katakana_ka_to_chikara(self) -> None:
        observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("792", 380, 180, 35),
                _line("説明省略ON", 155, 430, 90),
                _line("レースの真髄・カ", 190, 275, 150),
                _line("ヒントLv3", 380, 267, 75),
                _line("180", 390, 287, 25),
            ]
        )
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={
                "レースの真髄・力": "skill_210111",
                "レースの真髄・体": "skill_210101",
                "レースの真髄・賢": "skill_210131",
            }
        )

        snapshot = reader.read(observation)

        self.assertEqual(snapshot.offers[0].skill_id, "skill_210111")

    def test_strict_name_match_does_not_use_unique_target_or_fuzzy_fallback(self) -> None:
        observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("792", 380, 180, 35),
                _line("説明省略ON", 155, 430, 90),
                _line("岡吽の評吸", 200, 275, 110),
                _line("ヒントLv3", 380, 267, 75),
                _line("108", 390, 287, 25),
            ]
        )
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={
                "阿吽の呼吸": "skill_204322",
                "奥の手": "skill_204552",
                "後の先": "skill_203371",
            }
        )

        snapshot = reader.read(observation)

        self.assertEqual(snapshot.offers[0].skill_id, "岡吽の評吸")

    def test_refiner_resolves_ambiguous_truncated_name(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        image[280:307, 403:428] = (45, 200, 130)
        observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("792", 380, 180, 35),
                _line("説明省略ON", 155, 430, 90),
                _line("ためらい", 200, 275, 80),
                _line("ヒントLv3", 380, 267, 75),
                _line("78", 390, 287, 25),
            ],
            bgr=image,
        )
        engine = _FocusedOcrEngine(["先行ためらい"])
        refiner = _FakeNameRefiner(["先行ためらい"])
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={
                "先行ためらい": "skill_200881",
                "差しためらい": "skill_200911",
            },
            ocr_engine=engine,
            ocr_work_dir=self.work_dir,
            name_refiner=refiner,
        )

        snapshot = reader.read(observation)

        self.assertEqual(snapshot.offers[0].skill_id, "skill_200881")
        self.assertEqual(snapshot.offers[0].name, "先行ためらい")
        self.assertEqual(len(refiner.calls), 1)
        self.assertEqual(engine.calls, [])

    def test_focused_ocr_recovers_skill_points_when_full_ocr_drops_digits(self) -> None:
        observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("説明省略ON", 155, 430, 90),
                _line("探求心", 200, 275, 60),
                _line("ヒントLv4", 380, 267, 75),
                _line("78", 390, 287, 25),
            ]
        )
        engine = _FocusedOcrEngine(["1 55 7"])
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={"探求心": "skill_search"},
            ocr_engine=engine,
            ocr_work_dir=self.work_dir,
        )

        snapshot = reader.read(observation)

        self.assertEqual(snapshot.description_omission, DescriptionOmissionState.ON)
        self.assertEqual(snapshot.skill_points, 1557)
        self.assertEqual([offer.skill_id for offer in snapshot.offers], ["skill_search"])
        self.assertEqual(len(engine.calls), 1)
        call = engine.calls[0]
        self.assertTrue(call["exists"])
        self.assertEqual(call["language"], "ja")
        self.assertEqual(call["crop"], (335, 169, 115, 34))
        self.assertAlmostEqual(float(call["scale"]), 3.0)
        self.assertEqual(list(self.work_dir.iterdir()), [])

    def test_focused_ocr_without_digits_keeps_points_missing_and_caches_attempt(self) -> None:
        observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("説明省略ON", 155, 430, 90),
                _line("探求心", 200, 275, 60),
                _line("ヒントLv4", 380, 267, 75),
                _line("78", 390, 287, 25),
            ]
        )
        engine = _FocusedOcrEngine(["スキルPt"])
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={"探求心": "skill_search"},
            ocr_engine=engine,
            ocr_work_dir=self.work_dir,
        )

        first = reader.read(observation)
        second = reader.read(observation)

        self.assertIsNone(first.skill_points)
        self.assertIsNone(second.skill_points)
        self.assertEqual([offer.skill_id for offer in first.offers], ["skill_search"])
        self.assertEqual([call["scale"] for call in engine.calls], [3.0, 4.0])
        self.assertEqual(list(self.work_dir.iterdir()), [])

    def test_focused_ocr_tries_next_scale_when_first_scale_misses_three_digits(self) -> None:
        observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("説明省略ON", 155, 430, 90),
            ]
        )
        engine = _FocusedOcrEngine(
            scale_lines={3.0: [], 4.0: ["126"]},
        )
        reader = AlarmSkillCompactReader(
            ocr_engine=engine,
            ocr_work_dir=self.work_dir,
        )

        snapshot = reader.read(observation)

        self.assertEqual(snapshot.skill_points, 126)
        self.assertEqual([call["scale"] for call in engine.calls], [3.0, 4.0])
        self.assertEqual(list(self.work_dir.iterdir()), [])

    def test_focused_ocr_falls_back_to_orange_mask_for_washed_out_frame(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        image[180:196, 365:415] = (28, 145, 255)
        observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("説明省略ON", 155, 430, 90),
            ],
            bgr=image,
        )
        engine = _FocusedOcrEngine(
            scale_lines={3.0: [], 4.0: []},
            mask_lines=["126"],
        )
        events: list[tuple[str, str, dict]] = []

        class EventLog:
            def write(self, kind: str, message: str, **details) -> None:
                events.append((kind, message, details))

        reader = AlarmSkillCompactReader(
            ocr_engine=engine,
            ocr_work_dir=self.work_dir,
            event_log=EventLog(),
        )

        snapshot = reader.read(observation)

        self.assertEqual(snapshot.skill_points, 126)
        self.assertEqual(len(engine.calls), 3)
        self.assertIsNone(engine.calls[-1]["crop"])
        self.assertTrue(engine.calls[-1]["mask"])
        success_events = [item for item in events if item[2].get("success")]
        self.assertTrue(success_events)
        self.assertTrue(success_events[-1][2]["mask_used"])
        self.assertEqual(list(self.work_dir.iterdir()), [])

    def test_row_exposes_plus_button_state_and_decide_button_state(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        image[280:307, 403:428] = (45, 200, 130)
        image[452:486, 240:345] = (45, 200, 130)
        observation = _observation(
            [
                _line("説明省略ON", 155, 430, 90),
                _line("探求心", 200, 275, 60),
                _line("ヒントLv4", 380, 267, 75),
                _line("78", 390, 287, 25),
                _line("品行方正", 200, 326, 80),
                _line("ヒントLv4", 380, 319, 75),
                _line("95", 390, 338, 25),
            ],
            bgr=image,
        )

        snapshot = AlarmSkillCompactReader().read(observation)

        self.assertTrue(snapshot.decide_enabled)
        by_name = {row.offer.name: row for row in snapshot.offer_rows}
        active = by_name["探求心"]
        self.assertAlmostEqual(active.select_point[0], 0.4155)
        self.assertAlmostEqual(active.select_point[1], 282 / 562 + 0.0195)
        self.assertTrue(active.select_enabled)
        self.assertFalse(by_name["品行方正"].select_enabled)

    def test_row_price_fallback_resolves_ocr_name_variants(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        image[280:307, 403:428] = (45, 200, 130)
        observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("792", 380, 180, 35),
                _line("説明省略ON", 155, 430, 90),
                _line("東京レ-ス場〇", 200, 275, 120),
                _line("ヒントLv1", 380, 267, 75),
            ],
            bgr=image,
        )
        engine = _FocusedOcrEngine(["81 朝"])
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={"東京レース場○": "skill_200032"},
            ocr_engine=engine,
            ocr_work_dir=self.work_dir,
        )

        snapshot = reader.read(observation)

        self.assertEqual(len(snapshot.offers), 1)
        offer = snapshot.offers[0]
        self.assertEqual(offer.skill_id, "skill_200032")
        self.assertEqual(offer.name, "東京レ-ス場〇")
        self.assertEqual(offer.hint_level, 1)
        self.assertEqual(offer.price, 81)
        self.assertTrue(offer.available)
        self.assertEqual(len(engine.calls), 1)
        self.assertAlmostEqual(float(engine.calls[0]["scale"]), 3.0)
        self.assertEqual(list(self.work_dir.iterdir()), [])

        second_observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("792", 380, 180, 35),
                _line("説明省略ON", 155, 430, 90),
                _line("東京レ-ス場〇", 200, 275, 120),
                _line("ヒントLv1", 380, 267, 75),
            ],
            bgr=image,
        )
        second_snapshot = reader.read(second_observation)

        self.assertEqual(second_snapshot.offers[0].price, 81)
        self.assertEqual(len(engine.calls), 1)

    def test_implausibly_short_price_triggers_focused_fallback(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        image[280:307, 403:428] = (45, 200, 130)
        observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("1690", 360, 180, 45),
                _line("説明省略ON", 155, 430, 90),
                _line("好戦的", 200, 275, 80),
                _line("ヒントLv4", 380, 267, 75),
                _line("1", 390, 287, 25),
            ],
            bgr=image,
        )
        engine = _FocusedOcrEngine(["117"])
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={"好戦的": "skill_203792"},
            ocr_engine=engine,
            ocr_work_dir=self.work_dir,
        )

        snapshot = reader.read(observation)

        self.assertEqual(snapshot.offers[0].price, 117)
        self.assertEqual(snapshot.skill_points, 1690)
        self.assertEqual(len(engine.calls), 1)

    def test_row_price_fallback_is_limited_to_one_ocr_call_per_frame(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        image[280:307, 403:428] = (45, 200, 130)
        image[335:362, 403:428] = (45, 200, 130)
        observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("792", 380, 180, 35),
                _line("説明省略ON", 155, 430, 90),
                _line("東京レース場○", 200, 275, 120),
                _line("ヒントLv1", 380, 267, 75),
                _line("リヨンレース場○", 200, 330, 120),
                _line("ヒントLv1", 380, 322, 75),
            ],
            bgr=image,
        )
        engine = _FocusedOcrEngine(["81"])
        reader = AlarmSkillCompactReader(
            skill_ids_by_name={
                "東京レース場○": "skill_200032",
                "リヨンレース場○": "skill_200042",
            },
            ocr_engine=engine,
            ocr_work_dir=self.work_dir,
        )

        snapshot = reader.read(observation)

        self.assertEqual(len(engine.calls), 1)
        offers = {offer.skill_id: offer for offer in snapshot.offers}
        self.assertEqual(offers["skill_200032"].price, 81)
        self.assertFalse(offers["skill_200042"].available)

    def test_rows_overlapped_by_bottom_toolbar_are_not_exposed_as_selectable(self) -> None:
        image = np.zeros((562, 1000, 3), dtype=np.uint8)
        image[330:355, 403:428] = (45, 200, 130)
        observation = _observation(
            [
                _line("説明省略ON", 155, 430, 90),
                _line("安全技能", 200, 326, 80),
                _line("ヒントLv4", 380, 319, 75),
                _line("78", 390, 338, 25),
                _line("下部技能", 200, 400, 80),
                _line("ヒントLv4", 380, 393, 75),
                _line("65", 390, 412, 25),
            ],
            bgr=image,
        )

        snapshot = AlarmSkillCompactReader().read(observation)

        names = [row.offer.name for row in snapshot.offer_rows]
        self.assertIn("安全技能", names)
        self.assertNotIn("下部技能", names)
        self.assertTrue(all(row.select_point[1] <= 0.742 for row in snapshot.offer_rows))

    def test_focused_ocr_is_not_called_when_full_ocr_already_reads_points(self) -> None:
        observation = _observation(
            [
                _line("現在のスキルPt", 270, 175, 110),
                _line("792", 380, 180, 35),
                _line("説明省略ON", 155, 430, 90),
            ]
        )
        engine = _FocusedOcrEngine(["1557"])
        reader = AlarmSkillCompactReader(
            ocr_engine=engine,
            ocr_work_dir=self.work_dir,
        )

        snapshot = reader.read(observation)

        self.assertEqual(snapshot.skill_points, 792)
        self.assertEqual(engine.calls, [])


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
