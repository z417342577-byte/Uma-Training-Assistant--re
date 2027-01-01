from __future__ import annotations

import difflib
import re
import tempfile
import unicodedata
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from PIL import Image

from uma_assistant.engines.skills import SkillOffer
from uma_assistant.recognition.image_analysis import color_ratio, load_bgr
from uma_assistant.recognition.windows_ocr import OcrResult
from uma_assistant.workflows.page_contracts import (
    AlarmDialogPage,
    DescriptionOmissionState,
    PageActionError,
    PageKind,
    SkillSelectionPage,
)
from uma_assistant.workflows.task_module import normalize_task_text
from uma_assistant.workflows.task_page_classifier import match_key
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


_OCR_CHARACTER_NORMALIZATION = str.maketrans(
    {
        "〇": "○",
        "●": "○",
        "◯": "○",
        "カ": "力",
    }
)
_OCR_PHRASE_NORMALIZATION = (("各ウマ娘", "冬ウマ娘"),)


def _skill_name_key(value: object) -> str:
    """Fold common OCR variants before exact or fuzzy skill matching."""

    key = match_key(value).translate(_OCR_CHARACTER_NORMALIZATION)
    for source, target in _OCR_PHRASE_NORMALIZATION:
        key = key.replace(source, target)
    return key


@dataclass(frozen=True, slots=True)
class AlarmSkillListLayout:
    """Normalized regions for the compact alarm-skill list (description OFF/ON)."""

    toggle_box: tuple[float, float, float, float] = (0.13, 0.745, 0.09, 0.055)
    skill_points_box: tuple[float, float, float, float] = (0.25, 0.30, 0.20, 0.06)
    # The full-image OCR merges the green label and the orange number into one
    # line and can drop the digits entirely. Re-read only the numeric area to
    # the right of the label with a dedicated crop and upscale.
    skill_points_digits_box: tuple[float, float, float, float] = (0.335, 0.30, 0.115, 0.06)
    # Fixed frames avoid the OCR blind spot seen around 2.81x; 3x and 4x
    # complement each other across 1280x720 to 2560x1440 captures.
    skill_points_ocr_scales: tuple[float, ...] = (3.0, 4.0)
    skill_points_mask_ocr_scales: tuple[float, ...] = (3.0, 4.0)
    list_box: tuple[float, float, float, float] = (0.18, 0.36, 0.28, 0.39)
    select_button_x: float = 0.4155
    select_button_y_offset: float = 0.0195
    select_button_box_width: float = 0.018
    select_button_box_height: float = 0.036
    select_green_ratio_threshold: float = 0.25
    # Rows near the top/bottom list edges can be clipped or covered by the
    # fixed bottom toolbar. Clicking their computed center can hit the 昇順 /
    # 降順 sort button instead of the + button, so only expose rows whose +
    # center is safely inside the unobstructed list viewport.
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
    row_name_left: float = 0.18
    row_name_center_y_offset: float = 0.0
    row_name_width: float = 0.17
    row_name_height: float = 0.046
    row_name_ocr_scale: float = 3.0
    max_row_name_fallbacks: int = 1
    green_ratio_threshold: float = 0.24
    off_green_ratio_max: float = 0.05
    neutral_ratio_threshold: float = 0.65


DEFAULT_ALARM_SKILL_LAYOUT = AlarmSkillListLayout()

