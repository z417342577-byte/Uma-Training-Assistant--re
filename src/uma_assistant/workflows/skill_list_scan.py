from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import cv2
import numpy as np

from uma_assistant.devices.base import NormalizedPoint
from uma_assistant.engines.skills import SkillOffer
from uma_assistant.recognition.image_analysis import (
    as_bgr,
    crop_region,
    difference_hash,
    frames_are_visually_unchanged,
)
from uma_assistant.recognition.skill_refiner import skill_name_key
from uma_assistant.workflows.page_contracts import (
    DescriptionOmissionState,
    PageActionError,
)
from uma_assistant.workflows.skill_dynamic_state_resolver import (
    ResolvedSkillDynamicState,
    SkillDynamicStateResolver,
)
from uma_assistant.workflows.skill_identity_resolver import (
    ResolvedSkillIdentity,
    SkillIdentityResolver,
)
from uma_assistant.workflows.skill_list_row_parser import (
    AlarmSkillListLayout,
    SkillListRowCandidate,
    parse_skill_list_page,
)
from uma_assistant.workflows.task_screen_observer import TaskScreenObservation


class SkillListIntegrityError(PageActionError):
    """Raised when overlap or ordering evidence cannot prove catalog completeness."""


IntegrityFailure = SkillListIntegrityError


class SkillListWheelUnsupported(PageActionError):
    """Raised when the active backend or observer cannot run the wheel path."""


class SkillListCacheNavigationError(SkillListIntegrityError):
    """Raised when cached-page visual navigation cannot be confirmed."""


@dataclass(frozen=True, slots=True)
class SkillListWheelConfig:
    list_box: tuple[float, float, float, float] = (0.18, 0.36, 0.28, 0.39)
    wheel_events_per_step: int = 2
    wheel_event_gap_seconds: float = 0.03
    wheel_scroll_amount: int = 1
    max_pages: int = 40
    target_overlap_rows: int = 3
    min_overlap_anchors: int = 2
    max_tail_misses: int = 1
    stillness_frames: int = 2
    max_still_polls: int = 8
    still_poll_seconds: float = 0.08
    direction_tolerance_px: float = 2.0
    overlap_recovery_nudges: int = 4
    max_overlap_recoveries: int = 80
    scrollbar_step_fraction: float = 0.25
    scrollbar_nudge_fraction: float = 0.15
    scrollbar_drag_duration_ms: int = 420
    scrollbar_nudge_duration_ms: int = 260
    scrollbar_geometry_retry_delay_seconds: float = 0.12
    scrollbar_geometry_max_retries: int = 20
    scrollbar_position_max_attempts: int = 3
    scrollbar_position_tolerance_pixels: int = 2


@dataclass(frozen=True, slots=True)
class SkillListScrollbarGeometry:
    """Detected list scrollbar geometry for one captured frame."""

    x: int
    track_top: int
    track_bottom: int
    thumb_top: int
    thumb_bottom: int
    frame_width: int
    frame_height: int

    @property
    def thumb_height(self) -> int:
        return max(1, self.thumb_bottom - self.thumb_top + 1)

    @property
    def track_height(self) -> int:
        return max(1, self.track_bottom - self.track_top + 1)

    @property
    def thumb_center_y(self) -> int:
        return (self.thumb_top + self.thumb_bottom) // 2

    @property
    def thumb_center(self) -> tuple[int, int]:
        return self.x, self.thumb_center_y

    @property
    def min_center_y(self) -> int:
        return self.track_top + self.thumb_height // 2

    @property
    def max_center_y(self) -> int:
        return self.track_bottom - self.thumb_height + 1 + self.thumb_height // 2

    @property
    def top_clamp_y(self) -> int:
        return max(0, self.track_top - self.thumb_height)

    @property
    def bottom_clamp_y(self) -> int:
        return min(self.frame_height - 1, self.track_bottom + self.thumb_height)

    def at_top(self, *, tolerance: int = 2) -> bool:
        return self.thumb_top <= self.track_top + max(0, int(tolerance))

    def at_bottom(self, *, tolerance: int = 2) -> bool:
        return self.thumb_bottom >= self.track_bottom - max(0, int(tolerance))

    def _fraction_delta(self, fraction: float) -> int:
        safe_fraction = max(0.01, float(fraction))
        return max(1, round(self.thumb_height * safe_fraction))

    def step_target_y(self, direction: str, fraction: float) -> tuple[int, bool]:
        if direction not in {"up", "down"}:
            raise ValueError("direction 必须为 up 或 down")
        delta = self._fraction_delta(fraction)
        if direction == "up":
            if self.at_top(tolerance=1):
                return self.thumb_center_y, False
            return max(0, self.thumb_center_y - delta), True
        if self.at_bottom(tolerance=1):
            return self.thumb_center_y, False
        target = self.thumb_center_y + delta
        if target >= self.max_center_y:
            return self.bottom_clamp_y, True
        return min(self.frame_height - 1, target), True

    def nudge_target_y(self, direction: str, fraction: float) -> tuple[int, bool]:
        if direction not in {"up", "down"}:
            raise ValueError("direction 必须为 up 或 down")
        delta = self._fraction_delta(fraction)
        if direction == "up":
            if self.at_top(tolerance=0):
                return self.thumb_center_y, False
            return max(0, self.thumb_center_y - delta), True
        if self.at_bottom(tolerance=0):
            return self.thumb_center_y, False
        return min(self.frame_height - 1, self.thumb_center_y + delta), True

    def diagnostics(self) -> dict[str, Any]:
        return {
            "x": self.x,
            "track_top": self.track_top,
            "track_bottom": self.track_bottom,
            "track_height": self.track_height,
            "thumb_top": self.thumb_top,
            "thumb_bottom": self.thumb_bottom,
            "thumb_height": self.thumb_height,
            "frame_size": [self.frame_width, self.frame_height],
        }


