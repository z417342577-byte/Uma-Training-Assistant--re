from __future__ import annotations

import json
import shutil
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from uma_assistant.data.catalog import load_catalog_package
from uma_assistant.domain.enums import BackendStatus, FactorType, SelectionMode
from uma_assistant.domain.models import (
    AlarmSkillPreset,
    AssistantSettings,
    EndingSkillPreset,
    ExecutionTarget,
    HallOfFameEntry,
    InheritanceFactorPreset,
    InheritanceFactorTarget,
    InheritanceStarRequirement,
    MultiRoundTask,
    OwnedCharacterCard,
    OwnedSupportCard,
    RaceDefinition,
    SkillPresetRule,
    StaminaItemRule,
    StaminaItemStock,
    StaminaRecoveryPreset,
    TrainerAbilityAutoPreset,
    TrainerAbilityRule,
)
from uma_assistant.runtime.paths import AppPaths
from uma_assistant.service import AppService, PreflightResult


class DataAndServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_path = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        self.temp_path.mkdir(parents=True)
        self.paths = AppPaths(self.temp_path)
        self.service = AppService(self.paths)
        self.account_id = self.service.accounts.create("测试账号")

    def tearDown(self) -> None:
        shutil.rmtree(self.temp_path, ignore_errors=True)

    def test_database_initializes_in_data_directory(self) -> None:
        self.assertTrue(self.paths.database_file.exists())
        self.assertEqual(self.service.dashboard()["accounts"], 1)

    def test_bundled_race_catalog_seeds_and_filters_each_calendar_slot(self) -> None:
        definitions = self.service.races.list_definitions()
        self.assertGreaterEqual(len(definitions), 300)
        self.assertTrue(self.service.settings().bundled_race_catalog_version)
        classic_april_first = self.service.bookable_races_for_slot(2, 4, "first")
        names = {race.display_name for race in classic_april_first}
        self.assertIn("桜花賞", names)
        self.assertIn("皐月賞", names)
        self.assertNotIn("有馬記念", names)
        senior_december_second = self.service.bookable_races_for_slot(3, 12, "second")
        self.assertIn("有馬記念", {race.display_name for race in senior_december_second})

        manual = RaceDefinition("manual_anywhere", "自定义比赛", "OP", "东京", "草地", 2000)
        self.service.races.upsert_definition(manual)
        self.assertIn(
            "自定义比赛",
            {race.display_name for race in self.service.bookable_races_for_slot(1, 1, "first")},
        )

    def test_bundled_race_catalog_seed_respects_same_version_deletion(self) -> None:
        bundled = next(race for race in self.service.races.list_definitions() if race.race_id.startswith("utools_race_"))
        self.service.races.delete_definition(bundled.race_id)
        restarted = AppService(self.paths)
        self.assertNotIn(bundled.race_id, {race.race_id for race in restarted.races.list_definitions()})

    def test_settings_round_trip(self) -> None:
        settings = AssistantSettings(
            startup_backend_id="steam_pc",
            startup_device_id="steam:1:2",
            display_mode="portrait",
            auto_reconnect=False,
            reconnect_interval_seconds=9,
            llm_scan_enabled=True,
            llm_base_url="https://llm.example.invalid/v1",
            llm_model="vision-model",
            auto_add_completed_hall=True,
        )
        self.service.save_settings(settings)
        loaded = self.service.settings()
        self.assertEqual(loaded.startup_device_id, "steam:1:2")
        self.assertEqual(loaded.display_mode, "portrait")
        self.assertFalse(loaded.auto_reconnect)
        self.assertEqual(loaded.reconnect_interval_seconds, 9)
        self.assertTrue(loaded.llm_scan_enabled)
        self.assertEqual(loaded.llm_model, "vision-model")
        self.assertTrue(loaded.auto_add_completed_hall)

    def test_library_fingerprints_are_exported_to_local_visual_index(self) -> None:
        self.service.account_library.upsert_support_card(
            OwnedSupportCard(
                account_id=self.account_id,
                card_id="support_1",
                display_name="速度卡",
                rarity="SSR",
                card_type="速度",
                level=50,
                limit_break=4,
                fingerprint="0123456789abcdef",
            )
        )
        report = self.service.rebuild_library_fingerprint_index()
        self.assertEqual(report["support_cards"], 1)
        self.assertEqual(report["total"], 1)
        self.assertTrue(self.paths.shared_icon_index_file.is_file())
        index = self.service.visual_fingerprint_index()
        self.assertEqual(index.entries["support:" + self.account_id + ":support_1"].label, "速度卡")

    def test_support_card_labels_use_catalog_rarity_and_type(self) -> None:
        self.assertGreaterEqual(len(self.service.support_card_catalog_items()), 575)
        self.service.account_library.upsert_support_card(
            OwnedSupportCard(
                account_id=self.account_id,
                card_id="support_r_wrong_name",
                display_name="[巫女]西野花",
                rarity="R",
                card_type="友人",
            )
        )
        self.service.account_library.upsert_support_card(
            OwnedSupportCard(
                account_id=self.account_id,
                card_id="support_r_fuzzy",
                display_name="[無人島PJ責任者]タッケープライン",
                rarity="R",
                card_type="友人",
            )
        )
        self.service.account_library.upsert_support_card(
            OwnedSupportCard(
                account_id=self.account_id,
                card_id="support_bad_labels",
                display_name="[AsifGuided]エフフォーリア",
                rarity="SR",
                card_type="友人",
                level=50,
                limit_break=4,
            )
        )
        updated = self.service.repair_support_card_labels(self.account_id)
        self.assertEqual(updated, 3)
        cards = {card.card_id: card for card in self.service.account_library.list_support_cards(self.account_id)}
        card = cards["support_bad_labels"]
        self.assertEqual(card.display_name, "[As if Guided] エフフォーリア")
        self.assertEqual(card.rarity, "SSR")
        self.assertEqual(card.card_type, "速度")
        self.assertEqual(card.metadata.get("catalog_card_id"), "support_card_30311")
        self.assertTrue(card.metadata.get("local_image"))
        r_character = cards["support_r_wrong_name"]
        self.assertEqual(r_character.display_name, "[巫女] 吾妻")
        self.assertEqual(r_character.metadata.get("catalog_card_id"), "support_card_10149")
        r_fuzzy = cards["support_r_fuzzy"]
        self.assertEqual(r_fuzzy.display_name, "[無人島PJ責任者] タッカーブライン")
        self.assertEqual(r_fuzzy.metadata.get("catalog_card_id"), "support_card_10128")

        self.service.bind_support_card_to_catalog(self.account_id, "support_bad_labels", "support_card_10149")
        manual = next(
            card
            for card in self.service.account_library.list_support_cards(self.account_id)
            if card.card_id == "support_bad_labels"
        )
        self.assertEqual(manual.metadata.get("catalog_card_id"), "support_card_10149")
        self.assertEqual(manual.metadata.get("catalog_match_method"), "manual_binding")
        self.assertEqual(
            self.service.canonicalize_support_card_fields("[『フレフレ、ツヨシ！』]ツルマルツヨシ", "SSR", "力量"),
            ("[『フレフレ、ツヨシ！』] ツルマルツヨシ", "SR", "根性"),
        )

    def test_character_card_catalog_matches_skin_name_and_local_avatar(self) -> None:
        catalog = self.service.character_card_catalog()
        self.assertEqual(len(catalog), 278)
        match = self.service.match_character_card_catalog("スペシャルウィーク", "[スペシャルドリーマー]")
        self.assertIsNotNone(match)
        self.assertEqual(match["card_id"], "100101")
        self.assertEqual(match["dress_id"], "100101")
        image_path = self.paths.root / "catalog-assets" / "character-cards" / "100101.png"
        image_path.parent.mkdir(parents=True, exist_ok=True)
        image_path.write_bytes(b"avatar")
        self.assertEqual(self.service.character_card_local_image(match), image_path)
        combined = self.service.match_character_card_catalog("[青藍なるアネモネ] ヴィルシーナ")
        self.assertIsNotNone(combined)
        self.assertEqual(combined["dress_id"], "109010")

    def test_accounts_are_isolated_in_stamina_inventory(self) -> None:
        from uma_assistant.domain.models import StaminaItemStock

        other = self.service.accounts.create("另一个账号")
        self.service.add_stamina_item(StaminaItemStock(self.account_id, "drink", "Drink", 3))
        self.service.add_stamina_item(StaminaItemStock(other, "drink", "Drink", 9))
        first = self.service.stamina_inventory.list(self.account_id)
        second = self.service.stamina_inventory.list(other)
        self.assertEqual(first[0].quantity, 3)
        self.assertEqual(second[0].quantity, 9)

    def test_task_round_trip_preserves_stamina_preset(self) -> None:
        task = MultiRoundTask(
            task_id="task_roundtrip",
            name="测试任务",
            account_id=self.account_id,
            stamina_recovery_preset=StaminaRecoveryPreset(enabled=True, per_round_limit=2),
        )
        self.service.save_task(task)
        loaded = self.service.tasks.get(task.task_id)
        self.assertIsNotNone(loaded)
        self.assertTrue(loaded.stamina_recovery_preset.enabled)
        self.assertEqual(loaded.stamina_recovery_preset.per_round_limit, 2)

    def test_task_round_trip_preserves_manual_support_flag(self) -> None:
        task = MultiRoundTask(
            task_id="task_manual_game_ready",
            name="手动准备标记",
            account_id=self.account_id,
            game_support_preset_ready=True,
        )
        self.service.save_task(task)
        loaded = self.service.tasks.get(task.task_id)
        self.assertTrue(loaded.game_support_preset_ready)

    def test_rename_task_updates_persisted_task_and_version(self) -> None:
        task = MultiRoundTask(task_id="task_rename", name="旧名称", account_id=self.account_id)
        self.service.save_task(task)
        renamed = self.service.rename_task(task.task_id, "  新   名称  ")
        loaded = self.service.tasks.get(task.task_id)
        self.assertEqual(renamed.name, "新 名称")
        self.assertEqual(loaded.name, "新 名称")
        self.assertEqual(loaded.task_version, 2)
        with self.assertRaises(ValueError):
            self.service.rename_task(task.task_id, "   ")

    def test_legacy_task_payload_ignores_removed_formation_fields(self) -> None:
        from uma_assistant.domain.serialization import dataclass_from_dict

        loaded = dataclass_from_dict(
            MultiRoundTask,
            {
                "task_id": "task_legacy_formation_fields",
                "name": "旧任务",
                "support_loadout_id": "support_old",
                "inheritance_setup_mode": "formation_slot",
                "inheritance_set_index": 3,
                "inheritance_slot_index": 4,
                "game_support_preset_ready": True,
                "max_alarm_per_run": 2,
            },
        )
        self.assertEqual(loaded.task_id, "task_legacy_formation_fields")
        self.assertTrue(loaded.game_support_preset_ready)
        self.assertEqual(loaded.max_alarm_per_run, 2)
        self.assertFalse(hasattr(loaded, "support_loadout_id"))
        self.assertFalse(hasattr(loaded, "inheritance_setup_mode"))

    def test_delete_task_removes_run_session_and_stamina_history(self) -> None:
        task = self.service.create_task("带历史任务", account_id=self.account_id)
        run_id = self.service.runs.create_pending(
            task,
            1,
            {"test": True},
            account_id=self.account_id,
        )
        session_id = self.service.task_sessions.create(
            task.task_id,
            account_id=self.account_id,
            status="completed",
            phase="completed",
            round_number=1,
            run_id=run_id,
        )
        usage_id = self.service.stamina_usage.begin(
            run_id,
            task,
            1,
            "energy_drink",
            1,
            10,
        )
        settings = self.service.settings()
        settings.active_task_id = task.task_id
        self.service.save_settings(settings)

        self.service.delete_task(task.task_id)

        self.assertIsNone(self.service.tasks.get(task.task_id))
        self.assertIsNone(self.service.runs.get(run_id))
        self.assertIsNone(self.service.task_sessions.get(session_id))
        self.assertEqual(self.service.stamina_usage.pending(run_id), [])
        self.assertNotIn(usage_id, [item["usage_id"] for item in self.service.stamina_usage.pending()])
        self.assertNotEqual(self.service.settings().active_task_id, task.task_id)

    def test_delete_task_rejects_running_or_paused_task(self) -> None:
        task = self.service.create_task("运行中的任务")
        with patch.object(self.service, "preflight", return_value=PreflightResult(True)):
            self.assertTrue(self.service.start_task(task.task_id).ok)
        with self.assertRaisesRegex(RuntimeError, "请先停止"):
            self.service.delete_task(task.task_id)
        self.assertIsNotNone(self.service.tasks.get(task.task_id))
        self.service.stop_task_control()

    def test_clear_account_characters_preserves_other_libraries_and_accounts(self) -> None:
        other_account = self.service.accounts.create("其他账号")
        self.service.account_library.upsert_character(
            OwnedCharacterCard(
                account_id=self.account_id,
                item_id="char_wrong_1",
                display_name="误识别马娘一",
                rarity="SSR",
                variant="[测试]",
                fingerprint="0000000000000001",
            )
        )
        self.service.account_library.upsert_character(
            OwnedCharacterCard(
                account_id=self.account_id,
                item_id="char_wrong_2",
                display_name="误识别马娘二",
                rarity="SR",
                variant="",
                fingerprint="0000000000000002",
            )
        )
        self.service.account_library.upsert_character(
            OwnedCharacterCard(
                account_id=other_account,
                item_id="char_other",
                display_name="其他账号马娘",
                rarity="SSR",
                fingerprint="0000000000000003",
            )
        )
        self.service.account_library.upsert_support_card(
            OwnedSupportCard(
                account_id=self.account_id,
                card_id="support_keep",
                display_name="保留支援卡",
                rarity="SSR",
                card_type="速度",
                fingerprint="0000000000000011",
            )
        )
        self.service.account_library.upsert_hall_of_fame(
            HallOfFameEntry(
                account_id=self.account_id,
                entry_id="hall_keep",
                display_name="保留殿堂马娘",
                fingerprint="0000000000000021",
            )
        )
        self.service.rebuild_library_fingerprint_index()

        report = self.service.clear_account_characters(self.account_id)

        self.assertEqual(report["deleted"], 2)
        self.assertEqual(self.service.account_library.list_characters(self.account_id), [])
        self.assertEqual(len(self.service.account_library.list_characters(other_account)), 1)
        self.assertEqual(len(self.service.account_library.list_support_cards(self.account_id)), 1)
        self.assertEqual(len(self.service.account_library.list_hall_of_fame(self.account_id)), 1)
        entries = self.service.visual_fingerprint_index().entries
        self.assertNotIn(f"character:{self.account_id}:char_wrong_1", entries)
        self.assertNotIn(f"character:{self.account_id}:char_wrong_2", entries)
        self.assertIn(f"character:{other_account}:char_other", entries)
        self.assertIn(f"support:{self.account_id}:support_keep", entries)
        self.assertIn(f"hall:{self.account_id}:hall_keep", entries)

    def test_legacy_support_duplicate_cleanup_removes_only_superseded_auto_rows(self) -> None:
        for card_id, fingerprint, source in (
            ("legacy_auto", "", "vision_inventory_scan"),
            ("new_auto", "00000000000000aa", "vision_inventory_scan"),
            ("manual_rows", "", "manual_import"),
        ):
            self.service.account_library.upsert_support_card(
                OwnedSupportCard(
                    account_id=self.account_id,
                    card_id=card_id,
                    display_name="[重复测试] チーム",
                    rarity="SSR",
                    card_type="速度",
                    fingerprint=fingerprint,
                    metadata={"source": source},
                )
            )
        removed = self.service.deduplicate_legacy_support_cards(self.account_id)
        self.assertEqual(removed, 1)
        remaining = {card.card_id for card in self.service.account_library.list_support_cards(self.account_id)}
        self.assertEqual(remaining, {"new_auto", "manual_rows"})

    def test_trainer_ability_preset_round_trip_and_preflight_validation(self) -> None:
        preset = TrainerAbilityAutoPreset(
            preset_id="trainer_ability_test",
            account_id=self.account_id,
            name="因子强化组合",
            enabled=True,
            selected_abilities=[
                TrainerAbilityRule("compatibility_bonus", "相性ボーナス上昇", 2, 12),
                TrainerAbilityRule("general_factor_lottery", "汎用因子追加抽選", 4, 12),
                TrainerAbilityRule("acquired_factor_boost", "獲得因子強化", 4, 12),
                TrainerAbilityRule("race_retry_increase", "レース再挑戦回数増加", 1, 12),
            ],
            duration_minutes=90,
            required_total_points=11,
            insufficient_points_policy="pause",
        )
        self.service.trainer_ability_presets.save(preset)
        loaded = self.service.trainer_ability_presets.get("trainer_ability_test")
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.name, "因子强化组合")
        self.assertEqual(loaded.required_total_points, 11)
        self.assertEqual([item.ability_id for item in loaded.selected_abilities][-1], "race_retry_increase")
        self.assertEqual(self.service.validate_trainer_ability_preset(loaded), [])

        loaded.required_total_points = 99
        self.assertIn("点数合计不一致", "；".join(self.service.validate_trainer_ability_preset(loaded)))
        self.service.trainer_ability_presets.save(loaded)
        task = MultiRoundTask(
            task_id="task_trainer_ability",
            name="能力预检",
            account_id=self.account_id,
            trainer_ability_preset_id="trainer_ability_test",
        )
        result = self.service.preflight(task)
        self.assertIn("训练员能力预设所需点数合计不一致", result.errors)

    def test_skill_and_factor_presets_round_trip_and_join_task_preflight(self) -> None:
        alarm = AlarmSkillPreset(
            preset_id="alarm_1",
            account_id=self.account_id,
            name="闹钟学习顺序",
            enabled=True,
            rules=[
                SkillPresetRule("skill_1001", "右回り○", priority=1),
                SkillPresetRule("skill_1002", "直線巧者", priority=2),
            ],
            preferred_hint_levels=[5, 4],
            no_match_policy="continue_retry",
        )
        ending = EndingSkillPreset(
            preset_id="ending_1",
            account_id=self.account_id,
            name="结局学习顺序",
            enabled=True,
            rules=[
                SkillPresetRule("skill_200202", "冬ウマ娘○", priority=1, stage_level=1, kind="purchase"),
                SkillPresetRule(
                    "skill_200201",
                    "冬ウマ娘◎",
                    priority=1,
                    stage_level=2,
                    kind="upgrade",
                    upgrade_from_id="skill_200202",
                    reserve_first=True,
                ),
            ],
        )
        factors = InheritanceFactorPreset(
            preset_id="factor_1",
            account_id=self.account_id,
            name="最终因子目标",
            enabled=True,
            targets=[
                InheritanceFactorTarget(
                    "white_factor_race_1",
                    "右回り○",
                    priority=1,
                    min_count=2,
                    min_level=4,
                )
            ],
            star_requirements=[InheritanceStarRequirement(FactorType.PINK, 2)],
            completion_mode="exact",
            specified_factor_type="pink",
            specified_factor_id="pink_turf",
            specified_factor_type_secondary="blue",
            specified_factor_id_secondary="blue_stamina",
        )
        self.service.alarm_skill_presets.save(alarm)
        self.service.ending_skill_presets.save(ending)
        self.service.inheritance_factor_presets.save(factors)

        loaded_alarm = self.service.alarm_skill_presets.get("alarm_1")
        loaded_ending = self.service.ending_skill_presets.get("ending_1")
        loaded_factors = self.service.inheritance_factor_presets.get("factor_1")
        self.assertEqual([rule.skill_id for rule in loaded_alarm.rules], ["skill_1001", "skill_1002"])
        self.assertEqual(loaded_alarm.no_match_policy, "continue_retry")
        self.assertEqual(loaded_ending.rules[1].upgrade_from_id, "skill_200202")
        self.assertTrue(loaded_ending.rules[1].reserve_first)
        self.assertEqual((loaded_factors.targets[0].min_count, loaded_factors.targets[0].min_level), (2, 4))
        self.assertEqual(loaded_factors.star_requirements[0].factor_type, FactorType.PINK)
        self.assertEqual(loaded_factors.specified_factor_id, "pink_turf")
        self.assertEqual(loaded_factors.specified_factor_id_secondary, "blue_stamina")
        self.assertEqual(self.service.validate_alarm_skill_preset(loaded_alarm), [])
        self.assertEqual(self.service.validate_ending_skill_preset(loaded_ending), [])
        self.assertEqual(self.service.validate_inheritance_factor_preset(loaded_factors), [])

        loaded_ending.rules[1].upgrade_from_id = "skill_200012"
        self.assertIn(
            "不匹配",
            "；".join(self.service.validate_ending_skill_preset(loaded_ending)),
        )
        loaded_ending.rules[1].upgrade_from_id = "skill_200202"

        loaded_alarm.rules[1].priority = 1
        loaded_ending.rules[1].priority = 1
        self.assertEqual(self.service.validate_alarm_skill_preset(loaded_alarm), [])
        self.assertEqual(self.service.validate_ending_skill_preset(loaded_ending), [])
        loaded_alarm.rules[1].priority = 5
        loaded_ending.rules[1].priority = 5
        self.assertIn("优先级别必须在 1～4", "；".join(self.service.validate_alarm_skill_preset(loaded_alarm)))
        self.assertIn("优先级别必须在 1～4", "；".join(self.service.validate_ending_skill_preset(loaded_ending)))
        loaded_alarm.rules[1].priority = 2
        loaded_ending.rules[1].priority = 1

        other_account = self.service.accounts.create("另一个预设账号")
        self.assertEqual(self.service.alarm_skill_presets.list(other_account), [])
        loaded_alarm.rules = []
        self.assertIn("未添加任何技能", "；".join(self.service.validate_alarm_skill_preset(loaded_alarm)))
        loaded_ending.rules[1].upgrade_from_id = ""
        self.assertIn("缺少原技能 ID", "；".join(self.service.validate_ending_skill_preset(loaded_ending)))
        loaded_factors.targets[0].priority = 5
        self.assertIn("优先级必须在 1～4", "；".join(self.service.validate_inheritance_factor_preset(loaded_factors)))

        task = MultiRoundTask(
            task_id="task_structured_presets",
            name="预设预检",
            account_id=self.account_id,
            alarm_skill_preset_id="alarm_1",
            ending_skill_preset_id="ending_1",
            inheritance_factor_preset_id="factor_1",
        )
        result = self.service.preflight(task)
        self.assertFalse(any("方案不存在" in error for error in result.errors))
        self.assertFalse(any("预设不存在" in error for error in result.errors))
        self.assertEqual(self.service.alarm_skill_preset_for_task(task).preset_id, "alarm_1")
        self.assertEqual(self.service.ending_skill_preset_for_task(task).preset_id, "ending_1")
        self.assertEqual(self.service.inheritance_factor_preset_for_task(task).preset_id, "factor_1")
        fallback = self.service.resolve_specified_factor_for_task(
            task,
            aptitude_grades={"芝": "B"},
        )
        self.assertTrue(fallback.fallback_used)
        self.assertEqual(fallback.selected_factor_id, "blue_stamina")

        loaded_factors.specified_factor_id = ""
        loaded_factors.specified_factor_type = ""
        self.assertIn(
            "设置第二顺位指定因子时必须先选择第一顺位指定因子",
            "；".join(self.service.validate_inheritance_factor_preset(loaded_factors)),
        )
        loaded_factors.specified_factor_id = "pink_turf"
        loaded_factors.specified_factor_type = "pink"
        loaded_factors.specified_factor_id_secondary = "pink_turf"
        loaded_factors.specified_factor_type_secondary = "pink"
        self.assertIn(
            "不能选择相同因子",
            "；".join(self.service.validate_inheritance_factor_preset(loaded_factors)),
        )

        task.alarm_skill_preset_id = "missing_alarm"
        missing = self.service.preflight(task)
        self.assertIn("闹钟技能方案不存在", missing.errors)

    def test_specified_factor_options_cover_all_blue_and_pink_factors(self) -> None:
        from uma_assistant.data.factor_options import SPECIFIED_FACTOR_OPTIONS

        blue_names = {
            option.name
            for option in SPECIFIED_FACTOR_OPTIONS
            if option.factor_type is FactorType.BLUE
        }
        pink_names = {
            option.name
            for option in SPECIFIED_FACTOR_OPTIONS
            if option.factor_type is FactorType.PINK
        }
        self.assertEqual(
            blue_names,
            {"スピード", "スタミナ", "パワー", "根性", "賢さ"},
        )
        self.assertEqual(
            pink_names,
            {
                "芝",
                "ダート",
                "短距離",
                "マイル",
                "中距離",
                "長距離",
                "逃げ",
                "先行",
                "差し",
                "追込",
            },
        )

    def test_preset_catalog_database_interface_supports_query_and_metadata_filters(self) -> None:
        skills = self.service.preset_catalog.list_candidates("alarm_skill", query="右回り")
        self.assertTrue(skills)
        self.assertTrue(all("右回り" in item.display_name for item in skills))
        self.assertTrue(any(str((item.metadata or {}).get("local_image", "")).startswith("catalog-assets/skill-icons/") for item in skills))
        white_factors = self.service.preset_catalog.list_candidates(
            "inheritance_factor",
            filters={"factor_type": "race"},
        )
        self.assertGreater(len(white_factors), 20)
        self.assertTrue(all(item.metadata["factor_type"] == "race" for item in white_factors))
        with self.assertRaises(ValueError):
            self.service.preset_catalog.list_candidates("unknown_kind")

    def test_task_preflight_does_not_require_a_bound_account(self) -> None:
        task = MultiRoundTask(
            task_id="task_without_bound_account",
            name="不绑定账号任务",
            account_id="deleted_or_unrelated_account",
            character_id="100101",
            scenario_id="ura_finals",
            game_support_preset_ready=True,
            max_rounds=1,
        )
        result = self.service.preflight(task)
        self.assertNotIn("任务账号不存在", result.errors)
        self.assertFalse(any("不属于任务账号" in error for error in result.errors))

    def test_completed_training_run_scans_current_meta_factor_uma_without_navigation(self) -> None:
        from uma_assistant.recognition.inventory_scanner import InventoryScanResult

        settings = self.service.settings()
        settings.auto_add_completed_hall = True
        self.service.save_settings(settings)
        task = MultiRoundTask(task_id="task_auto_hall", name="自动殿堂", account_id=self.account_id)
        self.service.save_task(task)
        run_id = self.service.runs.create_pending(task, 1, {"round": 1})
        scan_result = InventoryScanResult(
            scan_type="hall_of_fame",
            account_id=self.account_id,
            records=[
                {
                    "entry_id": "hall_latest",
                    "display_name": "ナリタトップロード",
                    "variant": "[Celestial Road]",
                    "rank": "UF6",
                    "rating": 52155,
                    "scenario": "",
                    "factors": [{"name": "スピード", "stars": 2, "kind": "blue"}],
                    "fingerprint": "",
                    "metadata": {"source": "hall_inheritance_scan"},
                }
            ],
            screens=1,
            stopped_reason="max_cards",
        )
        calls: list[tuple[tuple, dict]] = []

        def fake_scan(*args, **kwargs):
            calls.append((args, kwargs))
            return scan_result

        with patch.object(
            self.service,
            "run_completed_training_hall_scan",
            side_effect=fake_scan,
        ), patch.object(self.service, "run_automatic_library_scan") as navigation_scan:
            report = self.service.complete_training_run(run_id, {"saved": True})
            duplicate = self.service.complete_training_run(run_id, {"saved": True})

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], (self.account_id,))
        self.assertEqual(calls[0][1], {})
        navigation_scan.assert_not_called()
        self.assertEqual(report["auto_hall_scan"]["status"], "completed")
        self.assertEqual(report["auto_hall_scan"]["source"], "training_meta_factor_detail")
        self.assertEqual(report["auto_hall_scan"]["imported"], 1)
        self.assertTrue(duplicate["already_committed"])
        entries = self.service.account_library.list_hall_of_fame(self.account_id)
        self.assertEqual(entries[0].entry_id, "hall_latest")
        self.assertEqual(entries[0].factors[0]["stars"], 2)
        self.assertEqual(self.service.runs.get(run_id)["status"], "committed")

    def test_aborted_run_cannot_be_resurrected_by_late_commit(self) -> None:
        task = self.service.create_task("中止后禁止提交")
        run_id = self.service.runs.create_pending(
            task,
            1,
            {},
            account_id=self.account_id,
        )
        self.service.runs.abort(run_id, "user_stopped")

        committed = self.service.runs.commit(run_id, {"late": True})
        report = self.service.complete_training_run(
            run_id,
            {"late": True},
            trigger_auto_hall_scan=False,
        )

        self.assertFalse(committed)
        self.assertTrue(report["already_aborted"])
        run = self.service.runs.get(run_id)
        assert run is not None
        self.assertEqual(run["status"], "aborted")
        self.assertEqual(run["result_payload"]["reason"], "user_stopped")

    def test_auto_hall_failure_keeps_completed_run_committed(self) -> None:
        settings = self.service.settings()
        settings.auto_add_completed_hall = True
        self.service.save_settings(settings)
        task = MultiRoundTask(task_id="task_auto_fail", name="自动殿堂失败", account_id=self.account_id)
        self.service.save_task(task)
        run_id = self.service.runs.create_pending(task, 1, {})
        with patch.object(self.service, "run_completed_training_hall_scan", side_effect=RuntimeError("scan failed")):
            report = self.service.complete_training_run(run_id, {"saved": True})
        self.assertEqual(report["auto_hall_scan"]["status"], "failed")
        self.assertIn("scan failed", report["auto_hall_scan"]["error"])
        self.assertEqual(self.service.runs.get(run_id)["status"], "committed")

    def test_completed_training_run_skips_hall_scan_when_setting_is_disabled(self) -> None:
        settings = self.service.settings()
        settings.auto_add_completed_hall = False
        self.service.save_settings(settings)
        task = MultiRoundTask(task_id="task_auto_hall_disabled", name="关闭自动殿堂", account_id=self.account_id)
        self.service.save_task(task)
        run_id = self.service.runs.create_pending(task, 1, {})
        with patch.object(self.service, "run_completed_training_hall_scan") as direct_scan:
            report = self.service.complete_training_run(run_id, {"saved": True})
        self.assertEqual(report["auto_hall_scan"], {"status": "disabled"})
        direct_scan.assert_not_called()
        self.assertEqual(self.service.runs.get(run_id)["status"], "committed")

    def test_verified_stamina_use_updates_account_inventory_and_counters(self) -> None:
        self.service.add_stamina_item(StaminaItemStock(self.account_id, "drink", "Drink", 3))
        task = MultiRoundTask(
            task_id="task_stamina",
            name="体力任务",
            account_id=self.account_id,
            stamina_recovery_preset=StaminaRecoveryPreset(
                enabled=True,
                items=[StaminaItemRule("drink", "Drink", priority=1)],
                per_round_limit=1,
                per_batch_limit=2,
            ),
        )
        self.service.save_task(task)
        run_id = self.service.runs.create_pending(task, 1, {"test": True})
        decision = self.service.stamina_workflow.decide(
            task, run_id, 1, current_stamina=10, shortage_detected=True
        )
        pending = self.service.stamina_workflow.begin(task, run_id, 1, decision, stamina_before=10)
        ok, errors = self.service.stamina_workflow.finish(
            pending, stamina_after=60, item_quantity_after=2
        )
        self.assertTrue(ok, errors)
        self.assertEqual(self.service.stamina_inventory.list(self.account_id)[0].quantity, 2)
        self.assertEqual(self.service.stamina_usage.used_counts(task.task_id, 1), (1, 1))

    def test_reserved_backend_blocks_task_start_preflight(self) -> None:
        task = MultiRoundTask(
            task_id="task_reserved",
            name="预留后端",
            account_id=self.account_id,
            execution_target=ExecutionTarget(selection_mode=SelectionMode.FIXED, backend_id="mumu_emulator"),
            character_id="char",
            scenario_id="scenario",
            inheritance_loadout_id="inherit",
        )
        result = self.service.preflight(task)
        self.assertFalse(result.ok)
        self.assertTrue(any("接口待接入" in error for error in result.errors))

    def test_preflight_requires_core_configuration(self) -> None:
        task = MultiRoundTask(task_id="t", name="x", account_id=self.account_id)
        result = self.service.preflight(task)
        self.assertFalse(result.ok)
        self.assertTrue(any("育成马娘" in error for error in result.errors))
        self.assertIn("请先确认支援卡编成已手动完成", result.errors)

    def test_preflight_accepts_manual_game_preparation_without_preset_ids(self) -> None:
        task = MultiRoundTask(
            task_id="task_manual_game_preparation",
            name="手动完成准备",
            account_id=self.account_id,
            character_id="char",
            scenario_id="scenario",
            game_support_preset_ready=True,
        )
        result = self.service.preflight(task)
        self.assertNotIn("请先确认支援卡编成已手动完成", result.errors)
        actions = {
            item["step_id"]: item["action"]
            for item in result.details["preparation_plan"]
        }
        self.assertEqual(
            actions,
            {"inheritance": "skip_manual_complete", "support_cards": "skip_manual_complete"},
        )

    def test_training_plan_always_uses_last_inheritance_without_slot_recall(self) -> None:
        task = MultiRoundTask(
            task_id="task_no_slot_recall",
            name="沿用当前继承",
            account_id=self.account_id,
            character_id="char",
            scenario_id="scenario",
            game_support_preset_ready=True,
        )
        result = self.service.preflight(task)
        self.assertFalse(any("种马编成" in error for error in result.errors))
        inheritance = result.details["preparation_plan"][0]
        self.assertEqual(inheritance["action"], "skip_manual_complete")
        self.assertEqual(inheritance["reason"], "use_last_used_combination")

    def test_catalog_import_requires_confirmation_and_can_rollback(self) -> None:
        package_path = self.temp_path / "catalog-v1.json"
        package_path.write_text(
            json.dumps(
                {
                    "version": "2026.12.29.1",
                    "source": "imported_package",
                    "items": [
                        {"internal_id": "skill_1", "canonical_japanese_name": "スキル一", "category": "skill"}
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        package = load_catalog_package(package_path)
        diff = self.service.catalog.preview(package)
        self.assertEqual(diff.added, ["skill_1"])
        with self.assertRaises(ValueError):
            self.service.catalog.import_package(package, confirm=False)
        self.service.catalog.import_package(package, confirm=True)
        self.assertEqual(self.service.catalog.active_version(), "2026.12.29.1")
        self.assertEqual(self.service.catalog.counts(), {"skill": 1})

    def test_support_card_lookup_recovers_ocr_variants_without_ambiguous_matches(self) -> None:
        package_path = self.temp_path / "support-match-v1.json"
        package_path.write_text(
            json.dumps(
                {
                    "version": "support-match-v1",
                    "source": "imported_package",
                    "items": [
                        {
                            "internal_id": "support_card_1",
                            "canonical_japanese_name": "[Zirkus der Träume] エイシンフラッシュ",
                            "category": "support_card",
                            "metadata": {"title": "[Zirkus der Träume]", "character_name": "エイシンフラッシュ"},
                        },
                        {
                            "internal_id": "support_card_2",
                            "canonical_japanese_name": "[デッド・エンド【通せん坊】] ジャングルポケット",
                            "category": "support_card",
                            "metadata": {"title": "[デッド・エンド【通せん坊】]", "character_name": "ジャングルポケット"},
                        },
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.service.import_catalog_package(package_path, confirm=True)
        self.assertEqual(
            self.service.match_support_card_catalog("[ZirkusderTraume]エイシンフラッシュ").internal_id,
            "support_card_1",
        )
        self.assertEqual(
            self.service.match_support_card_catalog("[テッド・エンド【通せん坊】]ジャングルポケット").internal_id,
            "support_card_2",
        )
        self.assertIsNone(self.service.match_support_card_catalog("[全く別のカード]別のキャラクター"))

    def test_bundled_catalog_seeds_empty_runtime_and_does_not_overwrite_user_update(self) -> None:
        seeded_root = self.temp_path / "seeded-app"
        bundled_path = self.temp_path / "bundled.json"
        bundled_path.write_text(
            json.dumps(
                {
                    "version": "base-1",
                    "source": "bundled_seed",
                    "items": [
                        {"internal_id": "skill_seed", "canonical_japanese_name": "基礎スキル", "category": "skill"}
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        seeded_service = AppService(AppPaths(seeded_root), bundled_catalog_path=bundled_path)
        self.assertEqual(seeded_service.catalog.active_version(), "base-1")
        self.assertEqual(seeded_service.catalog.counts(), {"skill": 1})

        update_path = self.temp_path / "user-update.json"
        update_path.write_text(
            json.dumps(
                {
                    "version": "user-2",
                    "source": "imported_package",
                    "items": [
                        {"internal_id": "skill_user", "canonical_japanese_name": "更新スキル", "category": "skill"}
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        seeded_service.import_catalog_package(update_path, confirm=True)
        restarted = AppService(AppPaths(seeded_root), bundled_catalog_path=bundled_path)
        self.assertEqual(restarted.catalog.active_version(), "user-2")

    def test_new_builtin_catalog_replaces_old_builtin_version(self) -> None:
        seeded_root = self.temp_path / "builtin-upgrade-app"
        version_one = self.temp_path / "builtin-v1.json"
        version_two = self.temp_path / "builtin-v2.json"
        for path, version, item_id in (
            (version_one, "builtin-1", "skill_old"),
            (version_two, "builtin-2", "skill_new"),
        ):
            path.write_text(
                json.dumps(
                    {
                        "version": version,
                        "source": "utools+pure_db",
                        "items": [
                            {
                                "internal_id": item_id,
                                "canonical_japanese_name": "基礎スキル",
                                "category": "skill",
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        AppService(AppPaths(seeded_root), bundled_catalog_path=version_one)
        upgraded = AppService(AppPaths(seeded_root), bundled_catalog_path=version_two)
        self.assertEqual(upgraded.catalog.active_version(), "builtin-2")
        self.assertEqual([item.internal_id for item in upgraded.catalog.list_models("skill")], ["skill_new"])


if __name__ == "__main__":
    unittest.main()
