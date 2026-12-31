from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from uma_assistant.domain.enums import FactorType, NoItemPolicy, StaminaTriggerMode
from uma_assistant.domain.models import StaminaItemRule, StaminaItemStock, StaminaRecoveryPreset
from uma_assistant.engines.factors import (
    FactorCandidate,
    FactorTarget,
    FactorValue,
    StarRequirement,
    evaluate_factor_candidates,
    select_specified_factor,
    select_best_factor_candidate,
)
from uma_assistant.engines.schedule import RaceEntry, ScheduleSlot, build_schedule_plan
from uma_assistant.engines.skills import SkillOffer, SkillRule, plan_ending_stage, plan_retry_purchases
from uma_assistant.engines.stamina import DecisionAction, decide_stamina_recovery, verify_stamina_use


class SkillEngineTests(unittest.TestCase):
    def test_retry_prefers_hint_level_five_then_user_order(self) -> None:
        offers = [
            SkillOffer("lv4_high", "Lv4 High", hint_level=4, price=100),
            SkillOffer("lv5_low", "Lv5 Low", hint_level=5, price=140),
            SkillOffer("lv5_high", "Lv5 High", hint_level=5, price=120),
            SkillOffer("owned", "Owned", hint_level=5, price=10, owned=True),
        ]
        plan = plan_retry_purchases(offers, ["lv5_high", "lv5_low", "lv4_high", "owned"], 260)
        self.assertEqual([item.skill_id for item in plan.selected], ["lv5_high", "lv5_low"])
        self.assertEqual(plan.remaining_points, 0)
        self.assertEqual(plan.skipped_reason["owned"], "already_owned")
        self.assertEqual(plan.skipped_reason["lv4_high"], "insufficient_points")

    def test_retry_uses_four_priority_groups_without_order_inside_group(self) -> None:
        offers = [
            SkillOffer("tier1_b", "Tier 1 B", hint_level=5, price=80),
            SkillOffer("tier1_a", "Tier 1 A", hint_level=5, price=70),
            SkillOffer("tier1_lv4", "Tier 1 Lv4", hint_level=4, price=60),
            SkillOffer("tier2_lv5", "Tier 2 Lv5", hint_level=5, price=50),
        ]
        first = plan_retry_purchases(
            offers,
            {"tier2_lv5": 2, "tier1_b": 1, "tier1_lv4": 1, "tier1_a": 1},
            400,
        )
        reversed_mapping = plan_retry_purchases(
            offers,
            {"tier1_a": 1, "tier1_lv4": 1, "tier1_b": 1, "tier2_lv5": 2},
            400,
        )
        expected = ["tier1_a", "tier1_b", "tier1_lv4", "tier2_lv5"]
        self.assertEqual([item.skill_id for item in first.selected], expected)
        self.assertEqual(
            [item.skill_id for item in reversed_mapping.selected],
            expected,
        )

    def test_ending_stage_reserves_points_for_priority_targets_before_upgrade(self) -> None:
        offers = [
            SkillOffer("base", "Base", 1, 0, owned=True),
            SkillOffer("upgrade", "Upgrade", 1, 100),
            SkillOffer("new_skill", "New", 1, 80),
        ]
        rules = [
            SkillRule("new_skill", priority=1, stage_level=2, kind="purchase"),
            SkillRule("upgrade", priority=2, stage_level=2, kind="upgrade", upgrade_from_id="base"),
        ]
        plan = plan_ending_stage(offers, rules, 130, stage_level=2)
        self.assertEqual([item.skill_id for item in plan.selected], ["new_skill"])
        self.assertEqual(plan.remaining_points, 50)
        self.assertEqual(plan.skipped_reason["upgrade"], "reserved_or_insufficient_points")

    def test_ending_upgrade_uses_surplus_after_reserve(self) -> None:
        offers = [
            SkillOffer("base", "Base", 1, 0, owned=True),
            SkillOffer("upgrade", "Upgrade", 1, 60),
        ]
        rules = [SkillRule("upgrade", priority=1, stage_level=2, kind="upgrade", upgrade_from_id="base")]
        plan = plan_ending_stage(offers, rules, 100, stage_level=2, higher_priority_reserve=30)
        self.assertEqual([item.skill_id for item in plan.selected], ["upgrade"])
        self.assertEqual(plan.remaining_points, 40)
        self.assertEqual(plan.reserved_points, 30)

    def test_visible_double_circle_allows_upgrade_when_base_is_not_listed(self) -> None:
        rules = [
            SkillRule(
                "winter_double",
                priority=1,
                stage_level=2,
                kind="upgrade",
                upgrade_from_id="winter_single",
            )
        ]

        enough = plan_ending_stage(
            [SkillOffer("winter_double", "各ウマ娘◎", 5, 66)],
            rules,
            89,
            stage_level=2,
        )
        insufficient = plan_ending_stage(
            [SkillOffer("winter_double", "各ウマ娘◎", 5, 66)],
            rules,
            2,
            stage_level=2,
        )
        completed = plan_ending_stage(
            [SkillOffer("winter_double", "各ウマ娘◎", 5, 66, owned=True)],
            rules,
            89,
            stage_level=2,
        )

        self.assertEqual([item.skill_id for item in enough.selected], ["winter_double"])
        self.assertEqual(enough.remaining_points, 23)
        self.assertEqual(insufficient.selected, [])
        self.assertEqual(
            insufficient.skipped_reason["winter_double"],
            "reserved_or_insufficient_points",
        )
        self.assertEqual(completed.selected, [])
        self.assertEqual(completed.skipped_reason["winter_double"], "already_owned")

    def test_ending_stage_separates_insufficient_points_from_disabled_button(self) -> None:
        purchase_rules = [
            SkillRule("purchase", priority=1, stage_level=1, kind="purchase")
        ]
        insufficient = plan_ending_stage(
            [
                SkillOffer(
                    "purchase",
                    "冬ウマ娘○",
                    5,
                    120,
                    select_enabled=False,
                )
            ],
            purchase_rules,
            89,
            stage_level=1,
        )
        disabled = plan_ending_stage(
            [
                SkillOffer(
                    "purchase",
                    "冬ウマ娘○",
                    5,
                    66,
                    select_enabled=False,
                )
            ],
            purchase_rules,
            89,
            stage_level=1,
        )
        upgrade_rules = [
            SkillRule(
                "winter_double",
                priority=1,
                stage_level=1,
                kind="upgrade",
                upgrade_from_id="winter_single",
            )
        ]
        upgrade_disabled = plan_ending_stage(
            [
                SkillOffer(
                    "winter_double",
                    "冬ウマ娘◎",
                    5,
                    66,
                    select_enabled=False,
                )
            ],
            upgrade_rules,
            89,
            stage_level=1,
        )

        self.assertEqual(insufficient.skipped_reason["purchase"], "insufficient_points")
        self.assertEqual(disabled.skipped_reason["purchase"], "button_disabled")
        self.assertEqual(
            upgrade_disabled.skipped_reason["winter_double"],
            "button_disabled",
        )

    def test_specified_factor_falls_back_when_primary_aptitude_is_below_a(self) -> None:
        fallback = select_specified_factor(
            "pink_turf",
            "blue_speed",
            primary_factor_type="pink",
            secondary_factor_type="blue",
            aptitude_grades={"芝": "B"},
        )
        self.assertTrue(fallback.fallback_used)
        self.assertEqual(fallback.selected_priority, 2)
        self.assertEqual(fallback.selected_factor_id, "blue_speed")
        self.assertEqual(fallback.selected_name, "スピード")
        self.assertIn("aptitude_below_a", fallback.skipped_reasons[0])

        primary_ok = select_specified_factor(
            "pink_turf",
            "blue_speed",
            primary_factor_type="pink",
            secondary_factor_type="blue",
            aptitude_grades={"pink_turf": "A"},
        )
        self.assertFalse(primary_ok.fallback_used)
        self.assertEqual(primary_ok.selected_factor_id, "pink_turf")
        self.assertEqual(primary_ok.selected_priority, 1)

        blue_primary = select_specified_factor(
            "blue_stamina",
            "pink_long",
            aptitude_grades={},
        )
        self.assertEqual(blue_primary.selected_factor_id, "blue_stamina")
        self.assertFalse(blue_primary.fallback_used)

        no_fallback = select_specified_factor(
            "pink_long",
            "pink_sashi",
            aptitude_grades={"長距離": "B", "差し": "C"},
        )
        self.assertFalse(no_fallback.has_selection)
        self.assertEqual(no_fallback.selected_priority, 0)


