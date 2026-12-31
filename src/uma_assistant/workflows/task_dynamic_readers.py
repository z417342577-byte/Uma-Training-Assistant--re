from __future__ import annotations

import difflib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from uma_assistant.data.factor_options import SPECIFIED_FACTOR_OPTIONS, specified_factor_option
from uma_assistant.domain.enums import FactorType
from uma_assistant.engines.factors import FactorValue
from uma_assistant.workflows.page_contracts import EvolutionOption
from uma_assistant.workflows.task_module import normalize_task_text
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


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


@dataclass(frozen=True, slots=True)
class _PatchStats:
    mean_rgb: tuple[float, float, float]
    contrast: float
    green_ratio: float = 0.0
    yellow_ratio: float = 0.0

    @property
    def max_channel(self) -> float:
        return max(self.mean_rgb) / 255.0

    @property
    def green_selected(self) -> bool:
        red, green, blue = self.mean_rgb
        return self.green_ratio >= 0.10 or (
            green >= 115 and green > red * 1.12 and green > blue * 1.10
        )


def _positioned_lines(observation: TaskScreenObservation) -> tuple[list[_PositionedLine], float, float]:
    ocr = observation.ocr
    if ocr is None:
        return [], 0.0, 0.0
    width = float(ocr.image_width or observation.captured.width or 1)
    height = float(ocr.image_height or observation.captured.height or 1)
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
    return positioned, width, height


def _patch_stats(
    bgr: Any,
    cx: float,
    cy: float,
    *,
    radius_x: float,
    radius_y: float,
) -> _PatchStats | None:
    if bgr is None:
        return None
    try:
        image_height, image_width = int(bgr.shape[0]), int(bgr.shape[1])
    except (AttributeError, IndexError, TypeError, ValueError):
        return None
    if image_width <= 0 or image_height <= 0:
        return None
    pixel_x = int(round(max(0.0, min(1.0, cx)) * image_width))
    pixel_y = int(round(max(0.0, min(1.0, cy)) * image_height))
    box_radius_x = max(1, int(round(radius_x * image_width)))
    box_radius_y = max(1, int(round(radius_y * image_height)))
    patch = bgr[
        max(0, pixel_y - box_radius_y) : min(image_height, pixel_y + box_radius_y + 1),
        max(0, pixel_x - box_radius_x) : min(image_width, pixel_x + box_radius_x + 1),
    ]
    if getattr(patch, "size", 0) == 0:
        return None
    try:
        pixels = patch.reshape(-1, 3).astype(float)
    except (AttributeError, ValueError):
        return None
    means_bgr = pixels.mean(axis=0)
    luma = 0.114 * pixels[:, 0] + 0.587 * pixels[:, 1] + 0.299 * pixels[:, 2]
    contrast = float((luma.max() - luma.min()) / 255.0)
    red = pixels[:, 2]
    green = pixels[:, 1]
    blue = pixels[:, 0]
    green_ratio = float(
        (
            (green >= 125)
            & (green > red * 1.12)
            & (green > blue * 1.12)
        ).mean()
    )
    yellow_ratio = float(
        (
            (red >= 155)
            & (green >= 105)
            & (blue <= 155)
            & (red > blue + 35)
        ).mean()
    )
    return _PatchStats(
        mean_rgb=(float(means_bgr[2]), float(means_bgr[1]), float(means_bgr[0])),
        contrast=contrast,
        green_ratio=green_ratio,
        yellow_ratio=yellow_ratio,
    )


@dataclass(frozen=True, slots=True)
class AwakeningSelectionSnapshot:
    options: tuple[EvolutionOption, ...]
    click_points: Mapping[str, tuple[float, float]]
    context: str = "awakening"


