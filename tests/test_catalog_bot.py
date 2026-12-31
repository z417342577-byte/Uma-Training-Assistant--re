from __future__ import annotations

import json
import shutil
import unittest
import uuid
from pathlib import Path

from PIL import Image

from uma_assistant.catalog_bot import (
    FetchRecord,
    build_catalog_package,
    build_race_definition_package,
    download_skill_icon_assets,
    download_support_card_assets,
    merge_utools_support_cards,
    parse_pure_db_factors,
    parse_utools_skills,
    parse_utools_races,
    parse_utools_support_cards,
    SUPPORT_COMMANDS,
    write_catalog_package,
    write_race_definition_package,
)
from uma_assistant.data.catalog import load_catalog_package
from uma_assistant.data.race_catalog import load_race_definition_package, race_available_in_slot
from uma_assistant.recognition.image_analysis import VisualFingerprintIndex


def _next_page(key: str, rows: list[dict]) -> str:
    stream = f'0:["$","div",null,{{"{key}":{json.dumps(rows, ensure_ascii=False)}}}]'
    return f'<html><script>self.__next_f.push([1,{json.dumps(stream, ensure_ascii=False)}])</script></html>'


def _pure_db_page(groups: dict[str, list[str]]) -> str:
    headings = {
        "common_skill": "白因子（共通スキル）",
        "race": "白因子（レース）",
        "scenario": "白因子（シナリオ）",
        "other": "その他因子",
    }
    sections = []
    for factor_type, heading in headings.items():
        labels = "".join(f"<div>{label}</div>" for label in groups.get(factor_type, []))
        sections.append(
            f'<div><div class="font-bold">{heading}</div></div><div class="hidden">{labels}</div>'
            '<div class="flex flex-col gap-y-0.5"><button>+</button></div>'
        )
    return "<html>" + "".join(sections) + "</html>"


class CatalogBotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        self.root.mkdir(parents=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_parses_next_flight_skills_and_support_cards(self) -> None:
        skills = parse_utools_skills(
            _next_page(
                "skills",
                [{"id": 1001, "skillName": "右回り○", "skillNameKana": "ミギマワリ", "skillDesc": "説明"}],
            )
        )
        cards = parse_utools_support_cards(
            _next_page(
                "supportCards",
                [{"id": 30331, "name": "ツルマルツヨシ", "title": "[テスト]", "rarity": 3, "command": 4}],
            )
        )
        self.assertEqual(skills[0]["skillName"], "右回り○")
        self.assertEqual(cards[0]["id"], 30331)
        self.assertEqual(SUPPORT_COMMANDS[0], "speed")
        self.assertEqual(SUPPORT_COMMANDS[4], "wisdom")
        self.assertEqual(SUPPORT_COMMANDS[5], "friend")
        self.assertEqual(SUPPORT_COMMANDS[6], "group")

        merged = merge_utools_support_cards(
            [{"id": 10149, "name": "吾妻", "title": "[巫女]", "rarity": 1, "command": 5}],
            [{"id": 10149, "tables": [{"level": 1}], "characters": [], "uniqueEffect": {}}],
        )
        self.assertEqual(merged[0]["rarity"], 1)
        self.assertEqual(merged[0]["tables"], [{"level": 1}])

    def test_parses_pure_db_hidden_factor_groups(self) -> None:
        groups = parse_pure_db_factors(
            _pure_db_page(
                {
                    "common_skill": ["右回り○", "直線巧者"],
                    "race": ["フェブラリーS"],
                    "scenario": ["URAシナリオ"],
                    "other": ["芝の遺伝子"],
                }
            )
        )
        self.assertEqual(groups["common_skill"], ["右回り○", "直線巧者"])
        self.assertEqual(groups["race"], ["フェブラリーS"])
        self.assertEqual(groups["scenario"], ["URAシナリオ"])
        self.assertEqual(groups["other"], ["芝の遺伝子"])

    def test_parses_builds_and_loads_utools_race_calendar(self) -> None:
        def row(race_id: int, name: str, month: int, half: int, grade: int = 100) -> dict:
            return {
                "id": race_id,
                "name": name,
                "grade": grade,
                "entryNum": 18,
                "dirtGrade": 0,
                "imageId": race_id,
                "fanCount": 10500,
                "half": half,
                "month": month,
                "requiredFans": 4500,
                "permission": 2,
                "nameKana": "テストレース",
                "course": {
                    "distance": 1600,
                    "ground": 1,
                    "turn": 1,
                    "track": {"name": "阪神"},
                },
            }

        junior_rows = parse_utools_races(_next_page("races", [row(1021, "阪神ジュベナイルフィリーズ", 12, 1)]))
        classic_rows = parse_utools_races(_next_page("races", [row(1011, "安田記念", 6, 1)]))
        senior_rows = parse_utools_races(_next_page("races", [row(1011, "安田記念", 6, 1)]))
        record = FetchRecord("https://example.invalid/races", "cache.html", "b" * 64, "2026-12-30T00:00:00+00:00", True, 10)
        package, counts = build_race_definition_package(
            version="race-test.1",
            programs_by_year={1: junior_rows, 2: classic_rows, 3: senior_rows},
            snapshots={1: record, 2: record, 3: record},
            fetched_urls={1: "https://example.invalid/junior", 2: "https://example.invalid/classic", 3: "https://example.invalid/senior"},
        )
        self.assertEqual(counts["race"], 2)
        self.assertEqual(counts["race_program"], 3)
        output = write_race_definition_package(self.root / "races.json", package)
        loaded = load_race_definition_package(output)
        self.assertEqual(len(loaded.races), 2)
        yasuda = next(race for race in loaded.races if race.display_name == "安田記念")
        self.assertEqual(yasuda.grade, "GⅠ")
        self.assertEqual((yasuda.venue, yasuda.surface, yasuda.direction), ("阪神", "草地", "右"))
        self.assertTrue(race_available_in_slot(yasuda, 2, 6, "first"))
        self.assertTrue(race_available_in_slot(yasuda, 3, 6, "first"))
        self.assertFalse(race_available_in_slot(yasuda, 1, 6, "first"))
        self.assertEqual(len(yasuda.metadata["program_slots"]), 2)

    def test_builds_valid_normalized_catalog_package(self) -> None:
        record = FetchRecord("https://example.invalid/data", "cache.html", "a" * 64, "2026-12-30T00:00:00+00:00", True, 10)
        package, counts = build_catalog_package(
            version="test.1",
            skills=[
                {
                    "id": 1001,
                    "skillName": "右回り○",
                    "skillNameKana": "ミギマワリ",
                    "rarity": 1,
                    "iconId": 1010021,
                    "skillDesc": "説明",
                    "effectPatterns": [],
                }
            ],
            support_cards=[
                {
                    "id": 30331,
                    "name": "ツルマルツヨシ",
                    "title": "[テスト]",
                    "rarity": 3,
                    "command": 4,
                    "ev": False,
                    "tables": [],
                }
            ],
            factor_groups={
                "common_skill": ["右回り○"],
                "race": ["フェブラリーS"],
                "scenario": ["URAシナリオ"],
                "other": ["芝の遺伝子"],
            },
            snapshots={"skills": record, "support_cards": record, "white_factors": record},
            fetched_urls={"skills": record.url, "support_cards": record.url, "white_factors": record.url},
        )
        self.assertEqual(counts["skill"], 1)
        self.assertEqual(counts["support_card"], 1)
        self.assertEqual(counts["white_factor"], 4)
        by_category: dict[str, list[dict]] = {}
        for item in package["items"]:
            by_category.setdefault(item["category"], []).append(item)
        card = by_category["support_card"][0]
        self.assertEqual(card["canonical_japanese_name"], "[テスト] ツルマルツヨシ")
        self.assertEqual(card["metadata"]["rarity"], "SSR")
        self.assertEqual(card["metadata"]["command"], "wisdom")
        common = next(
            item
            for item in by_category["white_factor"]
            if item["metadata"]["factor_type"] == "common_skill"
        )
        self.assertEqual(common["metadata"]["related_skill_internal_id"], "skill_1001")
        skill_item = by_category["skill"][0]
        self.assertEqual(skill_item["metadata"]["local_image"], "catalog-assets/skill-icons/1010021.webp")

        output = write_catalog_package(self.root / "catalog.json", package)
        loaded = load_catalog_package(output)
        self.assertEqual(loaded.version, "test.1")
        self.assertEqual(len(loaded.items), 6)

    def test_support_asset_download_builds_fingerprint_index(self) -> None:
        class FakeFetcher:
            def fetch_binary(self, url, target):
                image = Image.new("RGB", (32, 40), (120, 60, 20))
                image.save(target)
                return True, ""

        report = download_support_card_assets(
            [{"id": 30331, "name": "ツルマルツヨシ", "title": "[テスト]", "rarity": 3, "command": 4}],
            FakeFetcher(),
            self.root / "images",
            self.root / "support-index.json",
        )
        self.assertEqual(report["downloaded"], 1)
        self.assertEqual(report["failed"], [])
        index = VisualFingerprintIndex.load(self.root / "support-index.json")
        self.assertIn("support_catalog:30331:full", index.entries)

    def test_skill_icon_download_deduplicates_shared_icons(self) -> None:
        class FakeFetcher:
            def fetch_binary(self, url, target):
                target.write_bytes(b"fake-webp-icon")
                return True, ""

        report = download_skill_icon_assets(
            [
                {"id": 1, "iconId": 1010021},
                {"id": 2, "iconId": 1010021},
                {"id": 3, "iconId": 1010031},
                {"id": 4, "iconId": None},
            ],
            FakeFetcher(),
            self.root / "skill-icons",
        )
        self.assertEqual(report["total"], 2)
        self.assertEqual(report["downloaded"], 2)
        self.assertEqual(report["failed"], [])
        self.assertTrue((self.root / "skill-icons" / "1010021.webp").is_file())
        self.assertTrue((self.root / "skill-icons" / "1010031.webp").is_file())


if __name__ == "__main__":
    unittest.main()