class FactorEngineTests(unittest.TestCase):
    def test_parent_factor_never_satisfies_target(self) -> None:
        candidate = FactorCandidate(
            "candidate",
            factors=[],
            parent_factors=[FactorValue("speed_spark", "Speed Spark", FactorType.WHITE, level=4, source="parent")],
        )
        target = FactorTarget("speed_spark", "Speed Spark", priority=1, min_count=1, min_level=3)
        evaluation = evaluate_factor_candidates([candidate], [target])[0]
        self.assertFalse(evaluation.meets_target)
        self.assertIn("white:speed_spark", evaluation.misses)

    def test_best_candidate_respects_hard_star_requirements(self) -> None:
        candidates = [
            FactorCandidate(
                "high_white_bad_stars",
                factors=[
                    FactorValue("speed_spark", "Speed Spark", FactorType.WHITE, level=4),
                    FactorValue("pink_a", "Pink A", FactorType.PINK, stars=1),
                ],
            ),
            FactorCandidate(
                "balanced",
                factors=[
                    FactorValue("speed_spark", "Speed Spark", FactorType.WHITE, level=3),
                    FactorValue("pink_a", "Pink A", FactorType.PINK, stars=3),
                    FactorValue("green_a", "Green A", FactorType.GREEN, stars=2),
                ],
            ),
        ]
        targets = [FactorTarget("speed_spark", "Speed Spark", priority=1, min_level=3)]
        stars = [StarRequirement(FactorType.PINK, 3), StarRequirement(FactorType.GREEN, 2)]
        best, meets = select_best_factor_candidate(candidates, targets, star_requirements=stars)
        self.assertIsNotNone(best)
        self.assertEqual(best.candidate_id, "balanced")
        self.assertTrue(meets)

    def test_no_eligible_candidate_returns_none_and_false(self) -> None:
        candidates = [FactorCandidate("c", [FactorValue("pink", "Pink", FactorType.PINK, stars=1)])]
        best, meets = select_best_factor_candidate(
            candidates,
            [],
            star_requirements=[StarRequirement(FactorType.PINK, 3)],
        )
        self.assertIsNone(best)
        self.assertFalse(meets)

    def test_star_requirement_can_match_specific_factor_id(self) -> None:
        candidate = FactorCandidate(
            "candidate",
            factors=[
                FactorValue("pink_turf", "芝", FactorType.PINK, stars=3),
            ],
        )
        matched = evaluate_factor_candidates(
            [candidate],
            [],
            star_requirements=[
                StarRequirement(FactorType.PINK, 2, factor_id="pink_turf")
            ],
        )[0]
        self.assertTrue(matched.eligible)
        self.assertTrue(matched.meets_target)

        mismatched = evaluate_factor_candidates(
            [candidate],
            [],
            star_requirements=[
                StarRequirement(FactorType.PINK, 2, factor_id="pink_dirt")
            ],
        )[0]
        self.assertFalse(mismatched.eligible)
        self.assertIn("factor:pink:pink_dirt", mismatched.misses)

    def test_duplicate_current_color_factor_invalidates_candidate(self) -> None:
        candidate = FactorCandidate(
            "candidate",
            factors=[
                FactorValue("pink_turf", "芝", FactorType.PINK, stars=3),
                FactorValue("pink_dirt", "ダート", FactorType.PINK, stars=2),
            ],
        )
        evaluation = evaluate_factor_candidates(
            [candidate],
            [],
            star_requirements=[StarRequirement(FactorType.PINK, 2)],
        )[0]
        self.assertFalse(evaluation.eligible)
        self.assertIn("duplicate_color:pink", evaluation.misses)


