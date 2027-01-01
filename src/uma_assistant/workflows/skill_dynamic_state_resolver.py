from __future__ import annotations

import re
import tempfile
import unicodedata
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from uma_assistant.engines.skills import SkillOffer
from uma_assistant.recognition.image_analysis import load_bgr
from uma_assistant.recognition.skill_refiner import skill_name_key
from uma_assistant.recognition.windows_ocr import OcrResult
from uma_assistant.workflows.page_contracts import DescriptionOmissionState
from uma_assistant.workflows.skill_identity_resolver import ResolvedSkillIdentity
from uma_assistant.workflows.skill_list_row_parser import (
    DEFAULT_ALARM_SKILL_LAYOUT,
    AlarmSkillListLayout,
    ParsedSkillListPage,
    PositionedOcrLine,
    SkillListRowCandidate,
    has_skill_points_label,
)
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


_MIN_CREDIBLE_SKILL_PRICE = 10


@dataclass(frozen=True, slots=True)
class ResolvedSkillDynamicState:
    """Dynamic state for one identity-resolved row."""

    offer: SkillOffer
    click_point: tuple[float, float]
    select_point: tuple[float, float]
    select_enabled: bool


class SkillDynamicStateResolver:
    """Resolve prices, points, owned/selected and button state.

    This stage never changes skill identity. Local OCR is used only when the
    caller explicitly permits it, preserving the strict one-OCR-per-frame
    fallback behavior in the compatibility reader.
    """

    def __init__(
        self,
        *,
        layout: AlarmSkillListLayout = DEFAULT_ALARM_SKILL_LAYOUT,
        ocr_engine: Any | None = None,
        ocr_work_dir: str | Path | None = None,
        event_log: Any | None = None,
    ) -> None:
        self.layout = layout
        self.ocr_engine = ocr_engine
        self.ocr_work_dir = Path(ocr_work_dir) if ocr_work_dir else None
        self.event_log = event_log
        self._focused_observation: TaskScreenObservation | None = None
        self._focused_attempted = False
        self._focused_points: int | None = None
        self._row_price_fallbacks = 0
        self._row_price_cache: dict[str, int] = {}

    @property
    def row_price_cache(self) -> dict[str, int]:
        return self._row_price_cache

    def begin_frame(self) -> None:
        """Reset per-frame local OCR quotas while retaining confirmed price cache."""

        self._row_price_fallbacks = 0

    def _emit_event(self, kind: str, message: str, **details: Any) -> None:
        if self.event_log is None:
            return
        try:
            self.event_log.write(kind, message, **details)
        except Exception:
            return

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
    def row_price_from_ocr(result: OcrResult) -> int | None:
        for line in result.lines:
            compact = re.sub(
                r"\s+",
                "",
                unicodedata.normalize("NFKC", str(line.text or "")),
            )
            if not compact:
                continue
            lowered = compact.casefold()
            if any(
                marker in lowered
                for marker in ("ヒント", "lv", "獲得", "選択", "習得", "決定", "戻る")
            ):
                continue
            values = [
                int(match.group(1))
                for match in re.finditer(r"(?<!\d)(\d{1,4})(?!\d)", compact)
                if int(match.group(1)) >= _MIN_CREDIBLE_SKILL_PRICE
            ]
            if values:
                return max(values)
        return None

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

    def _write_mask_image(
        self,
        bgr: Any,
        crop: tuple[int, int, int, int],
        scale: float,
    ) -> Path | None:
        array = np.asarray(bgr)
        if array.ndim != 3 or array.shape[2] < 3:
            return None
        left, top, crop_width, crop_height = crop
        patch = array[top : top + crop_height, left : left + crop_width]
        if getattr(patch, "size", 0) == 0:
            return None
        blue = patch[:, :, 0].astype(np.int16)
        red = patch[:, :, 2].astype(np.int16)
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

    @staticmethod
    def focused_digits(result: OcrResult) -> int | None:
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
                points = self.focused_digits(result)
                attempt["skill_points"] = points
                attempts.append(attempt)
                if points is not None:
                    self._emit_event(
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
                    points = self.focused_digits(result)
                    attempts.append(
                        {
                            "mask": True,
                            "scale": round(scale_value, 3),
                            "focused_lines": lines,
                            "skill_points": points,
                        }
                    )
                    if points is not None:
                        self._emit_event(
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

            self._emit_event(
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
            self._emit_event(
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

    def _should_try_focused_points_ocr(
        self,
        observation: TaskScreenObservation,
        omission: DescriptionOmissionState,
        lines: Sequence[PositionedOcrLine],
        width: float,
        height: float,
    ) -> bool:
        if self.ocr_engine is None:
            return False
        if observation.bgr is None and not (
            observation.image_path and Path(observation.image_path).is_file()
        ):
            return False
        return omission is DescriptionOmissionState.ON or has_skill_points_label(
            lines,
            width,
            height,
            layout=self.layout,
        )

    def resolve_skill_points(
        self,
        observation: TaskScreenObservation,
        parsed_page: ParsedSkillListPage,
        *,
        allow_local_ocr: bool = True,
    ) -> int | None:
        points = parsed_page.skill_points_if_present
        if points is not None or not allow_local_ocr:
            return points
        if not self._should_try_focused_points_ocr(
            observation,
            parsed_page.description_omission,
            parsed_page.lines,
            parsed_page.width,
            parsed_page.height,
        ):
            return None
        return self._fallback_skill_points(
            observation,
            parsed_page.width,
            parsed_page.height,
        )

    def focused_row_price(
        self,
        observation: TaskScreenObservation,
        row_center_y: float,
        width: float,
        height: float,
    ) -> int | None:
        if (
            self.ocr_engine is None
            or self._row_price_fallbacks >= self.layout.max_row_price_fallbacks
        ):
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
            price = self.row_price_from_ocr(result)
            self._emit_event(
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
            self._emit_event(
                "task.skill_reader.row_price_ocr_fallback_failed",
                "技能行价格局部 OCR 回退失败",
                error=str(exc) or type(exc).__name__,
                row_center_y=round(float(row_center_y), 6),
            )
            return None
        finally:
            for path in temp_paths:
                path.unlink(missing_ok=True)

    def resolve_row(
        self,
        candidate: SkillListRowCandidate,
        identity: ResolvedSkillIdentity,
        observation: TaskScreenObservation | None,
        *,
        width: float,
        height: float,
        allow_price_fallback: bool = True,
        allow_price_cache: bool = True,
    ) -> ResolvedSkillDynamicState:
        owned = bool(candidate.owned_if_present)
        selected = bool(candidate.selected_if_present)
        select_enabled = bool(
            not owned and candidate.button_active_if_present
        )
        row_price = candidate.price_if_present
        if (
            row_price is None
            and select_enabled
            and observation is not None
            and allow_price_fallback
        ):
            cache_key = (
                f"{identity.skill_id or skill_name_key(identity.display_name)}"
                f":{candidate.hint_level_if_present}"
            )
            cached_price = (
                self._row_price_cache.get(cache_key)
                if allow_price_cache
                else None
            )
            if cached_price is not None:
                row_price = cached_price
            else:
                row_price = self.focused_row_price(
                    observation,
                    candidate.row_center_y / max(height, 1.0),
                    width,
                    height,
                )
                if row_price is not None and allow_price_cache:
                    self._row_price_cache[cache_key] = int(row_price)
        available = bool(not owned and row_price is not None)
        offer = SkillOffer(
            skill_id=identity.skill_id,
            name=identity.display_name,
            hint_level=candidate.hint_level_if_present,
            price=int(row_price or 0),
            available=available,
            owned=owned,
            selected=selected,
            select_enabled=select_enabled,
        )
        return ResolvedSkillDynamicState(
            offer=offer,
            click_point=(
                (candidate.x + candidate.width / 2) / max(width, 1.0),
                candidate.row_center_y / max(height, 1.0),
            ),
            select_point=candidate.select_point,
            select_enabled=select_enabled,
        )