def detect_skill_list_scrollbar(
    image: np.ndarray,
    *,
    list_box: tuple[float, float, float, float] = (0.18, 0.36, 0.28, 0.39),
) -> SkillListScrollbarGeometry | None:
    """Locate the skill list's vertical scrollbar in the current frame.

    The track length and thumb height vary with the number of skills, so this
    detector is intentionally stateless and runs on every captured frame.
    """

    try:
        bgr = as_bgr(image)
    except Exception:
        return None
    if bgr is None or getattr(bgr, "ndim", 0) != 3 or bgr.shape[2] < 3:
        return None
    height, width = bgr.shape[:2]
    if width < 120 or height < 120:
        return None
    left, top, box_width, box_height = (float(value) for value in list_box)
    x0 = max(0, int(round(width * (left + box_width * 0.86))))
    x1 = min(width, int(round(width * (left + box_width * 1.0))))
    # Track length varies with the list layout and the number of skills, so
    # scan the full vertical band instead of assuming the ending-skill panel
    # height. The narrow horizontal band still isolates the left-panel bar.
    y0 = max(0, int(round(height * 0.05)))
    y1 = min(height, int(round(height * 0.95)))
    if x1 - x0 < 3 or y1 - y0 < 20:
        return None

    zone = bgr[y0:y1, x0:x1, :3].astype(np.int16)
    blue = zone[:, :, 0]
    green = zone[:, :, 1]
    red = zone[:, :, 2]
    luminance = zone.mean(axis=2)
    saturation = zone.max(axis=2) - zone.min(axis=2)
    # The game's scrollbar palette is blue-tinted gray. Restricting the mask
    # avoids merging warm panel borders above the track into track geometry.
    neutral = (
        (saturation <= 30)
        & (blue - red >= 2)
        & (np.abs(green - red) <= 8)
        & (luminance >= 70)
        & (luminance <= 238)
    )
    min_track_length = max(20, int(round((y1 - y0) * 0.08)))
    column_runs: dict[int, tuple[int, int, int]] = {}
    for offset in range(zone.shape[1]):
        column = neutral[:, offset]
        start: int | None = None
        best_length = 0
        best_run = (0, -1)
        for index, value in enumerate(np.append(column, False)):
            if value and start is None:
                start = index
                continue
            if value or start is None:
                continue
            length = index - start
            if length > best_length:
                best_length = length
                best_run = (start, index - 1)
            start = None
        if best_length >= min_track_length:
            column_runs[offset] = (best_length, best_run[0], best_run[1])
    if not column_runs:
        return None

    candidates = sorted(
        column_runs.items(),
        key=lambda item: (-item[1][0], item[0]),
    )
    visited: set[int] = set()
    for offset, (length, run_start, run_end) in candidates:
        if offset in visited:
            continue
        group = {offset}
        for step in (-1, 1):
            current = offset + step
            while current in column_runs and current not in visited:
                current_length, current_start, current_end = column_runs[current]
                if (
                    abs(current_length - length) <= 6
                    and abs(current_start - run_start) <= 4
                    and abs(current_end - run_end) <= 4
                ):
                    group.add(current)
                    current += step
                else:
                    break
        visited.update(group)
        best_offset = (min(group) + max(group)) // 2
        _length, best_start, best_end = column_runs[best_offset]
        x = x0 + best_offset
        track_top = y0 + best_start
        track_bottom = y0 + best_end
        dark_rows = [
            y
            for y in range(track_top, track_bottom + 1)
            if (
                bgr[y, x, :3].astype(np.int16).mean() < 175
                and int(bgr[y, x, :3].max()) - int(bgr[y, x, :3].min()) <= 30
                and int(bgr[y, x, 0]) - int(bgr[y, x, 2]) >= 2
                and abs(int(bgr[y, x, 1]) - int(bgr[y, x, 2])) <= 8
            )
        ]
        if not dark_rows:
            continue
        segments: list[tuple[int, int]] = []
        segment_start = dark_rows[0]
        previous = dark_rows[0]
        for y in dark_rows[1:]:
            if y == previous + 1:
                previous = y
                continue
            if previous - segment_start + 1 >= 4:
                segments.append((segment_start, previous))
            segment_start = previous = y
        if previous - segment_start + 1 >= 4:
            segments.append((segment_start, previous))
        if not segments:
            continue
        thumb_top, thumb_bottom = max(segments, key=lambda item: item[1] - item[0])
        return SkillListScrollbarGeometry(
            x=x,
            track_top=track_top,
            track_bottom=track_bottom,
            thumb_top=thumb_top,
            thumb_bottom=thumb_bottom,
            frame_width=width,
            frame_height=height,
        )
    return None


@dataclass(frozen=True, slots=True)
class ScannedSkillRow:
    candidate: SkillListRowCandidate
    identity: ResolvedSkillIdentity
    state: ResolvedSkillDynamicState

    @property
    def confirmed(self) -> bool:
        return bool(self.identity.identity_confirmed and self.identity.skill_id)


@dataclass(frozen=True, slots=True)
class SkillListPageSnapshot:
    page_index: int
    rows: tuple[ScannedSkillRow, ...]
    confirmed_rows: tuple[ScannedSkillRow, ...]
    list_image: np.ndarray = field(repr=False, compare=False)
    visual_signature: str = ""
    boundary: str = ""
    observation: TaskScreenObservation | None = field(default=None, repr=False, compare=False)
    decide_enabled: bool = False
    skill_points_if_present: int | None = None
    width: float = 0.0
    height: float = 0.0
    scroll_position: float | None = None


@dataclass(frozen=True, slots=True)
class CatalogSkillEntry:
    skill_id: str
    name: str
    offer: SkillOffer
    first_page_index: int


@dataclass(frozen=True, slots=True)
class StitchedSkillCatalog:
    skills: tuple[CatalogSkillEntry, ...]
    by_id: Mapping[str, CatalogSkillEntry]
    page_indices_by_skill: Mapping[str, tuple[int, ...]]
    pages: tuple[SkillListPageSnapshot, ...]
    reached_bottom: bool = False
    diagnostics: Mapping[str, Any] = field(default_factory=dict)

    @property
    def offers(self) -> tuple[SkillOffer, ...]:
        return tuple(entry.offer for entry in self.skills)

    def pages_for_skill(self, skill_id: str) -> tuple[int, ...]:
        return tuple(self.page_indices_by_skill.get(str(skill_id), ()))