class AwakeningSelectionReader:
    """Read evolution cards and radio-button state from one awakening page."""

    def __init__(
        self,
        *,
        layout_box: tuple[float, float, float, float] = (0.135, 0.10, 0.31, 0.73),
        radio_x: float = 0.157,
        radio_y_offset: float = 0.046,
        scenario_radio_y_offset: float = -0.036,
        negative_radio_y_offset: float = -0.001,
        min_title_y: float = 0.27,
        min_title_height: float = 0.016,
        max_name_x: float = 0.40,
    ) -> None:
        self.layout_box = layout_box
        self.radio_x = radio_x
        self.radio_y_offset = radio_y_offset
        self.scenario_radio_y_offset = scenario_radio_y_offset
        self.negative_radio_y_offset = negative_radio_y_offset
        self.min_title_y = min_title_y
        self.min_title_height = min_title_height
        self.max_name_x = max_name_x

    @staticmethod
    def _inside(box: tuple[float, float, float, float], x: float, y: float) -> bool:
        left, top, width, height = box
        return left <= x <= left + width and top <= y <= top + height

    @staticmethod
    def _is_negative(text: str) -> bool:
        normalized = normalize_task_text(text)
        return any(marker in normalized for marker in ("進化しない", "進化なし", "进化不"))

    def read(self, observation: TaskScreenObservation) -> AwakeningSelectionSnapshot:
        lines, width, height = _positioned_lines(observation)
        if not lines or width <= 0 or height <= 0:
            return AwakeningSelectionSnapshot((), {})
        all_text = normalize_task_text(
            observation.ocr_text or "".join(line.compact for line in lines)
        )
        scenario_context = "シナリオスキル進化" in all_text
        radio_y_offset = (
            self.scenario_radio_y_offset
            if scenario_context
            else self.radio_y_offset
        )
        candidates: list[_PositionedLine] = []
        for line in lines:
            normalized_x = line.cx / width
            normalized_y = line.cy / height
            if not self._inside(self.layout_box, normalized_x, normalized_y):
                continue
            if normalized_y < self.min_title_y:
                continue
            if line.x / width < 0.16 or line.x / width > self.max_name_x:
                continue
            if line.height / height < self.min_title_height:
                continue
            candidates.append(line)

        options: list[EvolutionOption] = []
        click_points: dict[str, tuple[float, float]] = {}
        seen: set[str] = set()
        for line in sorted(candidates, key=lambda item: item.cy):
            raw_key = normalize_task_text(line.compact).strip("!！。・")
            if not raw_key:
                continue
            unique_key = raw_key
            duplicate_index = 2
            while unique_key in seen:
                unique_key = f"{raw_key}#{duplicate_index}"
                duplicate_index += 1
            negative = self._is_negative(line.text)
            state = "enabled"
            radio_y = line.cy / height + (
                self.negative_radio_y_offset if negative else radio_y_offset
            )
            stats = _patch_stats(
                observation.bgr,
                self.radio_x,
                radio_y,
                radius_x=0.012,
                radius_y=0.012,
            )
            if stats is not None:
                if stats.contrast < 0.08:
                    continue
                state = "selected" if stats.green_selected else "enabled"
            elif "選択中" in line.normalized or "選択済" in line.normalized:
                state = "selected"
            seen.add(unique_key)
            options.append(
                EvolutionOption(
                    key=unique_key,
                    label=line.compact,
                    state=state,
                    is_negative=negative,
                )
            )
            click_points[unique_key] = (self.radio_x, radio_y)
        return AwakeningSelectionSnapshot(
            tuple(options),
            click_points,
            context="scenario" if scenario_context else "awakening",
        )


@dataclass(frozen=True, slots=True)
class FactorSelectionOption:
    factor_id: str
    name: str
    selectable: bool
    selected: bool
    click_point: tuple[float, float]


