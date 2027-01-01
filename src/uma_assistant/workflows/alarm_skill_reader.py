from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from uma_assistant.engines.skills import SkillOffer
from uma_assistant.recognition.skill_learning import LearningCollector
from uma_assistant.recognition.skill_refiner import SkillNameRefiner, skill_name_key
from uma_assistant.workflows.page_contracts import (
    AlarmDialogPage,
    DescriptionOmissionState,
    PageActionError,
    PageKind,
    SkillSelectionPage,
)
from uma_assistant.workflows.skill_dynamic_state_resolver import SkillDynamicStateResolver
from uma_assistant.workflows.skill_identity_resolver import SkillIdentityResolver
from uma_assistant.workflows.skill_list_row_parser import (
    DEFAULT_ALARM_SKILL_LAYOUT,
    AlarmSkillListLayout,
    ParsedSkillListPage,
    parse_skill_list_page,
)
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


def _skill_name_key(value: object) -> str:
    """Fold the fixed OCR normalization before strict skill matching."""

    return skill_name_key(value)


@dataclass(frozen=True, slots=True)
class AlarmSkillPageSnapshot:
    description_omission: DescriptionOmissionState
    skill_points: int | None
    offers: tuple[SkillOffer, ...] = ()
    offer_rows: tuple["SkillOfferRow", ...] = ()
    decide_enabled: bool = False


@dataclass(frozen=True, slots=True)
class SkillOfferRow:
    offer: SkillOffer
    click_point: tuple[float, float]
    select_point: tuple[float, float] = (0.0, 0.0)
    select_enabled: bool = False


@dataclass(slots=True)
class SkillAcquireReport:
    """Outcome of one ending/alarm skill batch after skipping optional misses."""

    requested_ids: tuple[str, ...] = ()
    selected_ids: tuple[str, ...] = ()
    skipped: dict[str, str] = field(default_factory=dict)
    reached_edge: bool = False
    search_direction: str = ""


class TaskPageObserverGuard(Protocol):
    def before_action(self, *, observed_layout_key: str | None = None) -> Any:
        ...


class AlarmSkillCompactReader:
    """Compatibility entry composing row parsing, identity and dynamic state."""

    def __init__(
        self,
        *,
        layout: AlarmSkillListLayout = DEFAULT_ALARM_SKILL_LAYOUT,
        skill_ids_by_name: Mapping[str, str] | None = None,
        ocr_engine: Any | None = None,
        ocr_work_dir: str | Path | None = None,
        event_log: Any | None = None,
        name_refiner: SkillNameRefiner | None = None,
        name_refiner_shadow: bool = False,
        learning_collector: LearningCollector | None = None,
    ) -> None:
        self.layout = layout
        self.ocr_engine = ocr_engine
        self.ocr_work_dir = Path(ocr_work_dir) if ocr_work_dir else None
        self.event_log = event_log
        self.name_refiner = name_refiner
        self.name_refiner_shadow = bool(name_refiner_shadow)
        self.learning_collector = learning_collector
        self.identity_resolver = SkillIdentityResolver(
            skill_ids_by_name=skill_ids_by_name,
            name_refiner=name_refiner,
            name_refiner_shadow=name_refiner_shadow,
            learning_collector=learning_collector,
            event_log=event_log,
        )
        self.dynamic_state_resolver = SkillDynamicStateResolver(
            layout=layout,
            ocr_engine=ocr_engine,
            ocr_work_dir=ocr_work_dir,
            event_log=event_log,
        )

    def set_target_skill_ids(self, skill_ids: Iterable[str]) -> None:
        """Retain the handler-facing hook; target-set matching is intentionally disabled."""

        del skill_ids

    def _resolve_skill_id(self, display_name: str) -> str:
        return self.identity_resolver.resolve_name(display_name)

    def create_scan_session(self):
        from uma_assistant.workflows.skill_list_scan import SkillListScanSession

        return SkillListScanSession(
            layout=self.layout,
            identity_resolver=self.identity_resolver,
            dynamic_state_resolver=self.dynamic_state_resolver,
        )

    def read(self, observation: TaskScreenObservation) -> AlarmSkillPageSnapshot:
        parsed = parse_skill_list_page(observation, layout=self.layout)
        points = self.dynamic_state_resolver.resolve_skill_points(
            observation,
            parsed,
        )
        if parsed.description_omission is not DescriptionOmissionState.ON:
            return AlarmSkillPageSnapshot(
                description_omission=parsed.description_omission,
                skill_points=points,
                offers=(),
                offer_rows=(),
            )
        self.dynamic_state_resolver.begin_frame()
        offer_rows = self._resolve_offer_rows(observation, parsed)
        return AlarmSkillPageSnapshot(
            description_omission=parsed.description_omission,
            skill_points=points,
            offers=tuple(row.offer for row in offer_rows),
            offer_rows=offer_rows,
            decide_enabled=parsed.decide_enabled,
        )

    def _resolve_offer_rows(
        self,
        observation: TaskScreenObservation,
        parsed: ParsedSkillListPage,
    ) -> tuple[SkillOfferRow, ...]:
        rows: list[SkillOfferRow] = []
        for candidate in parsed.rows:
            button_available = bool(
                not candidate.owned_if_present
                and candidate.button_active_if_present
            )
            identity = self.identity_resolver.resolve(
                candidate,
                observation if button_available else None,
                allow_refinement=button_available,
            )
            state = self.dynamic_state_resolver.resolve_row(
                candidate,
                identity,
                observation,
                width=parsed.width,
                height=parsed.height,
            )
            rows.append(
                SkillOfferRow(
                    offer=state.offer,
                    click_point=state.click_point,
                    select_point=state.select_point,
                    select_enabled=state.select_enabled,
                )
            )
        return tuple(rows)


class AlarmSkillSelectionPage:
    """Typed alarm skill page backed by observation, clicks and stable refresh."""

    page_kind = PageKind.SKILL_SELECTION

    def __init__(
        self,
        observation: TaskScreenObservation,
        *,
        reader: AlarmSkillCompactReader,
        observer: TaskPageObserverGuard,
        click_description_toggle: Callable[[], None],
        refresh_stable_page: Callable[[], SkillSelectionPage],
        acquire_skills: Callable[[tuple[str, ...]], AlarmDialogPage],
        leave_skill_page: Callable[[], AlarmDialogPage],
    ) -> None:
        self.observation = observation
        self.reader = reader
        self.observer = observer
        self._click_description_toggle = click_description_toggle
        self._refresh_stable_page = refresh_stable_page
        self._acquire_skills = acquire_skills
        self._leave_skill_page = leave_skill_page
        self._apply_snapshot(reader.read(observation))

    def _apply_snapshot(self, snapshot: AlarmSkillPageSnapshot) -> None:
        self.description_omission = snapshot.description_omission
        self.skill_points = snapshot.skill_points
        self.offers = snapshot.offers

    def enable_description_omission(self) -> SkillSelectionPage:
        self.observer.before_action()
        self._click_description_toggle()
        refreshed = self._refresh_stable_page()
        if refreshed.page_kind != PageKind.SKILL_SELECTION:
            raise PageActionError("切换说明省略后未停留在技能学习页面")
        return refreshed

    def acquire(self, skill_ids: Sequence[str]) -> AlarmDialogPage:
        self.observer.before_action()
        return self._acquire_skills(tuple(str(skill_id) for skill_id in skill_ids))

    def leave_without_learning(self) -> AlarmDialogPage:
        self.observer.before_action()
        return self._leave_skill_page()
