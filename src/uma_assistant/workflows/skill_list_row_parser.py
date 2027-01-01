from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Sequence

from uma_assistant.recognition.image_analysis import color_ratio
from uma_assistant.recognition.windows_ocr import OcrResult
from uma_assistant.workflows.page_contracts import DescriptionOmissionState
from uma_assistant.workflows.task_module import normalize_task_text
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


_MIN_CREDIBLE_SKILL_PRICE = 10
_ENABLED_GREEN_HSV_LOWER = (30, 80, 140)
_ENABLED_GREEN_HSV_UPPER = (85, 255, 255)


class SkillRowCandidateStatus(str, Enum):
    """Processing state carried by immutable OCR row candidates."""

    CANDIDATE_READ = "candidate_read"
    IDENTITY_CONFIRMED = "identity_confirmed"
    DYNAMIC_UNCONFIRMED = "dynamic_unconfirmed"


@dataclass(frozen=True, slots=True)
class AlarmSkillListLayout:
    """Normalized regions for the compact alarm-skill list (description OFF/ON)."""

    toggle_box: tuple[float, float, float, float] = (0.13, 0.745, 0.09, 0.055)
    skill_points_box: tuple[float, float, float, float] = (0.25, 0.30, 0.20, 0.06)
    skill_points_digits_box: tuple[float, float, float, float] = (0.335, 0.30, 0.115, 0.06)
    skill_points_ocr_scales: tuple[float, ...] = (3.0, 4.0)
    skill_points_mask_ocr_scales: tuple[float, ...] = (3.0, 4.0)
    list_box: tuple[float, float, float, float] = (0.18, 0.36, 0.28, 0.39)
    select_button_x: float = 0.4155
    select_button_y_offset: float = 0.0195
    select_button_box_width: float = 0.018
    select_button_box_height: float = 0.036
    select_green_ratio_threshold: float = 0.25
    select_min_y: float = 0.395
    select_max_y: float = 0.742
    decide_button_box: tuple[float, float, float, float] = (0.24, 0.805, 0.105, 0.06)
    decide_green_ratio_threshold: float = 0.22
    name_x_max: float = 0.34
    row_band_ratio: float = 0.055
    row_price_left: float = 0.335
    row_price_center_y_offset: float = -0.026
    row_price_width: float = 0.100
    row_price_height: float = 0.075
    row_price_ocr_scale: float = 3.0
    max_row_price_fallbacks: int = 1
    green_ratio_threshold: float = 0.24
    off_green_ratio_max: float = 0.05
    neutral_ratio_threshold: float = 0.65


DEFAULT_ALARM_SKILL_LAYOUT = AlarmSkillListLayout()


@dataclass(frozen=True, slots=True)
class PositionedOcrLine:
    text: str
    compact: str
    normalized: str
    x: float
    y: float
    width: float
    height: float
    cx: float
    cy: float


@dataclass(frozen=True, slots=True)
class SkillListRowCandidate:
    """Parsed OCR row before identity or dynamic field refinement."""

    raw_text: str
    normalized_text: str
    compact_text: str
    x: float
    y: float
    width: float
    height: float
    row_index: int
    row_center_y: float
    select_point: tuple[float, float]
    price_if_present: int | None
    hint_level_if_present: int
    owned_if_present: bool
    selected_if_present: bool
    button_active_if_present: bool
    status: SkillRowCandidateStatus = SkillRowCandidateStatus.CANDIDATE_READ


@dataclass(frozen=True, slots=True)
class ParsedSkillListPage:
    description_omission: DescriptionOmissionState
    skill_points_if_present: int | None
    decide_enabled: bool
    rows: tuple[SkillListRowCandidate, ...]
    lines: tuple[PositionedOcrLine, ...]
    width: float
    height: float


