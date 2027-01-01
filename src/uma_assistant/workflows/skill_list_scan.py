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

    def _previous_y(
        self,
        catalog: StitchedSkillCatalog,
        skill_id: str,
    ) -> float | None:
        for page in reversed(catalog.pages):
            for row in page.confirmed_rows:
                if row.identity.skill_id == skill_id:
                    return float(row.candidate.row_center_y)
        return None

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
        rows_by_id = self._row_map(page)
        catalog_ids = [entry.skill_id for entry in catalog.skills]
        catalog_index = {skill_id: index for index, skill_id in enumerate(catalog_ids)}
        known_rows = [
            row
            for row in page.confirmed_rows
            if row.identity.skill_id in catalog_index
        ]
        new_rows = [
            row
            for row in page.confirmed_rows
            if row.identity.skill_id not in catalog_index
        ]
        known_indices = [catalog_index[row.identity.skill_id] for row in known_rows]
        if known_indices != sorted(known_indices) or len(set(known_indices)) != len(known_indices):
            raise SkillListIntegrityError("重叠技能顺序与已确认目录冲突")
        if new_rows and known_rows:
            last_known_position = max(
                row.candidate.row_index for row in known_rows
            )
            first_new_position = min(
                row.candidate.row_index for row in new_rows
            )
            if first_new_position < last_known_position:
                raise SkillListIntegrityError("新技能区出现在已知尾部之前，无法证明列表连续")
        anchors = len(known_rows)
        if new_rows and anchors < max(1, int(self.config.min_overlap_anchors)):
            raise SkillListIntegrityError(
                f"相邻页仅确认 {anchors} 个重叠锚点，少于要求的 "
                f"{self.config.min_overlap_anchors} 个"
            )
        if not new_rows and anchors < max(1, int(self.config.min_overlap_anchors)):
            raise SkillListIntegrityError("当前页缺少足够重叠锚点，无法证明滚动位置")
        if new_rows:
            highest_known_index = max(known_indices)
            required_tail = max(
                0,
                len(catalog.skills) - 1 - max(0, int(self.config.max_tail_misses)),
            )
            if highest_known_index < required_tail:
                raise SkillListIntegrityError("重叠锚点未覆盖已知目录尾部，拒绝扩展目录")

        moved_in_direction = 0
        for row in known_rows:
            skill_id = row.identity.skill_id
            previous_y = self._previous_y(catalog, skill_id)
            if previous_y is None:
                continue
            delta = float(row.candidate.row_center_y) - previous_y
            if direction == "down":
                expected = delta < 0
            else:
                expected = delta > 0
            if expected and abs(delta) > self.config.direction_tolerance_px:
                moved_in_direction += 1
            elif not expected and abs(delta) > self.config.direction_tolerance_px:
                raise SkillListIntegrityError("页面技能移动方向与扫描方向相反")
        if moved_in_direction == 0:
            raise SkillListIntegrityError("重叠锚点没有显示预期的滚动位移")

        entries = [
            replace(entry, offer=_copy_offer(entry.offer))
            for entry in catalog.skills
        ]
        for row in known_rows:
            index = catalog_index[row.identity.skill_id]
            entries[index] = replace(
                entries[index],
                offer=_merged_offer(entries[index].offer, row.state.offer),
            )
        for row in new_rows:
            skill_id = row.identity.skill_id
            if skill_id in rows_by_id and any(entry.skill_id == skill_id for entry in entries):
                raise SkillListIntegrityError(f"新技能身份重复：{skill_id}")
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
                "滚轮扫描期间技能说明省略未保持 ON，无法信任列表快照"
            )
        self.dynamic_state_resolver.begin_frame()
        scanned_rows: list[ScannedSkillRow] = []
        for candidate in parsed.rows:
            button_available = bool(
                not candidate.owned_if_present
                and candidate.button_active_if_present
            )
            identity = self.identity_resolver.resolve(
                candidate,
                observation
                if allow_identity_refinement and button_available
                else None,
                allow_refinement=allow_identity_refinement and button_available,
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
        for _ in range(max(1, int(self.config.max_pages))):
            self.wheel.step("up")
            still_observation, stable_image = self.stillness.wait()
            if self._same_list_image(current_image, stable_image):
                if can_reuse_initial and self._same_list_image(initial_image, stable_image):
                    self._reused_initial_ocr = True
                    assert initial_observation is not None
                    assert initial_image is not None
                    return initial_observation, initial_image
                observation = self._ocr_still(still_observation)
                return observation, stable_image
            current_image = stable_image
        raise SkillListIntegrityError("技能列表向上滚轮达到上限，仍未确认顶部")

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
        catalog = self.stitcher.start(first_page)
        current_image = top_image
        reached_bottom = False
        for _ in range(max(1, int(self.config.max_pages))):
            self.wheel.step("down")
            still_observation, stable_image = self.stillness.wait()
            if self._same_list_image(current_image, stable_image):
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
                    "技能列表滚轮已到达底部边界",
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
            catalog = self.stitcher.stitch(catalog, page, direction="down")
            current_image = stable_image
            self._event(
                "task.skill_selection.wheel_scan_page",
                "已完成一页稳定技能列表的整窗 OCR 与拼接",
                page_index=page_index,
                confirmed_row_count=len(page.confirmed_rows),
                catalog_skill_count=len(catalog.skills),
            )
        if not reached_bottom:
            raise SkillListIntegrityError(
                f"技能列表滚轮达到 {self.config.max_pages} 页上限，仍未确认底部"
            )
        catalog = self.session.finalize_catalog(catalog)
        digits = hashlib.sha256(
            "|".join(page.visual_signature for page in catalog.pages).encode("utf-8")
        ).hexdigest()[:16]
        diagnostics = dict(catalog.diagnostics)
        diagnostics.update(
            {
                "page_count": len(catalog.pages),
                "ocr_count": self._ocr_count,
                "reused_initial_ocr": self._reused_initial_ocr,
                "wheel_steps": self.wheel.step_count,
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
            "技能列表滚轮扫描完成",
            page_count=len(catalog.pages),
            skill_count=len(catalog.skills),
            ocr_count=self._ocr_count,
            reused_initial_ocr=self._reused_initial_ocr,
            wheel_steps=self.wheel.step_count,
            still_polls=self.stillness.poll_count,
            visual_digest=digits,
        )
        return catalog
