from __future__ import annotations

import shutil
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from uma_assistant.devices.base import ViewportGeometry
from uma_assistant.domain.models import CurrentConfigurationScan, SupportFormationPreset
from uma_assistant.recognition.inventory_scanner import InventoryScanResult
from uma_assistant.recognition.profile import ProfileReadResult
from uma_assistant.runtime.paths import AppPaths
from uma_assistant.service import AppService
from uma_assistant.workflows.game_navigation import ObservedPage


class CurrentConfigurationScanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        self.root.mkdir(parents=True)
        self.service = AppService(AppPaths(self.root))

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_event_skill_reference_filters_support_factor_and_scenario_sources(self) -> None:
        support_scope = {
            "support_card_ids": ["support_card_30241"],
            "white_factor_ids": [],
            "scenario_id": "onsen",
        }
        candidates = self.service.preset_catalog.list_candidates(
            "alarm_skill",
            filters={"learnable_scope": support_scope},
        )
        by_id = {candidate.internal_id: candidate for candidate in candidates}
        self.assertIn("skill_203501", by_id)
        self.assertEqual(by_id["skill_203501"].metadata["learnable_sources"], ["support_card"])
        self.assertIn("skill_200371", by_id)
        self.assertEqual(by_id["skill_200371"].metadata["learnable_sources"], ["scenario_event"])
        self.assertNotIn("skill_200501", by_id)

        ending_candidates = self.service.preset_catalog.list_candidates(
            "ending_skill",
            filters={
                "learnable_scope": {
                    **support_scope,
                    "support_card_ids": [],
                    "scenario_id": "ura_finals",
                }
            },
        )
        ending_ids = {candidate.internal_id for candidate in ending_candidates}
        self.assertIn("skill_200501", ending_ids)
        self.assertNotIn("skill_200371", ending_ids)

        factor = next(
            item
            for item in self.service.catalog.list_models("white_factor")
            if item.metadata.get("factor_type") == "common_skill"
            and item.metadata.get("related_skill_internal_id")
        )
        factor_candidates = self.service.preset_catalog.list_candidates(
            "alarm_skill",
            filters={
                "learnable_scope": {
                    "support_card_ids": [],
                    "white_factor_ids": [factor.internal_id],
                    "scenario_id": "",
                }
            },
        )
        self.assertEqual(
            [candidate.internal_id for candidate in factor_candidates],
            [factor.metadata["related_skill_internal_id"]],
        )
        self.assertEqual(factor_candidates[0].metadata["learnable_sources"], ["white_factor"])

    def test_tresen_ken_exclusive_skills_are_in_learnable_scope(self) -> None:
        scope = {
            "support_card_ids": [],
            "white_factor_ids": [],
            "scenario_id": "tresen_ken",
        }
        candidates = self.service.preset_catalog.list_candidates(
            "ending_skill",
            filters={"learnable_scope": scope},
        )
        by_id = {candidate.internal_id: candidate for candidate in candidates}
        for skill_id in ("skill_210392", "skill_210391"):
            self.assertIn(skill_id, by_id)
            self.assertEqual(by_id[skill_id].metadata["learnable_sources"], ["scenario_event"])
            self.assertIn("剧本提供：トレセン軒", by_id[skill_id].metadata["learnable_source_labels"])

        searched = self.service.preset_catalog.list_candidates(
            "ending_skill",
            query="恩返し",
            filters={"learnable_scope": scope},
        )
        self.assertIn("skill_210392", {candidate.internal_id for candidate in searched})

        exclusive = self.service.event_skill_references.scenario_exclusive_skills_for(
            "tresen_ken"
        )
        self.assertIn("skill_210392", exclusive)
        self.assertIn("skill_210391", exclusive)

    def test_scenario_exclusive_mapping_references_known_skills(self) -> None:
        references = self.service.event_skill_references
        exclusive = references.scenario_exclusive_skills
        self.assertEqual(len(exclusive), 15)
        self.assertEqual(sum(len(skill_ids) for skill_ids in exclusive.values()), 48)
        known_skill_ids = {
            item.internal_id for item in self.service.catalog.list_models("skill")
        }
        for scenario_id, skill_ids in exclusive.items():
            self.assertTrue(skill_ids, scenario_id)
            for skill_id in skill_ids:
                self.assertIn(skill_id, known_skill_ids)
                self.assertIn(skill_id, references.scenario_skills(scenario_id))

    def test_selected_character_and_scenario_supply_scope_without_scan(self) -> None:
        account_id = self.service.accounts.create("仅选择范围账号")
        scope = self.service.configuration_learnable_scope(
            account_id,
            character_id="100101",
            scenario_id="onsen",
        )
        self.assertIsNotNone(scope)
        assert scope is not None
        self.assertEqual(scope["character_card_id"], "100101")
        self.assertEqual(scope["scenario_id"], "onsen")
        self.assertEqual(scope["support_card_ids"], [])
        self.assertEqual(scope["white_factor_ids"], [])
        self.assertFalse(scope["scanned"])
        candidates = self.service.preset_catalog.list_candidates(
            "alarm_skill",
            filters={"learnable_scope": scope},
        )
        ids = {candidate.internal_id for candidate in candidates}
        self.assertIn("skill_200511", ids)
        self.assertIn("skill_200472", ids)
        self.assertIn("skill_200371", ids)

    def test_scope_uses_current_saved_support_formation_over_stale_empty_scan(self) -> None:
        account_id = self.service.accounts.create("支援卡范围账号")
        self.service.configuration_scans.save(
            CurrentConfigurationScan(
                account_id=account_id,
                support_cards=[],
                parents=[],
                metadata={"support_source": "saved_support_formation"},
            )
        )
        support_models = self.service.catalog.list_models("support_card")
        carrying = next(
            item for item in support_models if item.internal_id == "support_card_30241"
        )
        others = [
            item.internal_id
            for item in support_models
            if item.internal_id != carrying.internal_id
        ][:5]
        preset = SupportFormationPreset(
            preset_id="support_current",
            account_id=account_id,
            name="当前载入编成",
            own_card_ids=[carrying.internal_id, *others[:4]],
            friend_card_id=others[4],
        )
        self.service.formations.save_support(preset)

        scope = self.service.configuration_learnable_scope(
            account_id,
            support_preset_id=preset.preset_id,
        )
        self.assertIsNotNone(scope)
        assert scope is not None
        self.assertEqual(scope["support_card_count"], 6)
        self.assertEqual(scope["support_preset_id"], preset.preset_id)
        self.assertEqual(scope["support_source"], "saved_support_formation")
        self.assertIn(carrying.internal_id, scope["support_card_ids"])
        for card_id in others[:4]:
            self.assertIn(card_id, scope["support_card_ids"])
        candidates = self.service.preset_catalog.list_candidates(
            "alarm_skill",
            filters={"learnable_scope": scope},
        )
        self.assertIn("skill_203501", {item.internal_id for item in candidates})

    def test_training_character_owned_and_skin_event_skills_are_reference_sources(self) -> None:
        base_scope = {
            "character_card_id": "100101",
            "support_card_ids": [],
            "white_factor_ids": [],
            "scenario_id": "",
        }
        base_candidates = self.service.preset_catalog.list_candidates(
            "alarm_skill",
            filters={"learnable_scope": base_scope},
        )
        by_id = {candidate.internal_id: candidate for candidate in base_candidates}
        self.assertIn("skill_200511", by_id)
        self.assertEqual(by_id["skill_200511"].metadata["learnable_sources"], ["character_owned"])
        self.assertIn("skill_200472", by_id)
        self.assertEqual(by_id["skill_200472"].metadata["learnable_sources"], ["character_event"])
        self.assertNotIn("skill_200591", by_id)
        self.assertNotIn("skill_201402", by_id)

        skin_candidates = self.service.preset_catalog.list_candidates(
            "ending_skill",
            filters={"learnable_scope": {**base_scope, "character_card_id": "100102"}},
        )
        skin_ids = {candidate.internal_id for candidate in skin_candidates}
        self.assertIn("skill_200591", skin_ids)
        self.assertIn("skill_201402", skin_ids)
        self.assertNotIn("skill_200511", skin_ids)

    def test_scan_sequence_confirms_account_then_reads_support_and_two_parents(self) -> None:
        settings = self.service.settings()
        settings.llm_scan_enabled = True
        settings.llm_use_library_scan = True
        settings.llm_base_url = "https://llm.example.invalid/v1"
        settings.llm_model = "vision-test"
        self.service.save_settings(settings)

        support_model = next(
            item
            for item in self.service.catalog.list_models("support_card")
            if item.internal_id == "support_card_30241"
        )
        factor_models = [
            item
            for item in self.service.catalog.list_models("white_factor")
            if item.metadata.get("factor_type") == "common_skill"
            and item.metadata.get("related_skill_internal_id")
        ][:3]
        factor_model = factor_models[0]
        backend = SimpleNamespace(
            capabilities=SimpleNamespace(min_action_interval_ms=0),
            get_viewport_geometry=lambda: ViewportGeometry(1881, 1058),
        )
        events: list[str] = []

        class FakeNavigator:
            def __init__(self, *args, **kwargs):
                pass

            def goto_home(self):
                events.append("home")
                return ObservedPage("home", "ホーム", "home.png")

            def goto_profile(self):
                events.append("profile")
                return ObservedPage("profile", "プロフィール 123456789", "profile.png")

            def goto_inheritance_formation(self):
                events.append("inheritance_formation_page")
                return ObservedPage(
                    "inheritance_formation",
                    "継承ウマ娘選択 1人目 2人目 因子一覧",
                    "inheritance.png",
                )

        class FakeReader:
            def read(self, image_path):
                return ProfileReadResult(
                    "profile",
                    "123456789",
                    "",
                    0.99,
                    str(image_path),
                    ["昵称区域未识别到可靠文字"],
                    source="local_ocr",
                )

        class FakeScanner:
            def __init__(self, *args, **kwargs):
                self.kwargs = kwargs

            def scan_support_formation(self, account_id, backend_arg, screenshots_dir):
                raise AssertionError("当前配置扫描不应再进入游戏内支援卡页面")

            def scan_inheritance_formation(
                self,
                account_id,
                backend_arg,
                screenshots_dir,
                *,
                open_page=True,
            ):
                events.append(f"inheritance_formation:open_page={open_page}")
                return InventoryScanResult(
                    scan_type="inheritance_formation",
                    account_id=account_id,
                    records=[
                        {
                            "parent_index": 1,
                            "display_name": "父本一",
                            "variant": "[测试]",
                            "factors": [
                                {"name": factor_models[0].canonical_name, "stars": 3, "kind": "white"}
                            ],
                            "grandparents": [
                                {
                                    "slot": 1,
                                    "display_name": "祖亲一",
                                    "factors": [
                                        {"name": factor_models[1].canonical_name, "stars": 2, "kind": "white"}
                                    ],
                                },
                                {
                                    "slot": 2,
                                    "display_name": "祖亲二",
                                    "factors": [
                                        {"name": factor_models[2].canonical_name, "stars": 1, "kind": "white"}
                                    ],
                                },
                            ],
                        },
                        {
                            "parent_index": 2,
                            "display_name": "父本二",
                            "variant": "",
                            "factors": [
                                {"name": factor_models[1].canonical_name, "stars": 1, "kind": "white"}
                            ],
                            "grandparents": [
                                {
                                    "slot": 1,
                                    "display_name": "祖亲三",
                                    "factors": [
                                        {"name": factor_models[2].canonical_name, "stars": 3, "kind": "white"}
                                    ],
                                },
                                {
                                    "slot": 2,
                                    "display_name": "祖亲四",
                                    "factors": [
                                        {"name": factor_models[0].canonical_name, "stars": 2, "kind": "white"}
                                    ],
                                },
                            ],
                        },
                    ],
                    screens=2,
                    stopped_reason="completed",
                )

        scan_account_id = self.service.accounts.create(
            "测试训练员",
            account_id="trainer_123456789",
            trainer_id="123456789",
            trainer_name="测试训练员",
        )
        self.service.formations.save_support(
            SupportFormationPreset(
                "support_saved",
                scan_account_id,
                "已保存支援卡编成",
                [support_model.internal_id],
                "",
                metadata={
                    "own_cards": [
                        {
                            "card_id": support_model.internal_id,
                            "display_name": support_model.canonical_name,
                            "rarity": "SSR",
                            "card_type": "speed",
                        }
                    ]
                },
            )
        )

        with (
            patch.object(self.service, "connect_startup_backend", return_value=(backend, SimpleNamespace())),
            patch.object(self.service, "account_profile_reader", return_value=FakeReader()),
            patch.object(self.service, "create_llm_client", return_value=SimpleNamespace()),
            patch.object(
                self.service,
                "active_task",
                side_effect=AssertionError("当前配置扫描不应读取活动任务"),
            ),
            patch.object(
                self.service,
                "identify_and_bind_task",
                side_effect=AssertionError("当前配置扫描不应写回任务账号"),
            ),
            patch("uma_assistant.workflows.game_navigation.GamePageNavigator", FakeNavigator),
            patch("uma_assistant.recognition.inventory_scanner.VisionInventoryScanner", FakeScanner),
        ):
            result = self.service.run_current_configuration_scan(
                scenario_id="onsen",
                support_preset_id="support_saved",
            )

        self.assertEqual(
            events,
            [
                "home",
                "profile",
                "home",
                "inheritance_formation_page",
                "inheritance_formation:open_page=False",
            ],
        )
        self.assertEqual(result.account_id, "trainer_123456789")
        stored_account = self.service.accounts.find_by_trainer_id("123456789")
        self.assertEqual(stored_account["trainer_name"], "测试训练员")
        self.assertEqual(result.scenario_id, "onsen")
        self.assertEqual(result.support_cards[0]["catalog_card_id"], "support_card_30241")
        self.assertIn("skill_203501", result.support_cards[0]["learnable_skill_ids"])
        self.assertEqual(result.metadata["support_source"], "saved_support_formation")
        self.assertEqual(result.metadata["support_preset_id"], "support_saved")
        self.assertEqual(result.parents[0]["factors"][0]["factor_id"], factor_model.internal_id)
        self.assertEqual(
            result.parents[0]["factors"][0]["related_skill_internal_id"],
            factor_model.metadata["related_skill_internal_id"],
        )
        self.assertEqual(
            sum(len(parent.get("grandparents") or []) for parent in result.parents),
            4,
        )
        self.assertTrue(
            all(
                factor.get("factor_id")
                for parent in result.parents
                for grandparent in parent.get("grandparents") or []
                for factor in grandparent.get("factors") or []
            )
        )
        persisted = self.service.latest_configuration_scan(result.account_id)
        self.assertIsNotNone(persisted)
        self.assertEqual(len(persisted.parents), 2)
        self.assertEqual(self.service.account_library.list_hall_of_fame(result.account_id), [])
        snapshots = self.service.list_configuration_scan_snapshots(result.account_id)
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(
            set(snapshots[0].effective_white_factor_ids),
            {item.internal_id for item in factor_models},
        )
        scope = self.service.configuration_learnable_scope(result.account_id)
        self.assertIn("support_card_30241", scope["support_card_ids"])
        for model in factor_models:
            self.assertIn(model.internal_id, scope["white_factor_ids"])
        self.assertEqual(scope["scenario_id"], "onsen")

        character_scope = self.service.configuration_learnable_scope(
            result.account_id,
            character_id="100101",
        )
        self.assertEqual(character_scope["character_card_id"], "100101")
        self.assertIn("スペシャルウィーク", character_scope["character_name"])

    def test_configuration_scan_snapshots_preserve_history_and_feed_skill_scope(self) -> None:
        account_id = self.service.accounts.create("快照范围账号")
        factors = [
            item
            for item in self.service.catalog.list_models("white_factor")
            if item.metadata.get("factor_type") == "common_skill"
            and item.metadata.get("related_skill_internal_id")
        ][:2]
        first_time = datetime(2026, 1, 2, 8, 0, tzinfo=timezone.utc)
        first_scan = CurrentConfigurationScan(
            account_id=account_id,
            scenario_id="onsen",
            parents=[
                {
                    "display_name": "父本一",
                    "factors": [
                        {
                            "factor_id": factors[0].internal_id,
                            "name": factors[0].canonical_name,
                            "kind": "white",
                            "stars": 3,
                        }
                    ],
                }
            ],
            scanned_at=first_time,
        )
        second_scan = CurrentConfigurationScan(
            account_id=account_id,
            scenario_id="onsen",
            parents=[
                {
                    "display_name": "父本二",
                    "factors": [
                        {
                            "factor_id": factors[1].internal_id,
                            "name": factors[1].canonical_name,
                            "kind": "white",
                            "stars": 2,
                        }
                    ],
                }
            ],
            scanned_at=first_time + timedelta(hours=1),
        )
        first_snapshot = self.service.save_configuration_scan_snapshot(first_scan)
        second_snapshot = self.service.save_configuration_scan_snapshot(second_scan)
        self.service.configuration_scans.save(second_scan)

        snapshots = self.service.list_configuration_scan_snapshots(account_id)
        self.assertEqual(
            [item.snapshot_id for item in snapshots],
            [second_snapshot.snapshot_id, first_snapshot.snapshot_id],
        )
        updated = self.service.update_configuration_scan_snapshot(
            first_snapshot.snapshot_id,
            name="自定义白因子快照",
            white_factor_ids=[factors[1].internal_id, factors[0].internal_id],
        )
        self.assertEqual(updated.name, "自定义白因子快照")

        scope = self.service.configuration_learnable_scope(
            account_id,
            white_factor_snapshot_id=first_snapshot.snapshot_id,
        )
        assert scope is not None
        self.assertEqual(
            scope["white_factor_ids"],
            [factors[1].internal_id, factors[0].internal_id],
        )
        self.assertEqual(scope["white_factor_source"], "saved_snapshot")
        self.assertEqual(scope["white_factor_snapshot_name"], "自定义白因子快照")

        self.service.delete_configuration_scan_snapshot(first_snapshot.snapshot_id)
        fallback_scope = self.service.configuration_learnable_scope(
            account_id,
            white_factor_snapshot_id=first_snapshot.snapshot_id,
        )
        assert fallback_scope is not None
        self.assertEqual(fallback_scope["white_factor_ids"], [factors[1].internal_id])
        self.assertEqual(fallback_scope["white_factor_source"], "missing_snapshot")

    def test_legacy_latest_scan_is_migrated_once_to_snapshot_history(self) -> None:
        account_id = self.service.accounts.create("迁移快照账号")
        scan = CurrentConfigurationScan(
            account_id=account_id,
            scenario_id="onsen",
            parents=[{"display_name": "旧亲本", "factors": []}],
        )
        self.service.configuration_scans.save(scan)
        settings = self.service.settings()
        settings.configuration_snapshot_migration_done = False
        self.service.save_settings(settings)

        migrated_service = AppService(self.service.paths)
        try:
            snapshots = migrated_service.list_configuration_scan_snapshots(account_id)
            self.assertEqual(len(snapshots), 1)
            self.assertTrue(snapshots[0].metadata.get("migrated_from_latest_scan"))
            migrated_service.delete_configuration_scan_snapshot(snapshots[0].snapshot_id)
        finally:
            migrated_service.close()

        reopened_service = AppService(self.service.paths)
        try:
            self.assertEqual(reopened_service.list_configuration_scan_snapshots(account_id), [])
        finally:
            reopened_service.close()


if __name__ == "__main__":
    unittest.main()