def positioned_ocr_lines(ocr: OcrResult | None) -> list[PositionedOcrLine]:
    if ocr is None:
        return []
    positioned: list[PositionedOcrLine] = []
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
            PositionedOcrLine(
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


def box_contains(box: tuple[float, float, float, float], x: float, y: float) -> bool:
    left, top, width, height = box
    return left <= x <= left + width and top <= y <= top + height


def description_omission_state(
    bgr: Any | None,
    lines: Sequence[PositionedOcrLine],
    width: float,
    height: float,
    *,
    layout: AlarmSkillListLayout = DEFAULT_ALARM_SKILL_LAYOUT,
) -> DescriptionOmissionState:
    green = 0.0
    neutral = 0.0
    if bgr is not None:
        try:
            green = color_ratio(
                bgr,
                layout.toggle_box,
                (35, 80, 90),
                (95, 255, 255),
            )
        except Exception:
            green = 0.0
        try:
            neutral = color_ratio(
                bgr,
                layout.toggle_box,
                (0, 0, 150),
                (180, 80, 255),
            )
        except Exception:
            neutral = 0.0

    if green >= layout.green_ratio_threshold:
        return DescriptionOmissionState.ON

    toggle_parts = [
        line.text
        for line in lines
        if box_contains(layout.toggle_box, line.cx / width, line.cy / height)
    ]
    toggle_text = normalize_task_text("".join(toggle_parts))
    if "off" in toggle_text:
        return DescriptionOmissionState.OFF
    if "on" in toggle_text:
        return DescriptionOmissionState.ON

    if (
        green <= layout.off_green_ratio_max
        and neutral >= layout.neutral_ratio_threshold
    ):
        return DescriptionOmissionState.OFF
    return DescriptionOmissionState.UNKNOWN


def direct_skill_points(
    lines: Sequence[PositionedOcrLine],
    width: float,
    height: float,
    *,
    layout: AlarmSkillListLayout = DEFAULT_ALARM_SKILL_LAYOUT,
) -> int | None:
    values: list[int] = []
    for line in lines:
        if not box_contains(layout.skill_points_box, line.cx / width, line.cy / height):
            continue
        values.extend(int(value) for value in re.findall(r"\d+", line.normalized))
    return max(values) if values else None


def has_skill_points_label(
    lines: Sequence[PositionedOcrLine],
    width: float,
    height: float,
    *,
    layout: AlarmSkillListLayout = DEFAULT_ALARM_SKILL_LAYOUT,
) -> bool:
    for line in lines:
        if not box_contains(layout.skill_points_box, line.cx / width, line.cy / height):
            continue
        if any(
            marker in line.normalized
            for marker in ("スキルpt", "skillpt", "スキルポイント")
        ):
            return True
    return False


def hint_level(lines: Sequence[PositionedOcrLine]) -> int:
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


def owned(lines: Sequence[PositionedOcrLine]) -> bool:
    return any(
        marker in line.normalized
        for line in lines
        for marker in ("獲得済", "獲得济", "獲得濟")
    )


def selected(lines: Sequence[PositionedOcrLine]) -> bool:
    return any(
        marker in line.normalized
        for line in lines
        for marker in ("選択中", "選択済", "習得予定")
    )


def price(lines: Sequence[PositionedOcrLine]) -> int | None:
    prices: list[int] = []
    for line in lines:
        text = line.normalized
        if any(marker in text for marker in ("ヒント", "獲得", "選択", "習得")):
            continue
        if re.fullmatch(r"\d+", text):
            value = int(text)
            if value >= _MIN_CREDIBLE_SKILL_PRICE:
                prices.append(value)
    return max(prices) if prices else None


def select_button_active(
    bgr: Any | None,
    select_point: tuple[float, float],
    *,
    layout: AlarmSkillListLayout = DEFAULT_ALARM_SKILL_LAYOUT,
) -> bool:
    if bgr is None:
        return True
    x, y = select_point
    box_width = layout.select_button_box_width
    box_height = layout.select_button_box_height
    box = (
        max(0.0, x - box_width / 2),
        max(0.0, y - box_height / 2),
        box_width,
        box_height,
    )
    try:
        ratio = color_ratio(
            bgr,
            box,
            _ENABLED_GREEN_HSV_LOWER,
            _ENABLED_GREEN_HSV_UPPER,
        )
    except Exception:
        return False
    return ratio >= layout.select_green_ratio_threshold


def decide_button_enabled(
    bgr: Any | None,
    *,
    layout: AlarmSkillListLayout = DEFAULT_ALARM_SKILL_LAYOUT,
) -> bool:
    if bgr is None:
        return True
    try:
        ratio = color_ratio(
            bgr,
            layout.decide_button_box,
            _ENABLED_GREEN_HSV_LOWER,
            _ENABLED_GREEN_HSV_UPPER,
        )
    except Exception:
        return False
    return ratio >= layout.decide_green_ratio_threshold


def parse_skill_list_rows(
    lines: Sequence[PositionedOcrLine],
    width: float,
    height: float,
    bgr: Any | None = None,
    *,
    layout: AlarmSkillListLayout = DEFAULT_ALARM_SKILL_LAYOUT,
) -> tuple[SkillListRowCandidate, ...]:
    in_list = [
        line
        for line in lines
        if box_contains(layout.list_box, line.cx / width, line.cy / height)
    ]

    def is_name_candidate(line: PositionedOcrLine) -> bool:
        x_norm = line.x / width
        text = line.normalized
        if not text or len(text) < 2 or x_norm >= layout.name_x_max:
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
    rows: list[SkillListRowCandidate] = []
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
            and abs((line.cy - name_line.cy) / height) <= layout.row_band_ratio
        ]
        select_point = (
            layout.select_button_x,
            min(1.0, name_line.cy / height + layout.select_button_y_offset),
        )
        if not (layout.select_min_y <= select_point[1] <= layout.select_max_y):
            continue
        row_owned = owned(cluster)
        rows.append(
            SkillListRowCandidate(
                raw_text=name_line.text,
                normalized_text=name_line.normalized,
                compact_text=name_line.compact,
                x=name_line.x,
                y=name_line.y,
                width=name_line.width,
                height=name_line.height,
                row_index=len(rows),
                row_center_y=float(name_line.cy),
                select_point=select_point,
                price_if_present=price(cluster),
                hint_level_if_present=hint_level(cluster),
                owned_if_present=row_owned,
                selected_if_present=selected(cluster),
                button_active_if_present=(
                    not row_owned and select_button_active(bgr, select_point, layout=layout)
                ),
            )
        )
    return tuple(rows)


def parse_skill_list_page(
    observation: TaskScreenObservation,
    *,
    layout: AlarmSkillListLayout = DEFAULT_ALARM_SKILL_LAYOUT,
) -> ParsedSkillListPage:
    ocr = observation.ocr
    width = float(
        (ocr.image_width if ocr is not None else 0)
        or observation.captured.width
        or 1
    )
    height = float(
        (ocr.image_height if ocr is not None else 0)
        or observation.captured.height
        or 1
    )
    lines = positioned_ocr_lines(ocr)
    omission = description_omission_state(
        observation.bgr,
        lines,
        width,
        height,
        layout=layout,
    )
    points = direct_skill_points(lines, width, height, layout=layout) if lines else None
    rows = (
        parse_skill_list_rows(
            lines,
            width,
            height,
            observation.bgr,
            layout=layout,
        )
        if omission is DescriptionOmissionState.ON
        else ()
    )
    return ParsedSkillListPage(
        description_omission=omission,
        skill_points_if_present=points,
        decide_enabled=decide_button_enabled(observation.bgr, layout=layout),
        rows=rows,
        lines=tuple(lines),
        width=width,
        height=height,
    )
