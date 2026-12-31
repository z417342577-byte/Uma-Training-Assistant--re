from __future__ import annotations

import difflib
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from uma_assistant.engines.skills import SkillOffer
from uma_assistant.recognition.image_analysis import color_ratio
from uma_assistant.recognition.windows_ocr import OcrResult
from uma_assistant.workflows.page_contracts import (
    AlarmDialogPage,
    DescriptionOmissionState,
    PageActionError,
    PageKind,
    SkillSelectionPage,
)
from uma_assistant.workflows.task_module import normalize_task_text
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


@dataclass(frozen=True, slots=True)
class AlarmSkillListLayout:
    """Normalized regions for the compact alarm-skill list (description OFF/ON)."""

    toggle_box: tuple[float, float, float, float] = (0.13, 0.745, 0.09, 0.055)
    skill_points_box: tuple[float, float, float, float] = (0.25, 0.30, 0.20, 0.06)
    list_box: tuple[float, float, float, float] = (0.18, 0.36, 0.28, 0.39)
    name_x_max: float = 0.34
    row_band_ratio: float = 0.055
    green_ratio_threshold: float = 0.24
    off_green_ratio_max: float = 0.05
    neutral_ratio_threshold: float = 0.65


DEFAULT_ALARM_SKILL_LAYOUT = AlarmSkillListLayout()


@dataclass(frozen=True, slots=True)
class AlarmSkillPageSnapshot:
    description_omission: DescriptionOmissionState
    skill_points: int | None
    offers: tuple[SkillOffer, ...] = ()
    offer_rows: tuple["SkillOfferRow", ...] = ()


@dataclass(frozen=True, slots=True)
class SkillOfferRow:
    offer: SkillOffer
    click_point: tuple[float, float]


@dataclass(frozen=True, slots=True)
class _PositionedLine:
    text: str
    compact: str
    normalized: str
    x: float
    y: float
    width: float
    height: float
    cx: float
    cy: float


class TaskPageObserverGuard(Protocol):
    def before_action(self, *, observed_layout_key: str | None = None) -> Any:
        ...