class ScheduleEngineTests(unittest.TestCase):
    def test_mandatory_target_is_preserved(self) -> None:
        slot = ScheduleSlot(1, 6, "first")
        plan = build_schedule_plan(
            preset_entries=[RaceEntry(slot, "extra", mandatory=False)],
            existing_entries=[],
            mandatory_entries=[RaceEntry(slot, "target", mandatory=True)],
            known_race_ids={"target", "extra"},
        )
        self.assertEqual([(a.action, a.race_id) for a in plan.actions], [("set", "target")])
        self.assertEqual(len(plan.protected_conflicts), 1)
        self.assertEqual(plan.protected_conflicts[0].race_id, "extra")

    def test_unavailable_extra_race_is_skipped_without_stopping(self) -> None:
        slot = ScheduleSlot(1, 7, "second")
        plan = build_schedule_plan(
            preset_entries=[RaceEntry(slot, "blocked")],
            existing_entries=[],
            mandatory_entries=[],
            known_race_ids={"blocked"},
            unavailable_race_ids={"blocked"},
        )
        self.assertEqual(len(plan.skipped_conflicts), 1)
        self.assertEqual(plan.skipped_conflicts[0].reason, "unavailable_or_conflict")
        self.assertEqual(plan.actions, [])

    def test_extra_existing_race_is_removed(self) -> None:
        slot = ScheduleSlot(2, 3, "first")
        plan = build_schedule_plan(
            preset_entries=[],
            existing_entries=[RaceEntry(slot, "old")],
            mandatory_entries=[],
            known_race_ids={"old"},
        )
        self.assertEqual([(a.action, a.race_id) for a in plan.actions], [("remove", None)])