class FactorSelectionReader:
    """Read selectable completion factors and radio-button availability."""

    # Calibrated fallback for the fixed five-row blue / five-row pink selector.
    # OCR on a scaled client may omit a visible radio label; geometry still lets
    # the adapter make a safe availability decision from the radio image.
    FALLBACK_GRID: Mapping[str, tuple[float, float]] = {
        "blue_speed": (0.201, 0.188),
        "blue_stamina": (0.324, 0.188),
        "blue_power": (0.201, 0.267),
        "blue_guts": (0.324, 0.267),
        "blue_wisdom": (0.201, 0.344),
        "pink_turf": (0.201, 0.427),
        "pink_dirt": (0.324, 0.427),
        "pink_short": (0.201, 0.512),
        "pink_mile": (0.324, 0.512),
        "pink_medium": (0.201, 0.591),
        "pink_long": (0.324, 0.591),
        "pink_nige": (0.201, 0.671),
        "pink_senko": (0.324, 0.671),
        "pink_sashi": (0.201, 0.750),
        "pink_oikomi": (0.324, 0.750),
    }

    def __init__(
        self,
        *,
        layout_box: tuple[float, float, float, float] = (0.135, 0.10, 0.31, 0.70),
        checkbox_x_offset: float = -0.021,
        checkbox_y_offset: float = 0.006,
        minimum_radio_brightness: float = 0.67,
    ) -> None:
        self.layout_box = layout_box
        self.checkbox_x_offset = checkbox_x_offset
        self.checkbox_y_offset = checkbox_y_offset
        self.minimum_radio_brightness = minimum_radio_brightness
        self._keys: list[tuple[str, str]] = []
        for option in SPECIFIED_FACTOR_OPTIONS:
            for value in (option.name, *option.aliases):
                key = normalize_task_text(value)
                if key:
                    self._keys.append((key, option.factor_id))

    @staticmethod
    def _inside(box: tuple[float, float, float, float], x: float, y: float) -> bool:
        left, top, width, height = box
        return left <= x <= left + width and top <= y <= top + height

    def _match_factor_id(self, text: str) -> str:
        compact = normalize_task_text(text).lstrip("0o〇○◎●")
        if not compact:
            return ""
        best_id = ""
        best_score = 0.0
        for key, factor_id in self._keys:
            if key in compact or compact in key:
                score = 1.0
            else:
                score = difflib.SequenceMatcher(None, compact, key).ratio()
            if score > best_score:
                best_score = score
                best_id = factor_id
        return best_id if best_score >= 0.72 else ""

    def read(self, observation: TaskScreenObservation) -> tuple[FactorSelectionOption, ...]:
        lines, width, height = _positioned_lines(observation)
        if not lines or width <= 0 or height <= 0:
            return ()
        found: dict[str, FactorSelectionOption] = {}
        for line in lines:
            x_norm = line.cx / width
            y_norm = line.cy / height
            if not self._inside(self.layout_box, x_norm, y_norm):
                continue
            factor_id = self._match_factor_id(line.text)
            if not factor_id or factor_id in found:
                continue
            option = specified_factor_option(factor_id)
            if option is None:
                continue
            stats = _patch_stats(
                observation.bgr,
                line.x / width + self.checkbox_x_offset,
                y_norm + self.checkbox_y_offset,
                radius_x=0.006,
                radius_y=0.006,
            )
            if stats is None:
                selectable = True
                selected = False
            else:
                selectable = stats.max_channel >= self.minimum_radio_brightness
                selected = stats.green_selected
            found[factor_id] = FactorSelectionOption(
                factor_id=factor_id,
                name=option.name,
                selectable=bool(selectable or selected),
                selected=selected,
                click_point=(x_norm, y_norm),
            )
        for option in SPECIFIED_FACTOR_OPTIONS:
            if option.factor_id in found:
                continue
            click_point = self.FALLBACK_GRID.get(option.factor_id)
            if click_point is None:
                continue
            checkbox_x = 0.158 if click_point[0] < 0.26 else 0.285
            stats = _patch_stats(
                observation.bgr,
                checkbox_x,
                click_point[1] + self.checkbox_y_offset,
                radius_x=0.006,
                radius_y=0.006,
            )
            if stats is None:
                continue
            selectable = stats.max_channel >= self.minimum_radio_brightness
            selected = stats.green_selected
            found[option.factor_id] = FactorSelectionOption(
                factor_id=option.factor_id,
                name=option.name,
                selectable=bool(selectable or selected),
                selected=selected,
                click_point=click_point,
            )
        return tuple(
            found[option.factor_id]
            for option in SPECIFIED_FACTOR_OPTIONS
            if option.factor_id in found
        )


@dataclass(frozen=True, slots=True)
class RegainedFactorSnapshot:
    mode: str
    candidate_id: str
    title: str
    factors: tuple[FactorValue, ...]
    row_keys: tuple[str, ...]