class AlarmSkillCompactReader:
    """Parse the compact alarm skill page after description omission is ON."""

    def __init__(
        self,
        *,
        layout: AlarmSkillListLayout = DEFAULT_ALARM_SKILL_LAYOUT,
        skill_ids_by_name: Mapping[str, str] | None = None,
        fuzzy_name_threshold: float = 0.78,
    ) -> None:
        self.layout = layout
        self.fuzzy_name_threshold = max(0.0, min(1.0, float(fuzzy_name_threshold)))
        self._skill_ids_by_name = {
            normalize_task_text(name): str(skill_id)
            for name, skill_id in (skill_ids_by_name or {}).items()
            if normalize_task_text(name) and str(skill_id or "").strip()
        }

    @staticmethod
    def _box_contains(box: tuple[float, float, float, float], x: float, y: float) -> bool:
        left, top, width, height = box
        return left <= x <= left + width and top <= y <= top + height

    @staticmethod
    def _positioned_lines(ocr: OcrResult) -> list[_PositionedLine]:
        positioned: list[_PositionedLine] = []
        for line in ocr.lines:
            if not line.words:
                continue
            left = min(word.x for word in line.words)
            top = min(word.y for word in line.words)
            right = max(word.x + word.width for word in line.words)
            bottom = max(word.y + word.height for word in line.words)
            compact = re.sub(r"\s+", "", line.text)
            if not compact:
                continue
            positioned.append(
                _PositionedLine(
                    text=line.text,
                    compact=compact,
                    normalized=normalize_task_text(line.text),
                    x=left,
                    y=top,
                    width=max(0.0, right - left),
                    height=max(0.0, bottom - top),
                    cx=(left + right) / 2,
                    cy=(top + bottom) / 2,
                )
            )
        return positioned

    def _resolve_skill_id(self, display_name: str) -> str:
        key = normalize_task_text(display_name)
        if not key:
            return ""
        exact = self._skill_ids_by_name.get(key)
        if exact:
            return exact
        best_id = ""
        best_ratio = 0.0
        for candidate_name, candidate_id in self._skill_ids_by_name.items():
            ratio = difflib.SequenceMatcher(None, key, candidate_name).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best_id = candidate_id
        if best_id and best_ratio >= self.fuzzy_name_threshold:
            return best_id
        return key

    def _description_omission_state(
        self,
        bgr: Any,
        lines: Sequence[_PositionedLine],
        width: float,
        height: float,
    ) -> DescriptionOmissionState:
        green = 0.0
        neutral = 0.0
        if bgr is not None:
            try:
                green = color_ratio(
                    bgr,
                    self.layout.toggle_box,
                    (35, 80, 90),
                    (95, 255, 255),
                )
            except Exception:
                green = 0.0
            try:
                neutral = color_ratio(
                    bgr,
                    self.layout.toggle_box,
                    (0, 0, 150),
                    (180, 80, 255),
                )
            except Exception:
                neutral = 0.0

        # The green active control has far stronger separation than OCR in the
        # captured frames, so it is the primary signal.
        if green >= self.layout.green_ratio_threshold:
            return DescriptionOmissionState.ON

        toggle_parts = [
            line.text
            for line in lines
            if self._box_contains(
                self.layout.toggle_box,
                line.cx / width,
                line.cy / height,
            )
        ]
        toggle_text = normalize_task_text("".join(toggle_parts))
        if "off" in toggle_text:
            return DescriptionOmissionState.OFF
        if "on" in toggle_text:
            return DescriptionOmissionState.ON

        # Low green alone does not prove OFF: overlays, animation frames and
        # missing controls can also be non-green. Require the calibrated neutral
        # OFF baseline when OCR did not provide a usable label.
        if (
            green <= self.layout.off_green_ratio_max
            and neutral >= self.layout.neutral_ratio_threshold
        ):
            return DescriptionOmissionState.OFF
        return DescriptionOmissionState.UNKNOWN

    def _skill_points(
        self,
        lines: Sequence[_PositionedLine],
        width: float,
        height: float,
    ) -> int | None:
        values: list[int] = []
        for line in lines:
            if not self._box_contains(
                self.layout.skill_points_box,
                line.cx / width,
                line.cy / height,
            ):
                continue
            values.extend(int(value) for value in re.findall(r"\d+", line.normalized))
        return max(values) if values else None

    @staticmethod
    def _hint_level(lines: Sequence[_PositionedLine]) -> int:
        for line in lines:
            text = line.normalized
            if "ヒント" not in text and "ヒン ト" not in line.text:
                continue
            if "最大" in text:
                return 5
            match = re.search(r"(?:lv|lv\.)([1-5])", text)
            if match:
                return int(match.group(1))
            digits = re.findall(r"[1-5]", text)
            if digits:
                return int(digits[-1])
        return 0

    @staticmethod
    def _owned(lines: Sequence[_PositionedLine]) -> bool:
        return any(
            marker in line.normalized
            for line in lines
            for marker in ("獲得済", "獲得济", "獲得濟")
        )

    @staticmethod
    def _selected(lines: Sequence[_PositionedLine]) -> bool:
        return any(
            marker in line.normalized
            for line in lines
            for marker in ("選択中", "選択済", "習得予定")
        )

    @staticmethod
    def _price(lines: Sequence[_PositionedLine]) -> int | None:
        for line in lines:
            text = line.normalized
            if any(marker in text for marker in ("ヒント", "獲得", "選択", "習得")):
                continue
            if re.fullmatch(r"\d+", text):
                return int(text)
        return None

    def _offers(
        self,
        lines: Sequence[_PositionedLine],
        width: float,
        height: float,
    ) -> tuple[SkillOffer, ...]:
        return tuple(row.offer for row in self._offer_rows(lines, width, height))

    def _offer_rows(
        self,
        lines: Sequence[_PositionedLine],
        width: float,
        height: float,
    ) -> tuple[SkillOfferRow, ...]:
        in_list = [
            line
            for line in lines
            if self._box_contains(
                self.layout.list_box,
                line.cx / width,
                line.cy / height,
            )
        ]

        def is_name_candidate(line: _PositionedLine) -> bool:
            x_norm = line.x / width
            text = line.normalized
            if not text or len(text) < 2 or x_norm >= self.layout.name_x_max:
                return False
            if re.fullmatch(r"[\d%%.+\-]+", text):
                return False
            if any(
                marker in text
                for marker in (
                    "ヒント",
                    "獲得済",
                    "獲得济",
                    "説明省略",
                    "デフォルト",
                    "昇順",
                )
            ):
                return False
            return True

        name_lines = sorted(
            [line for line in in_list if is_name_candidate(line)],
            key=lambda line: line.cy,
        )
        rows: list[SkillOfferRow] = []
        used_indices: set[int] = set()
        for name_line in name_lines:
            name_index = in_list.index(name_line)
            if name_index in used_indices:
                continue
            used_indices.add(name_index)
            cluster = [
                line
                for index, line in enumerate(in_list)
                if index != name_index
                and abs((line.cy - name_line.cy) / height)
                <= self.layout.row_band_ratio
            ]
            display_name = name_line.compact
            skill_id = self._resolve_skill_id(display_name)
            hint_level = self._hint_level(cluster)
            owned = self._owned(cluster)
            selected = self._selected(cluster)
            price = self._price(cluster)
            available = bool(not owned and price is not None)
            rows.append(
                SkillOfferRow(
                    offer=SkillOffer(
                        skill_id=skill_id,
                        name=display_name,
                        hint_level=hint_level,
                        price=int(price or 0),
                        available=available,
                        owned=owned,
                        selected=selected,
                    ),
                    click_point=(
                        name_line.cx / width,
                        name_line.cy / height,
                    ),
                )
            )
        return tuple(rows)

    def read(self, observation: TaskScreenObservation) -> AlarmSkillPageSnapshot:
        ocr = observation.ocr
        width = float((ocr.image_width if ocr is not None else 0) or observation.captured.width or 1)
        height = float((ocr.image_height if ocr is not None else 0) or observation.captured.height or 1)
        lines = self._positioned_lines(ocr) if ocr is not None and ocr.lines else []
        omission = self._description_omission_state(
            observation.bgr,
            lines,
            width,
            height,
        )
        points = self._skill_points(lines, width, height) if lines else None
        if omission is not DescriptionOmissionState.ON:
            return AlarmSkillPageSnapshot(
                description_omission=omission,
                skill_points=points,
                offers=(),
            )
        offer_rows = self._offer_rows(lines, width, height)
        return AlarmSkillPageSnapshot(
            description_omission=omission,
            skill_points=points,
            offers=tuple(row.offer for row in offer_rows),
            offer_rows=offer_rows,
        )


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
