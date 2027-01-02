from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from uma_assistant.engines.factors import FactorCandidate
from uma_assistant.engines.skills import SkillOffer


class PageActionError(RuntimeError):
    """Raised by a page adapter when its safe action cannot be completed."""


class PageKind:
    HOME = "home"
    HOME_MENU = "home_menu"
    TRAINING_PREPARATION = "training_preparation"
    SCENARIO_SELECT = "scenario_select"
    TRAINING_CHARACTER_SELECT = "training_character_select"
    SUPPORT_CONFIRMATION = "support_confirmation"
    INHERITANCE_FORMATION = "inheritance_formation"
    TRAINING_OPENING_SKIP = "training_opening_skip"
    RACE_SCHEDULE_RECALL_CONFIRM = "race_schedule_recall_confirm"
    FINAL_CONFIRM = "final_confirm"
    TRAINER_ABILITY_SETTINGS = "trainer_ability_settings"
    AUTO_PLAN_DIALOG = "auto_plan_dialog"
    TRAINING_START = "training_start"
    TRAINING_ACTIVE = "training_active"
    TRAINING_MAIN = "training_main"
    TRAINING_OBSERVING = "training_observing"
    TP_SHORTAGE_PROMPT = "tp_shortage_prompt"
    TP_RECOVERY_LIST = "tp_recovery_list"
    TP_QUANTITY_CONFIRM = "tp_quantity_confirm"
    COMPLETION_CONFIRM = "completion_confirm"
    COMPLETION_POPUP = "completion_popup"
    HOT_SPRING_EVENT = "hot_spring_event"
    AWAKENING_SELECTION = "awakening_selection"
    AWAKENING_CONFIRM = "awakening_confirm"
    EVOLUTION_RESULT_ANIMATION = "evolution_result_animation"
    FACTOR_CONFIRM = "factor_confirm"
    FACTOR_SELECTION = "factor_selection"
    ALARM_FAILURE = "alarm_failure"
    ALARM_DIALOG = "alarm_dialog"
    ALARM_REMATCH_FIRST = "alarm_rematch_first"
    SKILL_SELECTION = "skill_selection"
    SKILL_SET_SELECTION = "skill_set_selection"
    SKILL_SET_ACQUIRE_CONFIRM = "skill_set_acquire_confirm"
    SKILL_ACQUIRE_CONFIRM = "skill_acquire_confirm"
    SKILL_ACQUIRE_COMPLETE = "skill_acquire_complete"
    UMA_DETAIL = "uma_detail"
    TITLE_POPUP = "title_popup"
    RESULT_REWARD = "result_reward"
    EVENT_REWARD = "event_reward"
    REGAINED_FACTOR_SELECTION = "regained_factor_selection"


class TaskPage(Protocol):
    page_kind: str


class TaskPageSource(Protocol):
    """Return the currently observed, strongly typed game page."""

    def current_page(self) -> TaskPage:
        ...

    def wait_for_actionable_page(self, active_page_kinds: Collection[str]) -> TaskPage:
        """Block without full observation until a non-active page is actionable."""
        ...


@dataclass(frozen=True, slots=True)
class EvolutionOption:
    key: str
    label: str = ""
    state: str = "enabled"
    is_negative: bool = False


class DescriptionOmissionState(str, Enum):
    ON = "on"
    OFF = "off"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class CompletionActions:
    continue_available: bool
    home_available: bool


class TpShortagePromptPage(TaskPage, Protocol):
    def open_recovery_list(self) -> "TpRecoveryListPage":
        ...


class TpRecoveryListPage(TaskPage, Protocol):
    def use_item_once(self, item_name: str) -> "TpQuantityConfirmPage":
        ...

    def close(self) -> TaskPage:
        ...


class TpQuantityConfirmPage(TaskPage, Protocol):
    def confirm_one(self) -> TpRecoveryListPage:
        ...


class TrainingStartPage(TaskPage, Protocol):
    def click_start(self) -> TaskPage:
        ...


class HomePage(TaskPage, Protocol):
    def enter_training(self) -> TaskPage:
        ...


class PreparationStepPage(TaskPage, Protocol):
    def continue_with_current(self) -> TaskPage:
        ...


class InheritanceFormationPage(TaskPage, Protocol):
    def continue_with_current(self) -> TaskPage:
        ...


class TrainingOpeningSkipPage(TaskPage, Protocol):
    def skip_opening(self) -> TaskPage:
        """Advance the opening story and confirm event shortening."""
        ...


class RaceScheduleRecallConfirmPage(TaskPage, Protocol):
    def confirm_schedule_recall(self) -> TaskPage:
        """Confirm preset race schedule recall and close its completion notice."""
        ...


class HotSpringEventPage(TaskPage, Protocol):
    def start_super_skip(self) -> TaskPage:
        """Click SKIP OFF twice to enter super-skip and resume the game Auto flow."""
        ...


class FinalConfirmPage(TrainingStartPage, Protocol):
    auto_setting_on: bool | None

    def open_trainer_ability_settings(self) -> "TrainerAbilitySettingsPage":
        ...


class TrainerAbilitySettingsPage(TaskPage, Protocol):
    def confirm_default(self) -> FinalConfirmPage:
        """Confirm the game's current default abilities and duration."""
        ...