class RegainedFactorReader:
    """Read one regained-factor screen without scrolling or clicking."""

    STAR_X_POSITIONS = (0.376, 0.394, 0.412)

    def __init__(
        self,
        *,
        layout_box: tuple[float, float, float, float] = (0.135, 0.14, 0.31, 0.64),
        factor_ids_by_name: Mapping[str, str] | None = None,
    ) -> None:
        self.layout_box = layout_box
        self._factor_ids_by_name = {
            normalize_task_text(name): str(factor_id).strip()
            for name, factor_id in (factor_ids_by_name or {}).items()
            if normalize_task_text(name) and str(factor_id or "").strip()
        }

    @staticmethod
    def _inside(box: tuple[float, float, float, float], x: float, y: float) -> bool:
        left, top, width, height = box
        return left <= x <= left + width and top <= y <= top + height

    @staticmethod
    def _clean_name(text: str) -> tuple[str, str]:
        compact = re.sub(r"\s+", "", text).strip()
        compact = re.sub(r"^[0-9]+[^0-9A-Za-zぁ-んァ-ヶ一-龯ー]+", "", compact)
        compact = re.sub(r"^[^0-9A-Za-zぁ-んァ-ヶ一-龯ー]+", "", compact)
        compact = re.sub(r"^[0Oo〇○◎●]+", "", compact)
        compact = re.sub(r"指定$", "", compact)
        compact = re.sub(r"トレーナーアビリティ$", "", compact)
        return compact, normalize_task_text(compact)

    @staticmethod
    def _candidate_from_lines(lines: Sequence[_PositionedLine]) -> tuple[str, str]:
        for line in lines:
            compact = line.compact
            match = re.search(r"再獲得因子(\d+)", compact)
            if match:
                number = match.group(1)
                return f"regained_{number}", compact
            if "元因子" in compact:
                return "original", compact
        return "", ""

    def _factor_id(self, name: str, normalized_key: str) -> str:
        mapped = self._factor_ids_by_name.get(normalized_key)
        if mapped:
            return mapped
        option = specified_factor_option(name)
        if option is not None:
            return option.factor_id
        best_id = ""
        best_score = 0.0
        for key, factor_id in self._factor_ids_by_name.items():
            score = difflib.SequenceMatcher(None, normalized_key, key).ratio()
            if score > best_score:
                best_score = score
                best_id = factor_id
        if best_id and best_score >= 0.78:
            return best_id
        return normalized_key

    @staticmethod
    def _factor_type(observation: TaskScreenObservation, y_norm: float) -> FactorType:
        stats = _patch_stats(
            observation.bgr,
            0.25,
            y_norm,
            radius_x=0.025,
            radius_y=0.008,
        )
        if stats is None:
            return FactorType.WHITE
        red, green, blue = stats.mean_rgb
        if blue > red + 28 and blue > green + 8:
            return FactorType.BLUE
        if red > green + 28 and blue > green + 20:
            return FactorType.PINK
        if green > red + 14 and green > blue + 20:
            return FactorType.GREEN
        return FactorType.WHITE

    def _stars(self, observation: TaskScreenObservation, y_norm: float) -> int:
        count = 0
        for x_norm in self.STAR_X_POSITIONS:
            stats = _patch_stats(
                observation.bgr,
                x_norm,
                y_norm,
                radius_x=0.008,
                radius_y=0.010,
            )
            if stats is None:
                continue
            if stats.yellow_ratio >= 0.06:
                count += 1
        return count

    def read(self, observation: TaskScreenObservation) -> RegainedFactorSnapshot:
        lines, width, height = _positioned_lines(observation)
        if not lines or width <= 0 or height <= 0:
            return RegainedFactorSnapshot("unknown", "", "", (), ())
        candidate_id, title = self._candidate_from_lines(lines)
        all_text = normalize_task_text(observation.ocr_text or "".join(line.compact for line in lines))
        if "因子選択確認" in all_text or "この因子で確定してよろしいですか" in all_text:
            mode = "confirm"
        elif candidate_id:
            mode = "selection"
        elif "獲得する因子" in all_text:
            mode = "entry"
        else:
            mode = "unknown"

        factors: list[FactorValue] = []
        keys: list[str] = []
        seen: set[str] = set()
        if mode not in {"selection", "confirm"}:
            return RegainedFactorSnapshot(mode, candidate_id, title, (), ())
        for line in sorted(lines, key=lambda item: item.cy):
            x_norm = line.cx / width
            y_norm = line.cy / height
            if not self._inside(self.layout_box, x_norm, y_norm):
                continue
            if line.x / width < 0.14 or line.x / width > 0.325:
                continue
            if any(
                marker in line.normalized
                for marker in (
                    "因子一覧",
                    "因子確定",
                    "獲得する因子",
                    "この因子",
                    "確定後",
                    "トレーナーアビリティ",
                )
            ):
                continue
            display_name, key = self._clean_name(line.text)
            if len(key) < 2 or key in seen:
                continue
            stars = self._stars(observation, y_norm)
            factor_type = self._factor_type(observation, y_norm)
            seen.add(key)
            keys.append(key)
            factors.append(
                FactorValue(
                    factor_id=self._factor_id(display_name, key),
                    name=display_name,
                    factor_type=factor_type,
                    level=max(1, stars) if factor_type is FactorType.WHITE else 1,
                    stars=stars,
                    source="current",
                )
            )
        return RegainedFactorSnapshot(
            mode=mode,
            candidate_id=candidate_id,
            title=title,
            factors=tuple(factors),
            row_keys=tuple(keys),
        )