# Bright green enabled controls (skill + button, enabled 決定 button).
_ENABLED_GREEN_HSV_LOWER = (30, 80, 140)
_ENABLED_GREEN_HSV_UPPER = (85, 255, 255)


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
        fuzzy_name_margin: float = 0.05,
        relaxed_fuzzy_name_threshold: float = 0.58,
        relaxed_fuzzy_margin: float = 0.15,
        target_relaxed_name_threshold: float = 0.55,
        target_relaxed_margin: float = 0.15,
        ocr_engine: Any | None = None,
        ocr_work_dir: str | Path | None = None,
        event_log: Any | None = None,
    ) -> None:
        self.layout = layout
        self.fuzzy_name_threshold = max(0.0, min(1.0, float(fuzzy_name_threshold)))
        self.fuzzy_name_margin = max(0.0, min(1.0, float(fuzzy_name_margin)))
        self.relaxed_fuzzy_name_threshold = max(
            0.0,
            min(1.0, float(relaxed_fuzzy_name_threshold)),
        )
        self.relaxed_fuzzy_margin = max(0.0, min(1.0, float(relaxed_fuzzy_margin)))
        self.target_relaxed_name_threshold = max(
            0.0,
            min(1.0, float(target_relaxed_name_threshold)),
        )
        self.target_relaxed_margin = max(0.0, min(1.0, float(target_relaxed_margin)))
        self.ocr_engine = ocr_engine
        self.ocr_work_dir = Path(ocr_work_dir) if ocr_work_dir else None
        self.event_log = event_log
        self._focused_observation: TaskScreenObservation | None = None
        self._focused_attempted = False
        self._focused_points: int | None = None
        self._skill_ids_by_name = {
            _skill_name_key(name): str(skill_id)
            for name, skill_id in (skill_ids_by_name or {}).items()
            if _skill_name_key(name) and str(skill_id or "").strip()
        }
        self._row_price_fallbacks = 0
        self._row_price_cache: dict[str, int] = {}
        self._row_name_fallbacks = 0
        self._focused_row_name_cache: dict[str, str] = {}
        self._focused_row_name_failures: dict[str, int] = {}
        self._target_skill_ids: set[str] = set()
        self._target_skill_candidates: list[tuple[str, str]] = []

    def set_target_skill_ids(self, skill_ids: Iterable[str]) -> None:
        normalized = {
            str(skill_id or "").strip()
            for skill_id in (skill_ids or ())
            if str(skill_id or "").strip()
        }
        if normalized == self._target_skill_ids:
            return
        self._target_skill_ids = normalized
        self._target_skill_candidates = [
            (candidate_name, candidate_id)
            for candidate_name, candidate_id in self._skill_ids_by_name.items()
            if candidate_id in self._target_skill_ids
        ]
        self._focused_row_name_cache.clear()
        self._focused_row_name_failures.clear()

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

    def _resolve_skill_id(
        self,
        display_name: str,
        *,
        allow_relaxed: bool = True,
    ) -> str:
        key = _skill_name_key(display_name)
        if not key:
            return ""
        exact = self._skill_ids_by_name.get(key)
        if exact:
            return exact
        best_id = ""
        best_ratio = 0.0
        second_ratio = 0.0
        for candidate_name, candidate_id in self._skill_ids_by_name.items():
            ratio = difflib.SequenceMatcher(None, key, candidate_name, autojunk=False).ratio()
            if ratio > best_ratio:
                if best_id and candidate_id != best_id:
                    second_ratio = best_ratio
                best_ratio = ratio
                best_id = candidate_id
            elif candidate_id != best_id and ratio > second_ratio:
                second_ratio = ratio
        margin = best_ratio - second_ratio
        if (
            best_id
            and best_ratio >= self.fuzzy_name_threshold
            and margin >= self.fuzzy_name_margin
        ):
            return best_id
        if (
            allow_relaxed
            and best_id
            and len(key) >= 3
            and best_ratio >= self.relaxed_fuzzy_name_threshold
            and margin >= self.relaxed_fuzzy_margin
        ):
            return best_id
        target_match = self._resolve_target_skill_id(key)
        if target_match:
            return target_match
        return key

    def _resolve_target_skill_id(self, key: str) -> str:
        if len(key) < 3 or not self._target_skill_candidates:
            return ""
        best_id = ""
        best_ratio = 0.0
        second_ratio = 0.0
        for candidate_name, candidate_id in self._target_skill_candidates:
            ratio = difflib.SequenceMatcher(
                None,
                key,
                candidate_name,
                autojunk=False,
            ).ratio()
            if ratio > best_ratio:
                if best_id and candidate_id != best_id:
                    second_ratio = best_ratio
                best_ratio = ratio
                best_id = candidate_id
            elif candidate_id != best_id and ratio > second_ratio:
                second_ratio = ratio
        if (
            best_id
            and best_ratio >= self.target_relaxed_name_threshold
            and best_ratio - second_ratio >= self.target_relaxed_margin
        ):
            return best_id
        return ""

    @staticmethod
    def _row_name_from_ocr(result: OcrResult) -> str:
        parts: list[str] = []
        for line in result.lines:
            compact = re.sub(
                r"\s+",
                "",
                unicodedata.normalize("NFKC", str(line.text or "")),
            )
            if not compact:
                continue
            if any(
                marker in compact
                for marker in ("デフォルト", "昇順", "説明省略", "ヒント", "獲得")
            ):
                continue
            parts.append(compact)
        return "".join(parts)

    def _focused_row_name(
        self,
        observation: TaskScreenObservation,
        row_center_y: float,
        width: float,
        height: float,
    ) -> str:
        if self.ocr_engine is None or self._row_name_fallbacks >= self.layout.max_row_name_fallbacks:
            return ""
        bgr = observation.bgr
        if bgr is not None:
            image_height, image_width = int(bgr.shape[0]), int(bgr.shape[1])
        else:
            image_width, image_height = int(width), int(height)
        crop = self._pixel_box(
            (
                self.layout.row_name_left,
                row_center_y + self.layout.row_name_center_y_offset - self.layout.row_name_height / 2,
                self.layout.row_name_width,
                self.layout.row_name_height,
            ),
            image_width,
            image_height,
        )
        if crop is None:
            return ""
        temp_paths: list[Path] = []
        self._row_name_fallbacks += 1
        try:
            source_path = (
                Path(observation.image_path)
                if observation.image_path and Path(observation.image_path).is_file()
                else None
            )
            if source_path is None:
                if bgr is None:
                    return ""
                source_path = self._write_working_image(bgr)
                temp_paths.append(source_path)
            result = self.ocr_engine.recognize(
                source_path,
                language="ja",
                crop=crop,
                scale=float(self.layout.row_name_ocr_scale),
            )
            candidate = self._row_name_from_ocr(result)
            resolved = self._resolve_skill_id(candidate, allow_relaxed=False) if candidate else ""
            if resolved == _skill_name_key(candidate):
                resolved = ""
            self._emit_focus_event(
                "task.skill_reader.row_name_ocr_fallback",
                "技能行整图 OCR 名称未匹配，已局部放大重试",
                success=bool(resolved),
                skill_id=resolved,
                candidate_text=candidate,
                crop=list(crop),
                scale=round(float(self.layout.row_name_ocr_scale), 3),
                row_center_y=round(float(row_center_y), 6),
                focused_lines=[line.text for line in result.lines],
            )
            return resolved
        except Exception as exc:
            self._emit_focus_event(
                "task.skill_reader.row_name_ocr_fallback_failed",
                "技能行名称局部 OCR 回退失败",
                error=str(exc) or type(exc).__name__,
                row_center_y=round(float(row_center_y), 6),
            )
            return ""
        finally:
            for path in temp_paths:
                path.unlink(missing_ok=True)

    @staticmethod
    def _row_price_from_ocr(result: OcrResult) -> int | None:
        for line in result.lines:
            compact = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(line.text or "")))
            if not compact:
                continue
            lowered = compact.casefold()
            if any(
                marker in lowered
                for marker in ("ヒント", "lv", "獲得", "選択", "習得", "決定", "戻る")
            ):
                continue
            match = re.search(r"(?<!\d)(\d{1,4})(?!\d)", compact)
            if match:
                return int(match.group(1))
        return None

    def _focused_row_price(
        self,
        observation: TaskScreenObservation,
        row_center_y: float,
        width: float,
        height: float,
    ) -> int | None:
        if self.ocr_engine is None or self._row_price_fallbacks >= self.layout.max_row_price_fallbacks:
            return None
        bgr = observation.bgr
        if bgr is not None:
            image_height, image_width = int(bgr.shape[0]), int(bgr.shape[1])
        else:
            image_width, image_height = int(width), int(height)
        crop = self._pixel_box(
            (
                self.layout.row_price_left,
                row_center_y + self.layout.row_price_center_y_offset,
                self.layout.row_price_width,
                self.layout.row_price_height,
            ),
            image_width,
            image_height,
        )
        if crop is None:
            return None
        temp_paths: list[Path] = []
        self._row_price_fallbacks += 1
        try:
            source_path = (
                Path(observation.image_path)
                if observation.image_path and Path(observation.image_path).is_file()
                else None
            )
            if source_path is None:
                if bgr is None:
                    return None
                source_path = self._write_working_image(bgr)
                temp_paths.append(source_path)
            result = self.ocr_engine.recognize(
                source_path,
                language="ja",
                crop=crop,
                scale=float(self.layout.row_price_ocr_scale),
            )
            price = self._row_price_from_ocr(result)
            self._emit_focus_event(
                "task.skill_reader.row_price_ocr_fallback",
                "技能行整图 OCR 未读出价格，已局部放大重试",
                success=price is not None,
                price=price,
                crop=list(crop),
                scale=round(float(self.layout.row_price_ocr_scale), 3),
                row_center_y=round(float(row_center_y), 6),
                focused_lines=[line.text for line in result.lines],
            )
            return price
        except Exception as exc:
            self._emit_focus_event(
                "task.skill_reader.row_price_ocr_fallback_failed",
                "技能行价格局部 OCR 回退失败",
                error=str(exc) or type(exc).__name__,
                row_center_y=round(float(row_center_y), 6),
            )
            return None
        finally:
            for path in temp_paths:
                path.unlink(missing_ok=True)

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

    def _has_skill_points_label(
        self,
        lines: Sequence[_PositionedLine],
        width: float,
        height: float,
    ) -> bool:
        for line in lines:
            if not self._box_contains(
                self.layout.skill_points_box,
                line.cx / width,
                line.cy / height,
            ):
                continue
            if any(
                marker in line.normalized
                for marker in ("スキルpt", "skillpt", "スキルポイント")
            ):
                return True
        return False

    def _should_try_focused_ocr(
        self,
        observation: TaskScreenObservation,
        omission: DescriptionOmissionState,
        lines: Sequence[_PositionedLine],
        width: float,
        height: float,
    ) -> bool:
        if self.ocr_engine is None:
            return False
        if observation.bgr is None and not (
            observation.image_path and Path(observation.image_path).is_file()
        ):
            return False
        return omission is DescriptionOmissionState.ON or self._has_skill_points_label(
            lines,
            width,
            height,
        )

    @staticmethod
    def _pixel_box(
        box: tuple[float, float, float, float],
        image_width: int,
        image_height: int,
    ) -> tuple[int, int, int, int] | None:
        if image_width <= 0 or image_height <= 0:
            return None
        left_ratio, top_ratio, width_ratio, height_ratio = box
        left = max(0, min(image_width - 1, round(image_width * left_ratio)))
        top = max(0, min(image_height - 1, round(image_height * top_ratio)))
        crop_width = max(1, min(image_width - left, round(image_width * width_ratio)))
        crop_height = max(1, min(image_height - top, round(image_height * height_ratio)))
        return left, top, crop_width, crop_height

    @staticmethod
    def _focused_digits(result: OcrResult) -> int | None:
        parts: list[str] = []
        for line in result.lines:
            compact = re.sub(r"\s+", "", unicodedata.normalize("NFKC", line.text))
            if not compact:
                continue
            if not re.fullmatch(r"\d+", compact):
                continue
            parts.append(compact)
        if not parts:
            return None
        return int("".join(parts))

    def _write_working_image(self, bgr: Any) -> Path:
        work_dir = self.ocr_work_dir or Path(tempfile.gettempdir())
        work_dir.mkdir(parents=True, exist_ok=True)
        target = work_dir / f".skill-points-ocr-{uuid.uuid4().hex}.png"
        array = np.asarray(bgr)
        if array.ndim != 3 or array.shape[2] < 3:
            raise ValueError("技能点局部 OCR 图像通道数无效")
        rgb = np.ascontiguousarray(array[:, :, 2::-1])
        Image.fromarray(rgb).save(target, format="PNG")
        return target

    def _write_mask_image(self, bgr: Any, crop: tuple[int, int, int, int], scale: float) -> Path | None:
        array = np.asarray(bgr)
        if array.ndim != 3 or array.shape[2] < 3:
            return None
        left, top, crop_width, crop_height = crop
        patch = array[top : top + crop_height, left : left + crop_width]
        if getattr(patch, "size", 0) == 0:
            return None
        blue = patch[:, :, 0].astype(np.int16)
        red = patch[:, :, 2].astype(np.int16)
        # Digits are orange (R high, B low) on a light neutral pill. The same
        # chroma mask still separates them when a fade-in overlay washes out
        # the whole frame and defeats plain OCR.
        mask = (red - blue > 25) & (red > 90)
        if not bool(mask.any()):
            return None
        digits = np.where(mask, 0, 255).astype(np.uint8)
        image = Image.fromarray(digits, mode="L")
        image = image.resize(
            (max(1, round(crop_width * scale)), max(1, round(crop_height * scale))),
            Image.LANCZOS,
        )
        image = image.point(lambda value: 0 if value < 128 else 255)
        work_dir = self.ocr_work_dir or Path(tempfile.gettempdir())
        work_dir.mkdir(parents=True, exist_ok=True)
        target = work_dir / f".skill-points-mask-{uuid.uuid4().hex}.png"
        image.save(target, format="PNG")
        return target

    def _emit_focus_event(self, kind: str, message: str, **details: Any) -> None:
        if self.event_log is None:
            return
        try:
            self.event_log.write(kind, message, **details)
        except Exception:
            return

    def _focused_skill_points(
        self,
        observation: TaskScreenObservation,
        width: float,
        height: float,
    ) -> int | None:
        engine = self.ocr_engine
        if engine is None:
            return None
        temp_paths: list[Path] = []
        try:
            bgr = observation.bgr
            if bgr is not None:
                image_height, image_width = int(bgr.shape[0]), int(bgr.shape[1])
            else:
                image_width, image_height = int(width), int(height)
            source_path = (
                Path(observation.image_path)
                if observation.image_path and Path(observation.image_path).is_file()
                else None
            )
            if source_path is None:
                if bgr is None:
                    return None
                working = self._write_working_image(bgr)
                temp_paths.append(working)
                source_path = working
            crop = self._pixel_box(
                self.layout.skill_points_digits_box,
                image_width,
                image_height,
            )
            if crop is None:
                return None
            attempts: list[dict[str, Any]] = []
            for scale in self.layout.skill_points_ocr_scales:
                scale_value = float(scale)
                if scale_value <= 0:
                    continue
                try:
                    result = engine.recognize(
                        source_path,
                        language="ja",
                        crop=crop,
                        scale=scale_value,
                    )
                except Exception as exc:
                    attempts.append(
                        {
                            "scale": round(scale_value, 3),
                            "error": str(exc) or type(exc).__name__,
                        }
                    )
                    continue
                lines = [line.text for line in result.lines]
                attempt = {
                    "scale": round(scale_value, 3),
                    "focused_lines": lines,
                }
                points = self._focused_digits(result)
                attempt["skill_points"] = points
                attempts.append(attempt)
                if points is not None:
                    self._emit_focus_event(
                        "task.skill_reader.points_ocr_fallback",
                        "技能点整图 OCR 缺失数字，局部放大重试成功",
                        success=True,
                        skill_points=points,
                        crop=list(crop),
                        scale=round(scale_value, 3),
                        mask_used=False,
                        focused_lines=lines,
                        attempts=attempts,
                    )
                    return points

            mask_bgr = bgr
            if mask_bgr is None and source_path.is_file():
                try:
                    mask_bgr = load_bgr(source_path)
                except Exception:
                    mask_bgr = None
            if mask_bgr is not None:
                for mask_scale in self.layout.skill_points_mask_ocr_scales:
                    scale_value = float(mask_scale)
                    if scale_value <= 0:
                        continue
                    mask_path = self._write_mask_image(mask_bgr, crop, scale_value)
                    if mask_path is None:
                        break
                    temp_paths.append(mask_path)
                    try:
                        result = engine.recognize(mask_path, language="ja")
                    except Exception as exc:
                        attempts.append(
                            {
                                "mask": True,
                                "scale": round(scale_value, 3),
                                "error": str(exc) or type(exc).__name__,
                            }
                        )
                        continue
                    lines = [line.text for line in result.lines]
                    points = self._focused_digits(result)
                    attempts.append(
                        {
                            "mask": True,
                            "scale": round(scale_value, 3),
                            "focused_lines": lines,
                            "skill_points": points,
                        }
                    )
                    if points is not None:
                        self._emit_focus_event(
                            "task.skill_reader.points_ocr_fallback",
                            "技能点局部颜色掩码 OCR 重试成功",
                            success=True,
                            skill_points=points,
                            crop=list(crop),
                            scale=round(scale_value, 3),
                            mask_used=True,
                            focused_lines=lines,
                            attempts=attempts,
                        )
                        return points

            self._emit_focus_event(
                "task.skill_reader.points_ocr_fallback",
                "技能点局部 OCR 重试仍未读出数字",
                success=False,
                skill_points=None,
                crop=list(crop),
                mask_used=False,
                focused_lines=[],
                attempts=attempts,
            )
            return None
        except Exception as exc:
            self._emit_focus_event(
                "task.skill_reader.points_ocr_fallback_failed",
                "技能点局部 OCR 回退失败",
                error=str(exc) or type(exc).__name__,
            )
            return None
        finally:
            for path in temp_paths:
                path.unlink(missing_ok=True)

    def _fallback_skill_points(
        self,
        observation: TaskScreenObservation,
        width: float,
        height: float,
    ) -> int | None:
        if self._focused_attempted and self._focused_observation is observation:
            return self._focused_points
        self._focused_observation = observation
        self._focused_attempted = True
        self._focused_points = self._focused_skill_points(observation, width, height)
        return self._focused_points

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
        bgr: Any | None = None,
    ) -> tuple[SkillOffer, ...]:
        return tuple(row.offer for row in self._offer_rows(lines, width, height, bgr=bgr))

    def _select_button_enabled(
        self,
        bgr: Any | None,
        select_point: tuple[float, float],
    ) -> bool:
        if bgr is None:
            return True
        x, y = select_point
        box_width = self.layout.select_button_box_width
        box_height = self.layout.select_button_box_height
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
        return ratio >= self.layout.select_green_ratio_threshold

    def _decide_button_enabled(self, bgr: Any | None) -> bool:
        if bgr is None:
            return True
        try:
            ratio = color_ratio(
                bgr,
                self.layout.decide_button_box,
                _ENABLED_GREEN_HSV_LOWER,
                _ENABLED_GREEN_HSV_UPPER,
            )
        except Exception:
            return False
        return ratio >= self.layout.decide_green_ratio_threshold

    def _offer_rows(
        self,
        lines: Sequence[_PositionedLine],
        width: float,
        height: float,
        *,
        bgr: Any | None = None,
        observation: TaskScreenObservation | None = None,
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
            select_point = (
                self.layout.select_button_x,
                min(1.0, name_line.cy / height + self.layout.select_button_y_offset),
            )
            if not (
                self.layout.select_min_y
                <= select_point[1]
                <= self.layout.select_max_y
            ):
                continue
            select_enabled = bool(
                not owned
                and self._select_button_enabled(bgr, select_point)
            )
            if price is None and select_enabled and observation is not None:
                cache_key = f"{skill_id or _skill_name_key(display_name)}:{hint_level}"
                cached_price = self._row_price_cache.get(cache_key)
                if cached_price is not None:
                    price = cached_price
                else:
                    price = self._focused_row_price(
                        observation,
                        name_line.cy / height,
                        width,
                        height,
                    )
                    if price is not None:
                        self._row_price_cache[cache_key] = int(price)
            available = bool(not owned and price is not None)
            raw_name_key = _skill_name_key(display_name)
            if (
                available
                and select_enabled
                and observation is not None
                and (not skill_id or skill_id == raw_name_key)
            ):
                cached_name_id = self._focused_row_name_cache.get(raw_name_key)
                if cached_name_id:
                    skill_id = cached_name_id
                elif self._focused_row_name_failures.get(raw_name_key, 0) < 2:
                    focused_name_id = self._focused_row_name(
                        observation,
                        name_line.cy / height,
                        width,
                        height,
                    )
                    if focused_name_id:
                        self._focused_row_name_cache[raw_name_key] = focused_name_id
                        skill_id = focused_name_id
                    else:
                        self._focused_row_name_failures[raw_name_key] = (
                            self._focused_row_name_failures.get(raw_name_key, 0) + 1
                        )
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
                        select_enabled=select_enabled,
                    ),
                    click_point=(
                        name_line.cx / width,
                        name_line.cy / height,
                    ),
                    select_point=select_point,
                    select_enabled=select_enabled,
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
        if points is None and self._should_try_focused_ocr(
            observation,
            omission,
            lines,
            width,
            height,
        ):
            points = self._fallback_skill_points(observation, width, height)
        if omission is not DescriptionOmissionState.ON:
            return AlarmSkillPageSnapshot(
                description_omission=omission,
                skill_points=points,
                offers=(),
            )
        self._row_price_fallbacks = 0
        self._row_name_fallbacks = 0
        offer_rows = self._offer_rows(
            lines,
            width,
            height,
            bgr=observation.bgr,
            observation=observation,
        )
        return AlarmSkillPageSnapshot(
            description_omission=omission,
            skill_points=points,
            offers=tuple(row.offer for row in offer_rows),
            offer_rows=offer_rows,
            decide_enabled=self._decide_button_enabled(observation.bgr),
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
