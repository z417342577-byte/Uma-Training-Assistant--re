from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

from uma_assistant.domain.enums import InheritanceSetupMode


class PreparationAction(str, Enum):
    CONFIGURE = "configure"
    SKIP_MANUAL_COMPLETE = "skip_manual_complete"
    RECALL_FORMATION_SLOT = "recall_formation_slot"


@dataclass(frozen=True, slots=True)
class TrainingPreparationStep:
    step_id: str
    label: str
    action: PreparationAction
    preset_id: str
    reason: str
    manual_completed: bool
    set_index: int | None = None
    slot_index: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "label": self.label,
            "action": self.action.value,
            "preset_id": self.preset_id,
            "reason": self.reason,
            "manual_completed": self.manual_completed,
            "set_index": self.set_index,
            "slot_index": self.slot_index,
        }


def build_training_preparation_plan(task) -> list[TrainingPreparationStep]:
    """Build deterministic in-game preparation decisions for a training task."""
    setup_mode = str(
        getattr(task, "inheritance_setup_mode", InheritanceSetupMode.LAST_USED.value)
        or InheritanceSetupMode.LAST_USED.value
    ).strip()
    support_manual = bool(task.game_support_preset_ready)
    if setup_mode == InheritanceSetupMode.FORMATION_SLOT.value:
        try:
            set_index = int(task.inheritance_set_index)
        except (TypeError, ValueError):
            set_index = 0
        try:
            slot_index = int(task.inheritance_slot_index)
        except (TypeError, ValueError):
            slot_index = 0
        inheritance_step = TrainingPreparationStep(
            step_id="inheritance",
            label="种马预设",
            action=PreparationAction.RECALL_FORMATION_SLOT,
            preset_id=f"set{set_index}:slot{slot_index}",
            reason="recall_saved_formation_slot",
            manual_completed=False,
            set_index=set_index,
            slot_index=slot_index,
        )
    else:
        inheritance_step = TrainingPreparationStep(
            step_id="inheritance",
            label="种马预设",
            action=PreparationAction.SKIP_MANUAL_COMPLETE,
            preset_id="",
            reason="use_last_used_combination",
            manual_completed=True,
        )
    return [
        inheritance_step,
        TrainingPreparationStep(
            step_id="support_cards",
            label="支援卡编成",
            action=PreparationAction.SKIP_MANUAL_COMPLETE if support_manual else PreparationAction.CONFIGURE,
            preset_id=str(task.support_loadout_id or "").strip(),
            reason="manual_preset_ready" if support_manual else "configure_in_preparation",
            manual_completed=support_manual,
        ),
    ]


def executable_training_preparation_steps(task) -> list[TrainingPreparationStep]:
    """Return only steps that still require automated in-game configuration."""
    return [
        step
        for step in build_training_preparation_plan(task)
        if step.action in {PreparationAction.CONFIGURE, PreparationAction.RECALL_FORMATION_SLOT}
    ]