class StaminaEngineTests(unittest.TestCase):
    def test_shortage_uses_highest_priority_authorized_item(self) -> None:
        now = datetime(2026, 12, 29, tzinfo=timezone.utc)
        preset = StaminaRecoveryPreset(
            enabled=True,
            items=[
                StaminaItemRule("small", "Small", priority=20),
                StaminaItemRule("large", "Large", priority=1),
            ],
            per_round_limit=2,
            per_batch_limit=3,
        )
        stock = [
            StaminaItemStock("a", "small", "Small", 5),
            StaminaItemStock("a", "large", "Large", 2),
        ]
        decision = decide_stamina_recovery(
            preset, stock, current_stamina=10, shortage_detected=True, round_used=0, batch_used=0, now=now
        )
        self.assertEqual(decision.action, DecisionAction.USE_ITEM)
        self.assertEqual(decision.item_id, "large")
        self.assertEqual(decision.quantity, 1)

    def test_minimum_stock_and_expiry_are_respected(self) -> None:
        now = datetime(2026, 12, 29, tzinfo=timezone.utc)
        preset = StaminaRecoveryPreset(
            enabled=True,
            items=[
                StaminaItemRule("expired", "Expired", priority=1),
                StaminaItemRule("reserved", "Reserved", priority=2),
                StaminaItemRule("usable", "Usable", priority=3),
            ],
            minimum_stock_keep=2,
            no_item_policy=NoItemPolicy.STOP_BATCH,
        )
        stock = [
            StaminaItemStock("a", "expired", "Expired", 5, expires_at=now - timedelta(days=1)),
            StaminaItemStock("a", "reserved", "Reserved", 2),
            StaminaItemStock("a", "usable", "Usable", 3),
        ]
        decision = decide_stamina_recovery(
            preset, stock, current_stamina=0, shortage_detected=True, round_used=0, batch_used=0, now=now
        )
        self.assertEqual(decision.item_id, "usable")

    def test_no_item_policy_stops_batch(self) -> None:
        preset = StaminaRecoveryPreset(enabled=True, items=[], no_item_policy=NoItemPolicy.STOP_BATCH)
        decision = decide_stamina_recovery(
            preset, [], current_stamina=0, shortage_detected=True, round_used=0, batch_used=0
        )
        self.assertEqual(decision.action, DecisionAction.STOP_BATCH)
        self.assertEqual(decision.reason, "no_authorized_item")

    def test_threshold_requires_explicit_auto_stop_permission(self) -> None:
        preset = StaminaRecoveryPreset(
            enabled=True,
            trigger_mode=StaminaTriggerMode.THRESHOLD,
            stamina_threshold=30,
            items=[StaminaItemRule("large", "Large")],
            allow_temporarily_stop_auto=False,
        )
        stock = [StaminaItemStock("a", "large", "Large", 2)]
        decision = decide_stamina_recovery(
            preset, stock, current_stamina=20, shortage_detected=False, round_used=0, batch_used=0
        )
        self.assertEqual(decision.action, DecisionAction.PAUSE)
        self.assertEqual(decision.reason, "threshold_requires_auto_stop_permission")

    def test_verification_requires_increased_stamina_and_decreased_inventory(self) -> None:
        ok, errors = verify_stamina_use(
            stamina_before=20, stamina_after=70, item_quantity_before=3, item_quantity_after=2
        )
        self.assertTrue(ok)
        self.assertEqual(errors, [])
        ok, errors = verify_stamina_use(
            stamina_before=20, stamina_after=20, item_quantity_before=3, item_quantity_after=3
        )
        self.assertFalse(ok)
        self.assertIn("stamina_not_increased", errors)
        self.assertIn("item_quantity_mismatch", errors)


if __name__ == "__main__":
    unittest.main()
