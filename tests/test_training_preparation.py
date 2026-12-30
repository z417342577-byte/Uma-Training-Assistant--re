from __future__ import annotations

import unittest

from uma_assistant.domain.enums import InheritanceSetupMode
from uma_assistant.domain.models import MultiRoundTask
from uma_assistant.workflows.training_preparation import (
    PreparationAction,
    build_training_preparation_plan,
    executable_training_preparation_steps,
)


class TrainingPreparationPlanTests(unittest.TestCase):
    def test_last_used_combination_skips_inheritance_and_manual_support(self) -> None:
        task = MultiRoundTask(
            task_id="task_manual_preparation",
            name="手动准备",
            support_loadout_id="",
            inheritance_setup_mode=InheritanceSetupMode.LAST_USED.value,
            game_support_preset_ready=True,
        )
        plan = build_training_preparation_plan(task)
        self.assertEqual([step.step_id for step in plan], ["inheritance", "support_cards"])
        self.assertTrue(all(step.action is PreparationAction.SKIP_MANUAL_COMPLETE for step in plan))
        self.assertEqual(plan[0].reason, "use_last_used_combination")
        self.assertEqual(plan[1].reason, "manual_preset_ready")
        self.assertEqual(executable_training_preparation_steps(task), [])

    def test_formation_slot_recalls_exact_saved_set_and_slot(self) -> None:
        task = MultiRoundTask(
            task_id="task_recall_slot",
            name="编成一览呼出",
            inheritance_setup_mode=InheritanceSetupMode.FORMATION_SLOT.value,
            inheritance_set_index=3,
            inheritance_slot_index=4,
            game_support_preset_ready=True,
        )
        plan = build_training_preparation_plan(task)
        inheritance = plan[0]
        self.assertEqual(inheritance.action, PreparationAction.RECALL_FORMATION_SLOT)
        self.assertEqual(inheritance.reason, "recall_saved_formation_slot")
        self.assertEqual(inheritance.preset_id, "set3:slot4")
        self.assertEqual((inheritance.set_index, inheritance.slot_index), (3, 4))
        self.assertFalse(inheritance.manual_completed)
        self.assertEqual([step.step_id for step in executable_training_preparation_steps(task)], ["inheritance"])

    def test_unchecked_step_remains_in_automated_preparation(self) -> None:
        task = MultiRoundTask(
            task_id="task_mixed_preparation",
            name="混合准备",
            support_loadout_id="support_preset",
            inheritance_setup_mode=InheritanceSetupMode.LAST_USED.value,
            game_support_preset_ready=False,
        )
        plan = {step.step_id: step for step in build_training_preparation_plan(task)}
        self.assertEqual(plan["inheritance"].action, PreparationAction.SKIP_MANUAL_COMPLETE)
        self.assertEqual(plan["support_cards"].action, PreparationAction.CONFIGURE)
        self.assertEqual(plan["support_cards"].preset_id, "support_preset")
        executable = executable_training_preparation_steps(task)
        self.assertEqual([step.step_id for step in executable], ["support_cards"])


if __name__ == "__main__":
    unittest.main()