class AutoEntryPage(TaskPage, Protocol):
    auto_entry_visible: bool | None
    auto_running: bool | None

    def open_auto_plan(self) -> "AutoPlanDialogPage":
        ...


class AutoEntryAdvancePage(TaskPage, Protocol):
    def advance_toward_auto_entry(self) -> TaskPage:
        """Perform one explicitly safe page action toward the Auto entry."""
        ...


class TrainingMainPage(AutoEntryPage, Protocol):
    pass


class AutoPlanDialogPage(TaskPage, Protocol):
    def start_default_auto_plan(self) -> TaskPage:
        """Start Auto with the already selected game plan without changing it."""
        ...


class AwakeningSelectionPage(TaskPage, Protocol):
    evolution_options: Sequence[EvolutionOption]
    context: str

    def select_evolution_option(self, option_key: str) -> None:
        ...

    def select_no_evolution(self) -> bool:
        """Select 進化しない for every evolution group and report whether one was found."""
        ...

    def submit(self) -> TaskPage:
        ...


class AwakeningConfirmPage(TaskPage, Protocol):
    def confirm(self) -> TaskPage:
        """Confirm evolution and advance any tap-through result animation."""
        ...


class EvolutionResultAnimationPage(TaskPage, Protocol):
    def advance(self) -> TaskPage:
        """Tap through the evolved-skill result banner."""
        ...


class CompletionConfirmPage(TaskPage, Protocol):
    def open_specified_factor(self) -> "FactorConfirmPage":
        ...

    def open_ending_skills(self) -> "EndingSkillPage":
        ...

    def confirm_completion(self) -> TaskPage:
        """Leave completion confirmation and return the actually observed next page."""
        ...


class FactorConfirmPage(TaskPage, Protocol):
    def open_factor_selection(self) -> "FactorSelectionPage":
        ...

    def confirm(self) -> TaskPage:
        ...


class FactorSelectionPage(TaskPage, Protocol):
    def is_factor_selectable(self, factor_id: str) -> bool:
        ...

    def select_factor(self, factor_id: str) -> FactorConfirmPage:
        ...


class EndingSkillPage(TaskPage, Protocol):
    skill_points: int | None
    offers: Sequence[SkillOffer]

    def acquire(self, skill_ids: Sequence[str]) -> "EndingSkillPage":
        """Learn in one batch, dismiss acquired-skill popups, and return stable page."""
        ...

    def open_skill_set_selection(self) -> "SkillSetSelectionPage":
        """Open the game's preset skill-set selection dialog."""

        ...

    def back_to_completion_confirm(self) -> CompletionConfirmPage:
        ...


class SkillSetSelectionPage(TaskPage, Protocol):
    def acquire_preset_group(self, group_number: int) -> "SkillSetAcquireConfirmPage":
        """Locate the numbered preset group and open its acquisition confirmation."""

        ...

    def close(self) -> EndingSkillPage:
        """Close the preset-group dialog and return to the ending-skill page."""

        ...


class SkillSetAcquireConfirmPage(TaskPage, Protocol):
    def confirm_acquire(self) -> TaskPage:
        """Confirm and finish the one-click preset-group acquisition."""

        ...


class AlarmFailurePage(TaskPage, Protocol):
    def open_alarm_dialog(self) -> "AlarmDialogPage":
        ...

    def continue_without_rematch(self) -> TaskPage:
        """Click 次へ beside コンティニュー and resume the in-game Auto flow."""
        ...


class AlarmDialogPage(TaskPage, Protocol):
    def open_skill_page(self) -> "SkillSelectionPage":
        ...

    def rematch(self) -> TaskPage:
        ...

    def cancel(self) -> TaskPage:
        """Dismiss the alarm dialog without consuming another alarm clock."""
        ...


class SkillSelectionPage(TaskPage, Protocol):
    skill_points: int | None
    description_omission: DescriptionOmissionState
    offers: Sequence[SkillOffer]

    def enable_description_omission(self) -> "SkillSelectionPage":
        """Check viewport, toggle description omission ON, wait stable, reread."""
        ...

    def acquire(self, skill_ids: Sequence[str]) -> AlarmDialogPage:
        """Learn in one batch, dismiss acquired-skill popups, and return dialog."""
        ...

    def leave_without_learning(self) -> AlarmDialogPage:
        ...


class SkillAcquireConfirmPage(TaskPage, Protocol):
    def confirm_acquire(self) -> "SkillAcquireCompletePage":
        ...


class SkillAcquireCompletePage(TaskPage, Protocol):
    def close(self) -> TaskPage:
        ...


class AdvanceableSettlementPage(TaskPage, Protocol):
    def action_kind(self) -> str:
        ...

    def wait_until_action_ready(self) -> bool:
        ...

    def advance(self) -> TaskPage:
        ...


class CompletionPopupPage(TaskPage, Protocol):
    def completion_actions(self) -> CompletionActions:
        ...

    def continue_training(self) -> TaskPage:
        """Click もう一度育成する; normally returns SCENARIO_SELECT for a fresh round."""
        ...

    def return_home(self) -> TaskPage:
        """Click ホームへ and return the observed home page."""
        ...


class RegainedFactorPage(TaskPage, Protocol):
    def scan_candidates(self) -> Sequence[FactorCandidate]:
        ...

    def select_candidate(self, candidate_id: str) -> TaskPage:
        ...