class WheelController:
    """Send fixed wheel steps through the existing DeviceBackend protocol."""

    def __init__(
        self,
        backend,
        ui_pack,
        *,
        config: SkillListWheelConfig,
        point_name: str = "task.alarm_skill.list",
        before_action: Callable[[], Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        step_callback: Callable[[str], None] | None = None,
    ) -> None:
        self.backend = backend
        self.ui_pack = ui_pack
        self.config = config
        self.point_name = point_name
        self.before_action = before_action
        self.sleep = sleep
        self.step_callback = step_callback
        self.step_count = 0
        self.nudge_count = 0

    def can_scroll(self) -> bool:
        return callable(getattr(self.backend, "scroll", None))

    def scroll_point(self) -> NormalizedPoint:
        left, top, width, height = self.ui_pack.box(
            self.point_name,
            self.config.list_box,
        )
        return NormalizedPoint(
            float(left + width * 0.55),
            float(top + height * 0.50),
        )

    def step(self, direction: str) -> None:
        if direction not in {"up", "down"}:
            raise ValueError("direction 必须为 up 或 down")
        if self.step_callback is not None:
            self.step_callback(direction)
            self.step_count += 1
            return
        if not self.can_scroll():
            raise SkillListWheelUnsupported("当前执行器不支持技能列表滚轮")
        if self.before_action is not None:
            self.before_action()
        point = self.scroll_point()
        for index in range(max(1, int(self.config.wheel_events_per_step))):
            self.backend.scroll(
                point,
                direction,
                amount=max(1, int(self.config.wheel_scroll_amount)),
            )
            if index + 1 < self.config.wheel_events_per_step:
                self.sleep(max(0.0, float(self.config.wheel_event_gap_seconds)))
        self.step_count += 1

    def nudge(self, direction: str) -> None:
        """Send one notch for bounded overlap recovery without changing normal scanning."""

        if direction not in {"up", "down"}:
            raise ValueError("direction 必须为 up 或 down")
        if not self.can_scroll():
            raise SkillListWheelUnsupported("当前执行器不支持技能列表滚轮")
        if self.before_action is not None:
            self.before_action()
        point = self.scroll_point()
        self.backend.scroll(
            point,
            direction,
            amount=max(1, int(self.config.wheel_scroll_amount)),
        )
        self.nudge_count += 1


class ScrollbarDragController:
    """Scroll the skill list by dragging its own vertical scrollbar.

    Unity consumes mouse-wheel input through the system input path rather than
    posted WM_MOUSEWHEEL messages, so background window-message mode uses the
    list scrollbar through the existing posted pointer drag path instead.
    Every drag re-detects the current track and thumb geometry, and the step
    length is a fraction of the current thumb height so varying skill counts
    and track lengths remain supported.
    """

    strategy = "scrollbar_drag"

    def __init__(
        self,
        backend,
        ui_pack,
        *,
        config: SkillListWheelConfig,
        capture_frame: Callable[[], np.ndarray],
        point_name: str = "task.alarm_skill.list",
        before_action: Callable[[], Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.backend = backend
        self.ui_pack = ui_pack
        self.config = config
        self.capture_frame = capture_frame
        self.point_name = point_name
        self.before_action = before_action
        self.sleep = sleep
        self.step_count = 0
        self.nudge_count = 0
        self.last_geometry: SkillListScrollbarGeometry | None = None
        self._stable_geometry: SkillListScrollbarGeometry | None = None

    def can_scroll(self) -> bool:
        return callable(getattr(self.backend, "drag", None))

    def _list_box(self) -> tuple[float, float, float, float]:
        return self.ui_pack.box(self.point_name, self.config.list_box)

    @staticmethod
    def _same_track_geometry(
        candidate: SkillListScrollbarGeometry,
        reference: SkillListScrollbarGeometry,
    ) -> bool:
        return (
            abs(candidate.track_top - reference.track_top) <= 3
            and abs(candidate.track_bottom - reference.track_bottom) <= 3
            and abs(candidate.thumb_height - reference.thumb_height) <= 4
        )

    def _detect_from_image(
        self,
        image: np.ndarray | None,
    ) -> SkillListScrollbarGeometry | None:
        if image is None:
            return None
        return detect_skill_list_scrollbar(image, list_box=self._list_box())

    def current_geometry(self) -> SkillListScrollbarGeometry:
        attempts = max(0, int(self.config.scrollbar_geometry_max_retries)) + 1
        delay = max(
            0.0,
            float(self.config.scrollbar_geometry_retry_delay_seconds),
        )
        candidate: SkillListScrollbarGeometry | None = None
        for attempt in range(attempts):
            geometry = self._detect_from_image(self.capture_frame())
            if geometry is not None:
                if self._stable_geometry is not None:
                    if self._same_track_geometry(geometry, self._stable_geometry):
                        self.last_geometry = geometry
                        return geometry
                elif candidate is not None and self._same_track_geometry(
                    geometry,
                    candidate,
                ):
                    self._stable_geometry = geometry
                    self.last_geometry = geometry
                    return geometry
                else:
                    candidate = geometry
            if attempt + 1 < attempts:
                self.sleep(delay)
        if self._stable_geometry is None:
            raise SkillListIntegrityError(
                "未能定位技能列表滚动条，无法执行后台列表滚动，已保留现场"
            )
        raise SkillListIntegrityError(
            "技能列表滚动条受临时特效遮挡或布局变化，未能恢复稳定位置，已保留现场"
        )

    def _observation_geometry(
        self,
        observation: TaskScreenObservation | None,
        *,
        refetch_if_unstable: bool,
    ) -> SkillListScrollbarGeometry | None:
        image = getattr(observation, "bgr", None) if observation is not None else None
        geometry = self._detect_from_image(image)
        if geometry is None:
            return self.current_geometry() if refetch_if_unstable else None
        if self._stable_geometry is None:
            self._stable_geometry = geometry
        elif not self._same_track_geometry(geometry, self._stable_geometry):
            if refetch_if_unstable:
                return self.current_geometry()
            return None
        self.last_geometry = geometry
        return geometry

    def _drag_to(
        self,
        geometry: SkillListScrollbarGeometry,
        target_y: int,
        *,
        duration_ms: int,
    ) -> None:
        if target_y == geometry.thumb_center_y:
            return
        if not self.can_scroll():
            raise SkillListWheelUnsupported("当前执行器不支持技能列表滚动条拖拽")
        if self.before_action is not None:
            self.before_action()
        width = max(1, geometry.frame_width - 1)
        height = max(1, geometry.frame_height - 1)
        start = NormalizedPoint(
            geometry.x / width,
            geometry.thumb_center_y / height,
        )
        end = NormalizedPoint(
            geometry.x / width,
            max(0, min(height, int(target_y))) / height,
        )
        self.backend.drag(
            start,
            end,
            duration_ms=max(60, int(duration_ms)),
        )
        self.sleep(0.08)

    def move_to_top(self) -> bool:
        geometry = self.current_geometry()
        if geometry.at_top(tolerance=1):
            return False
        self._drag_to(
            geometry,
            geometry.top_clamp_y,
            duration_ms=self.config.scrollbar_drag_duration_ms,
        )
        self.step_count += 1
        return True

    def step(self, direction: str) -> None:
        if direction not in {"up", "down"}:
            raise ValueError("direction 必须为 up 或 down")
        geometry = self.current_geometry()
        target_y, should_drag = geometry.step_target_y(
            direction,
            self.config.scrollbar_step_fraction,
        )
        if should_drag:
            self._drag_to(
                geometry,
                target_y,
                duration_ms=self.config.scrollbar_drag_duration_ms,
            )
        self.step_count += 1

    def nudge(self, direction: str) -> None:
        if direction not in {"up", "down"}:
            raise ValueError("direction 必须为 up 或 down")
        geometry = self.current_geometry()
        target_y, should_drag = geometry.nudge_target_y(
            direction,
            self.config.scrollbar_nudge_fraction,
        )
        if should_drag:
            self._drag_to(
                geometry,
                target_y,
                duration_ms=self.config.scrollbar_nudge_duration_ms,
            )
        self.nudge_count += 1

    def at_boundary(
        self,
        direction: str,
        observation: TaskScreenObservation | None = None,
    ) -> bool:
        if direction not in {"up", "down"}:
            raise ValueError("direction 必须为 up 或 down")
        geometry = self._observation_geometry(
            observation,
            refetch_if_unstable=True,
        )
        if geometry is None:
            return False
        if direction == "up":
            return geometry.at_top(tolerance=2)
        return geometry.at_bottom(tolerance=2)

    def scroll_position(
        self,
        observation: TaskScreenObservation | None = None,
    ) -> float | None:
        geometry = self._observation_geometry(
            observation,
            refetch_if_unstable=True,
        )
        if geometry is None:
            return None
        span = geometry.max_center_y - geometry.min_center_y
        if span <= 0:
            if geometry.at_top(tolerance=2):
                return 0.0
            return 1.0
        value = (geometry.thumb_center_y - geometry.min_center_y) / span
        return round(max(0.0, min(1.0, float(value))), 6)

    def drag_to_position(self, position: float) -> bool:
        value = max(0.0, min(1.0, float(position)))
        moved = False
        max_attempts = max(1, int(self.config.scrollbar_position_max_attempts))
        tolerance = max(0, int(self.config.scrollbar_position_tolerance_pixels))
        for _attempt in range(max_attempts):
            geometry = self.current_geometry()
            span = geometry.max_center_y - geometry.min_center_y
            if span <= 0:
                return moved
            target_y = geometry.min_center_y + round(value * span)
            delta = target_y - geometry.thumb_center_y
            if abs(delta) <= tolerance:
                return moved
            # Pointer drags can undershoot by a few pixels due to the game's
            # drag threshold. Overshoot the pointer slightly in the direction
            # of travel, then let the next loop iteration verify and correct.
            lead = max(1, min(8, round(abs(delta) * 0.04)))
            pointer_target = target_y + (lead if delta > 0 else -lead)
            self._drag_to(
                geometry,
                pointer_target,
                duration_ms=self.config.scrollbar_drag_duration_ms,
            )
            self.step_count += 1
            moved = True
        return moved

    def diagnostics(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"scroll_strategy": self.strategy}
        if self.last_geometry is not None:
            payload["scrollbar"] = self.last_geometry.diagnostics()
        return payload


class ListStillnessWaiter:
    """Wait for consecutive visually unchanged captures without invoking OCR."""

    def __init__(
        self,
        capture_no_ocr: Callable[[], TaskScreenObservation],
        list_image: Callable[[TaskScreenObservation | None], np.ndarray | None],
        *,
        config: SkillListWheelConfig,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.capture_no_ocr = capture_no_ocr
        self.list_image = list_image
        self.config = config
        self.sleep = sleep
        self.poll_count = 0

    def capture_once(self) -> tuple[TaskScreenObservation, np.ndarray]:
        observation = self.capture_no_ocr()
        image = self.list_image(observation)
        if image is None or getattr(image, "size", 0) == 0:
            raise SkillListIntegrityError("无法获取技能列表区域图像")
        return observation, image

    def wait(self) -> tuple[TaskScreenObservation, np.ndarray]:
        previous_observation, previous_image = self.capture_once()
        required = max(2, int(self.config.stillness_frames))
        stable_count = 1
        for _ in range(max(2, int(self.config.max_still_polls))):
            self.sleep(max(0.0, float(self.config.still_poll_seconds)))
            current_observation, current_image = self.capture_once()
            self.poll_count += 1
            if frames_are_visually_unchanged(previous_image, current_image):
                stable_count += 1
                if stable_count >= required:
                    return current_observation, current_image
            else:
                stable_count = 1
            previous_observation = current_observation
            previous_image = current_image
        raise SkillListIntegrityError(
            "技能列表滚动后连续多次观察仍在移动，已停止操作"
        )


def _copy_offer(offer: SkillOffer) -> SkillOffer:
    return SkillOffer(
        skill_id=str(offer.skill_id),
        name=str(offer.name),
        hint_level=int(offer.hint_level),
        price=int(offer.price or 0),
        available=bool(offer.available),
        owned=bool(offer.owned),
        selected=bool(offer.selected),
        select_enabled=offer.select_enabled,
    )


def _merged_offer(existing: SkillOffer, current: SkillOffer) -> SkillOffer:
    price = int(existing.price or 0) or int(current.price or 0)
    owned = bool(existing.owned or current.owned)
    selected = False if owned else bool(existing.selected or current.selected)
    hint_level = max(int(existing.hint_level or 0), int(current.hint_level or 0))
    select_enabled = False if owned else (
        current.select_enabled
        if current.select_enabled is not None
        else existing.select_enabled
    )
    return SkillOffer(
        skill_id=str(existing.skill_id or current.skill_id),
        name=str(current.name or existing.name),
        hint_level=hint_level,
        price=price,
        available=bool(not owned and price > 0),
        owned=owned,
        selected=selected,
        select_enabled=select_enabled,
    )


def _catalog_from_entries(
    entries: Sequence[CatalogSkillEntry],
    pages: Sequence[SkillListPageSnapshot],
    *,
    reached_bottom: bool,
    diagnostics: Mapping[str, Any] | None = None,
) -> StitchedSkillCatalog:
    entries_tuple = tuple(entries)
    pages_tuple = tuple(pages)
    by_id = {entry.skill_id: entry for entry in entries_tuple}
    page_indices: dict[str, list[int]] = {}
    for page in pages_tuple:
        for row in page.confirmed_rows:
            skill_id = row.identity.skill_id
            indices = page_indices.setdefault(skill_id, [])
            if not indices or indices[-1] != page.page_index:
                indices.append(page.page_index)
    return StitchedSkillCatalog(
        skills=entries_tuple,
        by_id=by_id,
        page_indices_by_skill={key: tuple(value) for key, value in page_indices.items()},
        pages=pages_tuple,
        reached_bottom=bool(reached_bottom),
        diagnostics=dict(diagnostics or {}),
    )


def update_catalog_offers(
    catalog: StitchedSkillCatalog,
    offers: Sequence[SkillOffer],
) -> StitchedSkillCatalog:
    """Apply verified dynamic state updates to a frozen catalog."""

    replacements = {
        str(offer.skill_id): _copy_offer(offer)
        for offer in offers
        if str(offer.skill_id or "").strip()
    }
    if not replacements:
        return catalog
    entries = [
        replace(
            entry,
            offer=(
                _merged_offer(entry.offer, replacements[entry.skill_id])
                if entry.skill_id in replacements
                else entry.offer
            ),
        )
        for entry in catalog.skills
    ]
    return _catalog_from_entries(
        entries,
        catalog.pages,
        reached_bottom=catalog.reached_bottom,
        diagnostics=catalog.diagnostics,
    )


class SkillListStitcher:
    """Pure overlap validator and ordered catalog merger."""

    def __init__(self, config: SkillListWheelConfig | None = None) -> None:
        self.config = config or SkillListWheelConfig()

    @staticmethod
    def _row_map(page: SkillListPageSnapshot) -> dict[str, ScannedSkillRow]:
        result: dict[str, ScannedSkillRow] = {}
        for row in page.confirmed_rows:
            skill_id = row.identity.skill_id
            if skill_id in result:
                raise SkillListIntegrityError(
                    f"同一稳定页中出现重复技能身份：{skill_id}"
                )
            result[skill_id] = row
        return result

    def start(self, page: SkillListPageSnapshot) -> StitchedSkillCatalog:
        rows_by_id = self._row_map(page)
        entries = [
            CatalogSkillEntry(
                skill_id=row.identity.skill_id,
                name=row.identity.display_name,
                offer=_copy_offer(row.state.offer),
                first_page_index=page.page_index,
            )
            for row in page.confirmed_rows
            if row.identity.skill_id in rows_by_id
        ]
        return _catalog_from_entries(
            entries,
            (page,),
            reached_bottom=False,
        )

    @staticmethod
    def _visible_row_keys(row: ScannedSkillRow) -> tuple[str, ...]:
        """Return catalog-independent names for the text visible on this row."""

        values = (
            row.identity.display_name,
            row.identity.refined_name,
            row.candidate.compact_text,
            row.candidate.raw_text,
            row.candidate.normalized_text,
        )
        keys: list[str] = []
        for value in values:
            normalized = skill_name_key(value)
            if normalized and normalized not in keys:
                keys.append(normalized)
        return tuple(keys)

    def _match_visible_overlap(
        self,
        previous_page: SkillListPageSnapshot | None,
        page: SkillListPageSnapshot | None,
        *,
        direction: str = "down",
    ) -> list[tuple[ScannedSkillRow, ScannedSkillRow]]:
        """Match identical visible skills across adjacent pages.

        Matching is based on visible row identity/name, independent of the
        preset catalog. Preset membership is only used later to choose target
        skills to learn.
        """

        if previous_page is None or page is None:
            return []
        previous_rows = list(previous_page.rows)
        current_rows = list(page.rows)
        previous_keys = [
            frozenset(self._visible_row_keys(row)) for row in previous_rows
        ]
        current_keys = [
            frozenset(self._visible_row_keys(row)) for row in current_rows
        ]
        n, m = len(previous_keys), len(current_keys)
        if not n or not m:
            return []
        dp = [[0] * (m + 1) for _ in range(n + 1)]
        for i in range(1, n + 1):
            for j in range(1, m + 1):
                if (
                    previous_keys[i - 1]
                    and current_keys[j - 1]
                    and not previous_keys[i - 1].isdisjoint(current_keys[j - 1])
                ):
                    dp[i][j] = dp[i - 1][j - 1] + 1
                else:
                    dp[i][j] = max(dp[i - 1][j], dp[i][j - 1])
        matches: list[tuple[ScannedSkillRow, ScannedSkillRow]] = []
        tolerance = max(0.0, float(self.config.direction_tolerance_px))
        i, j = n, m
        while i > 0 and j > 0:
            if (
                previous_keys[i - 1]
                and current_keys[j - 1]
                and not previous_keys[i - 1].isdisjoint(current_keys[j - 1])
                and dp[i][j] == dp[i - 1][j - 1] + 1
            ):
                previous_row = previous_rows[i - 1]
                current_row = current_rows[j - 1]
                previous_y = float(previous_row.candidate.row_center_y)
                current_y = float(current_row.candidate.row_center_y)
                previous_index = int(previous_row.candidate.row_index)
                current_index = int(current_row.candidate.row_index)
                if direction == "down":
                    moved = current_y < previous_y - tolerance and current_index <= previous_index
                else:
                    moved = current_y > previous_y + tolerance and current_index >= previous_index
                if moved:
                    matches.append((previous_row, current_row))
                i -= 1
                j -= 1
            elif dp[i - 1][j] >= dp[i][j - 1]:
                i -= 1
            else:
                j -= 1
        matches.reverse()
        return matches

    def visible_overlap_rows(
        self,
        previous_page: SkillListPageSnapshot | None,
        page: SkillListPageSnapshot | None,
        *,
        direction: str = "down",
    ) -> list[dict[str, Any]]:
        return [
            {
                "previous_text": previous_row.candidate.compact_text,
                "current_text": current_row.candidate.compact_text,
                "previous_display_name": previous_row.identity.display_name,
                "current_display_name": current_row.identity.display_name,
                "previous_refined_name": previous_row.identity.refined_name,
                "current_refined_name": current_row.identity.refined_name,
                "previous_confirmed": previous_row.confirmed,
                "current_confirmed": current_row.confirmed,
                "current_skill_id": (
                    current_row.identity.skill_id if current_row.confirmed else ""
                ),
                "previous_row_index": previous_row.candidate.row_index,
                "current_row_index": current_row.candidate.row_index,
                "previous_y": round(float(previous_row.candidate.row_center_y), 3),
                "current_y": round(float(current_row.candidate.row_center_y), 3),
            }
            for previous_row, current_row in self._match_visible_overlap(
                previous_page,
                page,
                direction=direction,
            )
        ]

    def stitch(
        self,
        catalog: StitchedSkillCatalog,
        page: SkillListPageSnapshot,
        *,
        direction: str = "down",
    ) -> StitchedSkillCatalog:
        if direction not in {"up", "down"}:
            raise ValueError("direction 必须为 up 或 down")
        if not catalog.pages:
            return self.start(page)
        if catalog.pages[-1].list_image.shape != page.list_image.shape:
            raise SkillListIntegrityError("技能列表页面尺寸发生变化，缓存锚点失效")
        self._row_map(page)
        previous_page = catalog.pages[-1]
        visible_matches = self._match_visible_overlap(
            previous_page,
            page,
            direction=direction,
        )
        visible_anchor_count = len(visible_matches)
        minimum_anchors = max(1, int(self.config.min_overlap_anchors))
        if visible_anchor_count < minimum_anchors:
            raise SkillListIntegrityError(
                f"相邻页仅确认 {visible_anchor_count} 个重叠锚点，少于要求的 "
                f"{minimum_anchors} 个"
            )
        max_tail_misses = max(0, int(self.config.max_tail_misses))
        if direction == "down":
            previous_indices = {
                int(previous_row.candidate.row_index)
                for previous_row, _current_row in visible_matches
            }
            previous_tail_index = len(previous_page.rows) - 1
            if previous_tail_index >= 0 and not any(
                index >= previous_tail_index - max_tail_misses
                for index in previous_indices
            ):
                raise SkillListIntegrityError(
                    "重叠锚点未覆盖上一页尾部可见技能，拒绝扩展目录"
                )
            current_indices = {
                int(current_row.candidate.row_index)
                for _previous_row, current_row in visible_matches
            }
            if not any(index <= max_tail_misses for index in current_indices):
                raise SkillListIntegrityError(
                    "重叠锚点未覆盖当前页顶部可见技能，拒绝扩展目录"
                )
        entries = [
            replace(entry, offer=_copy_offer(entry.offer))
            for entry in catalog.skills
        ]
        entry_index = {entry.skill_id: index for index, entry in enumerate(entries)}
        for row in page.confirmed_rows:
            skill_id = row.identity.skill_id
            existing_index = entry_index.get(skill_id)
            if existing_index is not None:
                entries[existing_index] = replace(
                    entries[existing_index],
                    offer=_merged_offer(
                        entries[existing_index].offer,
                        row.state.offer,
                    ),
                )
                continue
            entry_index[skill_id] = len(entries)
            entries.append(
                CatalogSkillEntry(
                    skill_id=skill_id,
                    name=row.identity.display_name,
                    offer=_copy_offer(row.state.offer),
                    first_page_index=page.page_index,
                )
            )
        pages = list(catalog.pages)
        pages.append(page)
        return _catalog_from_entries(
            entries,
            pages,
            reached_bottom=False,
            diagnostics=catalog.diagnostics,
        )


class PageAnchorVerifier:
    """OCR-free visual anchor matching for cached list pages."""

    NAME_STRIP_RATIO = 0.54

    @classmethod
    def _name_strip(cls, image: np.ndarray) -> np.ndarray | None:
        if image is None or getattr(image, "size", 0) == 0 or image.ndim < 2:
            return None
        width = int(image.shape[1])
        if width < 4:
            return None
        return image[:, : max(2, int(round(width * cls.NAME_STRIP_RATIO)))]

    @classmethod
    def _edge_similarity(cls, cached: np.ndarray, current: np.ndarray) -> bool:
        first = cls._name_strip(cached)
        second = cls._name_strip(current)
        if first is None or second is None or first.shape != second.shape:
            return False
        first_gray = cv2.cvtColor(first, cv2.COLOR_BGR2GRAY)
        second_gray = cv2.cvtColor(second, cv2.COLOR_BGR2GRAY)
        first_edges = cv2.Canny(first_gray, 40, 100) > 0
        second_edges = cv2.Canny(second_gray, 40, 100) > 0
        first_count = int(first_edges.sum())
        second_count = int(second_edges.sum())
        if first_count == 0 or second_count == 0:
            return False
        kernel = np.ones((3, 3), dtype=np.uint8)
        first_dilated = cv2.dilate(first_edges.astype(np.uint8), kernel) > 0
        second_dilated = cv2.dilate(second_edges.astype(np.uint8), kernel) > 0
        recall = float((first_edges & second_dilated).sum()) / first_count
        precision = float((second_edges & first_dilated).sum()) / second_count
        if min(recall, precision) < 0.62:
            return False
        first_profile = first_edges.sum(axis=1).astype(np.float32)
        second_profile = second_edges.sum(axis=1).astype(np.float32)
        denominator = float(
            np.linalg.norm(first_profile) * np.linalg.norm(second_profile)
        )
        if denominator <= 0:
            return False
        cosine = float(np.dot(first_profile, second_profile) / denominator)
        return cosine >= 0.90

    @classmethod
    def matches(cls, page: SkillListPageSnapshot, current_image: np.ndarray | None) -> bool:
        if current_image is None or current_image.size == 0:
            return False
        if frames_are_visually_unchanged(page.list_image, current_image):
            return True
        return cls._edge_similarity(page.list_image, current_image)

    @classmethod
    def identify(
        cls,
        pages: Sequence[SkillListPageSnapshot],
        current_image: np.ndarray | None,
        *,
        near_index: int | None = None,
    ) -> SkillListPageSnapshot | None:
        if not pages or current_image is None:
            return None
        ordered = list(pages)
        if near_index is not None:
            ordered.sort(key=lambda page: abs(page.page_index - int(near_index)))
        matches = [page for page in ordered if cls.matches(page, current_image)]
        if not matches:
            return None
        if near_index is None:
            return matches[0]
        return min(matches, key=lambda page: abs(page.page_index - int(near_index)))


class SkillListScanSession:
    """Per-scan composition of the three stable reader stages."""

    def __init__(
        self,
        *,
        layout: AlarmSkillListLayout,
        identity_resolver: SkillIdentityResolver,
        dynamic_state_resolver: SkillDynamicStateResolver,
    ) -> None:
        self.layout = layout
        self.identity_resolver = identity_resolver
        self.dynamic_state_resolver = dynamic_state_resolver

    def _list_image(
        self,
        observation: TaskScreenObservation,
        image: np.ndarray | None = None,
    ) -> np.ndarray:
        if image is not None and getattr(image, "size", 0) > 0:
            return np.array(image, copy=True)
        bgr = observation.bgr
        if bgr is None:
            bgr = as_bgr(observation.captured)
        return crop_region(as_bgr(bgr), self.layout.list_box)

    def parse_page(
        self,
        observation: TaskScreenObservation,
        page_index: int,
        *,
        list_image: np.ndarray | None = None,
        allow_price_fallback: bool = False,
        allow_price_cache: bool = False,
        allow_identity_refinement: bool = True,
    ) -> SkillListPageSnapshot:
        parsed = parse_skill_list_page(observation, layout=self.layout)
        if parsed.description_omission is not DescriptionOmissionState.ON:
            raise SkillListIntegrityError(
                "列表滚动扫描期间技能说明省略未保持 ON，无法信任列表快照"
            )
        self.dynamic_state_resolver.begin_frame()
        scanned_rows: list[ScannedSkillRow] = []
        for candidate in parsed.rows:
            identity = self.identity_resolver.resolve(
                candidate,
                observation if allow_identity_refinement else None,
                # Identity is needed even when the + button is currently gray,
                # owned, or its green-color detection fails: such rows still
                # belong to the list and must be able to anchor page continuity.
                allow_refinement=allow_identity_refinement,
            )
            state = self.dynamic_state_resolver.resolve_row(
                candidate,
                identity,
                observation,
                width=parsed.width,
                height=parsed.height,
                allow_price_fallback=allow_price_fallback,
                allow_price_cache=allow_price_cache,
            )
            scanned_rows.append(
                ScannedSkillRow(
                    candidate=candidate,
                    identity=identity,
                    state=state,
                )
            )
        rows = tuple(scanned_rows)
        confirmed_rows = tuple(row for row in rows if row.confirmed)
        image = self._list_image(observation, list_image)
        return SkillListPageSnapshot(
            page_index=int(page_index),
            rows=rows,
            confirmed_rows=confirmed_rows,
            list_image=image,
            visual_signature=difference_hash(image),
            boundary="",
            observation=observation,
            decide_enabled=parsed.decide_enabled,
            skill_points_if_present=parsed.skill_points_if_present,
            width=parsed.width,
            height=parsed.height,
        )

    def finalize_catalog(self, catalog: StitchedSkillCatalog) -> StitchedSkillCatalog:
        """Backfill missing prices only after overlap merging finishes."""

        if not catalog.skills:
            return catalog
        entries = [
            replace(entry, offer=_copy_offer(entry.offer))
            for entry in catalog.skills
        ]
        entry_index = {entry.skill_id: index for index, entry in enumerate(entries)}
        occurrences: dict[int, list[tuple[SkillListPageSnapshot, ScannedSkillRow]]] = {}
        for page in catalog.pages:
            for row in page.confirmed_rows:
                index = entry_index.get(row.identity.skill_id)
                if index is None:
                    continue
                occurrences.setdefault(index, []).append((page, row))
        for index, items in occurrences.items():
            if entries[index].offer.price > 0:
                continue
            for _page, row in items:
                if row.state.offer.price > 0:
                    entries[index] = replace(
                        entries[index],
                        offer=_merged_offer(entries[index].offer, row.state.offer),
                    )
                    break
        missing_by_page: dict[int, list[tuple[int, SkillListPageSnapshot, ScannedSkillRow]]] = {}
        for index, items in occurrences.items():
            entry = entries[index]
            if entry.offer.price > 0 or entry.offer.owned:
                continue
            for page, row in items:
                if row.candidate.button_active_if_present and not row.candidate.owned_if_present:
                    missing_by_page.setdefault(page.page_index, []).append((index, page, row))
                    break
        for page_index in sorted(missing_by_page):
            page_items = missing_by_page[page_index]
            page = page_items[0][1]
            if page.observation is None:
                continue
            self.dynamic_state_resolver.begin_frame()
            for index, _page, row in page_items:
                state = self.dynamic_state_resolver.resolve_row(
                    row.candidate,
                    row.identity,
                    page.observation,
                    width=page.width,
                    height=page.height,
                    allow_price_fallback=True,
                    allow_price_cache=False,
                )
                if state.offer.price > 0:
                    entries[index] = replace(
                        entries[index],
                        offer=_merged_offer(entries[index].offer, state.offer),
                    )
        return _catalog_from_entries(
            entries,
            catalog.pages,
            reached_bottom=catalog.reached_bottom,
            diagnostics=catalog.diagnostics,
        )


class SkillListWheelScanner:
    """Orchestrate wheel steps, stillness, one OCR per stable page and stitching."""

    def __init__(
        self,
        session: SkillListScanSession,
        wheel: WheelController,
        stillness: ListStillnessWaiter,
        observe_with_ocr: Callable[[TaskScreenObservation], TaskScreenObservation],
        list_image: Callable[[TaskScreenObservation | None], np.ndarray | None],
        *,
        config: SkillListWheelConfig | None = None,
        event_log: Any | None = None,
    ) -> None:
        self.session = session
        self.wheel = wheel
        self.stillness = stillness
        self.observe_with_ocr = observe_with_ocr
        self.list_image = list_image
        self.config = config or wheel.config
        self.event_log = event_log
        self.stitcher = SkillListStitcher(self.config)
        self._ocr_count = 0
        self._reused_initial_ocr = False

    def _event(self, kind: str, message: str, **details: Any) -> None:
        if self.event_log is None:
            return
        try:
            self.event_log.write(kind, message, **details)
        except Exception:
            return

    @staticmethod
    def _same_list_image(first: np.ndarray | None, second: np.ndarray | None) -> bool:
        if first is None or second is None:
            return False
        try:
            return frames_are_visually_unchanged(first, second)
        except Exception:
            return False

    def _ocr_still(self, still: TaskScreenObservation) -> TaskScreenObservation:
        observation = self.observe_with_ocr(still)
        if observation is None:
            raise SkillListIntegrityError("稳定技能列表页面未能完成整窗 OCR")
        if observation.ocr is None:
            error = str(getattr(observation, "ocr_error", "") or "未返回 OCR 结果")
            raise SkillListIntegrityError(f"稳定技能列表页面 OCR 失败：{error}")
        self._ocr_count += 1
        return observation

    def _move_to_top(
        self,
        initial_observation: TaskScreenObservation | None,
    ) -> tuple[TaskScreenObservation, np.ndarray]:
        initial_image = self.list_image(initial_observation)
        can_reuse_initial = bool(
            initial_observation is not None
            and initial_observation.ocr is not None
            and initial_image is not None
        )
        if not can_reuse_initial:
            _baseline_obs, baseline_image = self.stillness.wait()
            current_image = baseline_image
        else:
            current_image = initial_image
        mover = getattr(self.wheel, "move_to_top", None)
        if callable(mover):
            mover()
            still_observation, stable_image = self.stillness.wait()
            if not self._boundary_confirmed("up", still_observation):
                raise SkillListIntegrityError(
                    "技能列表滚动条未确认到达顶部，无法证明目录完整性"
                )
            if can_reuse_initial and self._same_list_image(initial_image, stable_image):
                self._reused_initial_ocr = True
                assert initial_observation is not None
                assert initial_image is not None
                return initial_observation, initial_image
            observation = self._ocr_still(still_observation)
            return observation, stable_image
        for _ in range(max(1, int(self.config.max_pages))):
            self.wheel.step("up")
            still_observation, stable_image = self.stillness.wait()
            if self._same_list_image(current_image, stable_image):
                if not self._boundary_confirmed("up", still_observation):
                    raise SkillListIntegrityError(
                        "技能列表向上滚动后无位移，但滚动条未确认到达顶部，无法证明目录完整性"
                    )
                if can_reuse_initial and self._same_list_image(initial_image, stable_image):
                    self._reused_initial_ocr = True
                    assert initial_observation is not None
                    assert initial_image is not None
                    return initial_observation, initial_image
                observation = self._ocr_still(still_observation)
                return observation, stable_image
            current_image = stable_image
        raise SkillListIntegrityError("技能列表向上滚动达到上限，仍未确认顶部")

    def _boundary_confirmed(
        self,
        direction: str,
        observation: TaskScreenObservation | None,
    ) -> bool:
        verifier = getattr(self.wheel, "at_boundary", None)
        if not callable(verifier):
            return True
        return bool(verifier(direction, observation))

    def _scroll_position_for(
        self,
        observation: TaskScreenObservation | None,
    ) -> float | None:
        getter = getattr(self.wheel, "scroll_position", None)
        if not callable(getter):
            return None
        try:
            return getter(observation)
        except Exception:
            return None

    @staticmethod
    def _page_row_diagnostics(page: SkillListPageSnapshot) -> list[dict[str, Any]]:
        return [
            {
                "text": row.candidate.raw_text,
                "compact_text": row.candidate.compact_text,
                "confirmed": row.confirmed,
                "skill_id": row.identity.skill_id if row.confirmed else "",
                "refined_name": row.identity.refined_name,
                "refinement_status": row.identity.refinement_status,
                "owned": bool(row.candidate.owned_if_present),
                "button_active": bool(row.candidate.button_active_if_present),
                "price": row.candidate.price_if_present,
            }
            for row in page.rows[:8]
        ]

    @staticmethod
    def _is_recoverable_overlap_error(error: SkillListIntegrityError) -> bool:
        message = str(error)
        return any(
            marker in message
            for marker in ("重叠锚点", "滚动位移", "已知尾部")
        )

    def _recover_overlap(
        self,
        catalog: StitchedSkillCatalog,
        failed_page: SkillListPageSnapshot,
        error: SkillListIntegrityError,
    ) -> tuple[StitchedSkillCatalog, SkillListPageSnapshot, np.ndarray] | None:
        """Nudge backward by single notches and retry only the weak page."""

        if not catalog.pages or not callable(getattr(self.wheel, "nudge", None)):
            return None
        previous_page = catalog.pages[-1]
        failed_image = failed_page.list_image
        failed_visible_overlap = self.stitcher.visible_overlap_rows(
            previous_page,
            failed_page,
            direction="down",
        )
        failed_overlap_ids = [
            row.identity.skill_id
            for row in failed_page.confirmed_rows
            if row.identity.skill_id in catalog.by_id
        ]
        seen_images: list[np.ndarray] = [failed_image]
        max_nudges = max(1, int(self.config.overlap_recovery_nudges))
        for nudge_count in range(1, max_nudges + 1):
            try:
                self.wheel.nudge("up")
            except SkillListWheelUnsupported:
                return None
            still_observation, stable_image = self.stillness.wait()
            if PageAnchorVerifier.matches(previous_page, stable_image):
                self._event(
                    "task.skill_selection.wheel_overlap_recovery_failed",
                    "单格回退已到达上一稳定页，没有可用的中间重叠页",
                    nudge_count=nudge_count,
                    original_error=str(error),
                    failed_visible_overlap_count=len(failed_visible_overlap),
                    failed_visible_overlap_rows=failed_visible_overlap,
                    failed_overlap_skill_ids=failed_overlap_ids,
                )
                return None
            if self._same_list_image(failed_image, stable_image):
                # A partial scrollbar drag can be below the game's movement
                # threshold. Keep nudging until the bounded budget is spent.
                continue
            if any(self._same_list_image(seen, stable_image) for seen in seen_images[1:]):
                break
            seen_images.append(stable_image)
            observation = self._ocr_still(still_observation)
            candidate_page = self.session.parse_page(
                observation,
                len(catalog.pages),
                list_image=stable_image,
            )
            scroll_position = self._scroll_position_for(still_observation)
            if scroll_position is not None:
                candidate_page = replace(
                    candidate_page,
                    scroll_position=scroll_position,
                )
            visible_overlap = self.stitcher.visible_overlap_rows(
                previous_page,
                candidate_page,
                direction="down",
            )
            try:
                recovered = self.stitcher.stitch(
                    catalog,
                    candidate_page,
                    direction="down",
                )
            except SkillListIntegrityError:
                continue
            self._event(
                "task.skill_selection.wheel_scan_recovered",
                "列表页面重叠不足，已通过单格回退恢复连续扫描",
                page_index=candidate_page.page_index,
                nudge_count=nudge_count,
                confirmed_row_count=len(candidate_page.confirmed_rows),
                catalog_skill_count=len(recovered.skills),
                confirmed_skill_ids=[
                    row.identity.skill_id for row in candidate_page.confirmed_rows
                ],
                overlap_skill_ids=[
                    row.identity.skill_id
                    for row in candidate_page.confirmed_rows
                    if row.identity.skill_id in catalog.by_id
                ],
                visible_overlap_count=len(visible_overlap),
                visible_overlap_rows=visible_overlap,
                scroll_position=candidate_page.scroll_position,
                recovered_rows=self._page_row_diagnostics(candidate_page),
                original_error=str(error),
                failed_overlap_skill_ids=failed_overlap_ids,
                failed_page_rows=self._page_row_diagnostics(failed_page),
            )
            return recovered, candidate_page, stable_image
        self._event(
            "task.skill_selection.wheel_overlap_recovery_failed",
            "列表页面重叠不足，局部单格回退未能补证",
            nudge_count=nudge_count,
            original_error=str(error),
            failed_visible_overlap_count=len(failed_visible_overlap),
            failed_visible_overlap_rows=failed_visible_overlap,
            failed_overlap_skill_ids=failed_overlap_ids,
            failed_page_rows=self._page_row_diagnostics(failed_page),
        )
        return None

    def scan(
        self,
        initial_observation: TaskScreenObservation | None = None,
    ) -> StitchedSkillCatalog:
        top_observation, top_image = self._move_to_top(initial_observation)
        first_page = self.session.parse_page(
            top_observation,
            0,
            list_image=top_image,
        )
        top_position = self._scroll_position_for(top_observation)
        if top_position is not None:
            first_page = replace(first_page, scroll_position=top_position)
        catalog = self.stitcher.start(first_page)
        current_image = top_image
        reached_bottom = False
        recoveries_used = 0
        for _ in range(max(1, int(self.config.max_pages))):
            self.wheel.step("down")
            still_observation, stable_image = self.stillness.wait()
            if self._same_list_image(current_image, stable_image):
                if not self._boundary_confirmed("down", still_observation):
                    raise SkillListIntegrityError(
                        "技能列表滚动后无位移，但滚动条未确认到达底部，停止扫描并保留现场"
                    )
                reached_bottom = True
                pages = list(catalog.pages)
                if pages:
                    pages[-1] = replace(pages[-1], boundary="bottom")
                catalog = _catalog_from_entries(
                    catalog.skills,
                    pages,
                    reached_bottom=True,
                    diagnostics=catalog.diagnostics,
                )
                self._event(
                    "task.skill_selection.wheel_scan_boundary",
                    "技能列表滚动已到达底部边界",
                    page_count=len(catalog.pages),
                )
                break
            page_index = len(catalog.pages)
            observation = self._ocr_still(still_observation)
            page = self.session.parse_page(
                observation,
                page_index,
                list_image=stable_image,
            )
            scroll_position = self._scroll_position_for(still_observation)
            if scroll_position is not None:
                page = replace(page, scroll_position=scroll_position)
            previous_page = catalog.pages[-1]
            previous_catalog_ids = set(catalog.by_id)
            overlap_skill_ids = [
                row.identity.skill_id
                for row in page.confirmed_rows
                if row.identity.skill_id in catalog.by_id
            ]
            visible_overlap_rows = self.stitcher.visible_overlap_rows(
                previous_page,
                page,
                direction="down",
            )
            try:
                catalog = self.stitcher.stitch(catalog, page, direction="down")
            except SkillListIntegrityError as exc:
                recovered = None
                recovery_allowed = (
                    recoveries_used < max(0, int(self.config.max_overlap_recoveries))
                    and self._is_recoverable_overlap_error(exc)
                )
                if recovery_allowed:
                    recovered = self._recover_overlap(catalog, page, exc)
                    if recovered is None:
                        recoveries_used += 1
                if recovered is None:
                    self._event(
                        "task.skill_selection.wheel_scan_page_rejected",
                        "列表页面无法证明连续重叠，停止扩展目录",
                        page_index=page.page_index,
                        confirmed_row_count=len(page.confirmed_rows),
                        confirmed_skill_ids=[
                            row.identity.skill_id for row in page.confirmed_rows
                        ],
                        overlap_skill_ids=overlap_skill_ids,
                        confirmed_overlap_count=len(overlap_skill_ids),
                        visible_overlap_count=len(visible_overlap_rows),
                        visible_overlap_rows=visible_overlap_rows,
                        catalog_skill_ids=[entry.skill_id for entry in catalog.skills],
                        recoveries_used=recoveries_used,
                        max_overlap_recoveries=max(
                            0,
                            int(self.config.max_overlap_recoveries),
                        ),
                        scroll_position=page.scroll_position,
                        raw_rows=self._page_row_diagnostics(page),
                        error=str(exc),
                        recovery_attempted=recovery_allowed,
                    )
                    raise
                catalog, page, stable_image = recovered
                recoveries_used += 1
            accepted_overlap_ids = [
                row.identity.skill_id
                for row in page.confirmed_rows
                if row.identity.skill_id in previous_catalog_ids
            ]
            accepted_visible_overlap = self.stitcher.visible_overlap_rows(
                previous_page,
                page,
                direction="down",
            )
            current_image = stable_image
            self._event(
                "task.skill_selection.wheel_scan_page",
                "已完成一页稳定技能列表的整窗 OCR 与拼接",
                page_index=page.page_index,
                confirmed_row_count=len(page.confirmed_rows),
                catalog_skill_count=len(catalog.skills),
                confirmed_overlap_count=len(accepted_overlap_ids),
                confirmed_overlap_skill_ids=accepted_overlap_ids,
                visible_overlap_count=len(accepted_visible_overlap),
                visible_overlap_rows=accepted_visible_overlap,
                scroll_position=page.scroll_position,
            )
        if not reached_bottom:
            raise SkillListIntegrityError(
                f"技能列表滚动达到 {self.config.max_pages} 页上限，仍未确认底部"
            )
        if len(catalog.pages) < 2:
            raise SkillListIntegrityError(
                "技能列表滚动未产生任何已确认位移，无法区分单页列表与滚动输入无效"
            )
        catalog = self.session.finalize_catalog(catalog)
        digits = hashlib.sha256(
            "|".join(page.visual_signature for page in catalog.pages).encode("utf-8")
        ).hexdigest()[:16]
        diagnostics = dict(catalog.diagnostics)
        controller_diagnostics = getattr(self.wheel, "diagnostics", None)
        if callable(controller_diagnostics):
            diagnostics.update(controller_diagnostics())
        scroll_strategy = str(getattr(self.wheel, "strategy", "wheel") or "wheel")
        diagnostics.update(
            {
                "page_count": len(catalog.pages),
                "ocr_count": self._ocr_count,
                "reused_initial_ocr": self._reused_initial_ocr,
                "scroll_strategy": scroll_strategy,
                "wheel_steps": self.wheel.step_count,
                "wheel_nudges": int(getattr(self.wheel, "nudge_count", 0) or 0),
                "overlap_recoveries": recoveries_used,
                "still_polls": self.stillness.poll_count,
                "visual_digest": digits,
            }
        )
        catalog = _catalog_from_entries(
            catalog.skills,
            catalog.pages,
            reached_bottom=True,
            diagnostics=diagnostics,
        )
        self._event(
            "task.skill_selection.wheel_scan_completed",
            "技能列表滚动扫描完成",
            page_count=len(catalog.pages),
            skill_count=len(catalog.skills),
            ocr_count=self._ocr_count,
            reused_initial_ocr=self._reused_initial_ocr,
            scroll_strategy=scroll_strategy,
            scrollbar=diagnostics.get("scrollbar"),
            wheel_steps=self.wheel.step_count,
            wheel_nudges=int(getattr(self.wheel, "nudge_count", 0) or 0),
            overlap_recoveries=recoveries_used,
            still_polls=self.stillness.poll_count,
            visual_digest=digits,
        )
        return catalog
