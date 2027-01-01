from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Any

from uma_assistant.assets.ui_pack import UiPack, UiTemplate
from uma_assistant.devices.base import CapturedViewport
from uma_assistant.recognition.image_analysis import (
    TemplateMatch,
    UiTemplateMatcher,
    VisualPageHint,
    as_bgr,
)
from uma_assistant.recognition.uma_pages import classify_ocr_lines, compact_ocr_text
from uma_assistant.recognition.windows_ocr import OcrResult
from uma_assistant.runtime.screenshots import save_bgra_png
from uma_assistant.workflows.page_contracts import PageKind
from uma_assistant.workflows.page_loading import is_loading_text
from uma_assistant.workflows.task_viewport import ViewportCheck, ViewportGuard


class TaskScreenObserverError(RuntimeError):
    """Raised when the multi-round observer cannot safely continue."""


class StopAnchorStatus(str, Enum):
    ACTIVE = "active"
    RESERVED = "reserved"


@dataclass(frozen=True, slots=True)
class StopPointAnchor:
    key: str
    page_kind: str
    template_name: str = ""
    status: StopAnchorStatus = StopAnchorStatus.ACTIVE
    enabled: bool = True
    priority: int = 100

    @property
    def reserved(self) -> bool:
        return self.status is StopAnchorStatus.RESERVED


ALARM_FAILURE_STOP_ANCHOR = StopPointAnchor(
    key="alarm_failure",
    page_kind=PageKind.ALARM_FAILURE,
    template_name="Task.Stop.AlarmFailure",
    priority=200,
)
COMPLETION_CONFIRM_STOP_ANCHOR = StopPointAnchor(
    key="completion_confirm",
    page_kind=PageKind.COMPLETION_CONFIRM,
    template_name="Task.Stop.CompletionConfirm",
    priority=100,
)
HOT_SPRING_EVENT_STOP_ANCHOR = StopPointAnchor(
    key="hot_spring_event",
    page_kind=PageKind.HOT_SPRING_EVENT,
    template_name="Task.Stop.HotSpringEvent",
    priority=150,
)

DEFAULT_STOP_POINT_ANCHORS: tuple[StopPointAnchor, ...] = (
    ALARM_FAILURE_STOP_ANCHOR,
    COMPLETION_CONFIRM_STOP_ANCHOR,
    HOT_SPRING_EVENT_STOP_ANCHOR,
)


class StopPointRegistry:
    """Named stop-anchor extension point used by the Auto intervention watcher."""

    def __init__(self, anchors: tuple[StopPointAnchor, ...] | list[StopPointAnchor]) -> None:
        normalized: list[StopPointAnchor] = []
        seen: set[str] = set()
        for anchor in anchors:
            key = str(anchor.key or "").strip()
            if not key:
                raise ValueError("停止点锚点必须提供 key")
            if key in seen:
                raise ValueError(f"停止点锚点 key 重复：{key}")
            if not str(anchor.page_kind or "").strip():
                raise ValueError(f"停止点锚点缺少页面类型：{key}")
            if not anchor.reserved and not str(anchor.template_name or "").strip():
                raise ValueError(f"启用中的停止点锚点缺少模板名：{key}")
            seen.add(key)
            normalized.append(replace(anchor, key=key))
        self.anchors = tuple(normalized)
        self._by_key = {anchor.key: anchor for anchor in self.anchors}

    @classmethod
    def default(cls) -> StopPointRegistry:
        return cls(DEFAULT_STOP_POINT_ANCHORS)

    @property
    def active(self) -> tuple[StopPointAnchor, ...]:
        return tuple(
            anchor
            for anchor in self.anchors
            if anchor.enabled and not anchor.reserved
        )

    @property
    def reserved(self) -> tuple[StopPointAnchor, ...]:
        return tuple(anchor for anchor in self.anchors if anchor.reserved)

    def get(self, key: str) -> StopPointAnchor:
        try:
            return self._by_key[key]
        except KeyError as exc:
            raise KeyError(f"未知停止点锚点：{key}") from exc

    def activate(self, key: str, template_name: str) -> StopPointRegistry:
        """Enable a reserved stop point after its real template is calibrated."""

        template_name = str(template_name or "").strip()
        if not template_name:
            raise ValueError("启用停止点锚点必须提供模板名")
        current = self.get(key)
        updated = replace(
            current,
            template_name=template_name,
            status=StopAnchorStatus.ACTIVE,
            enabled=True,
        )
        return StopPointRegistry(
            [updated if anchor.key == key else anchor for anchor in self.anchors]
        )


@dataclass(frozen=True, slots=True)
class StopAnchorHit:
    anchor: StopPointAnchor
    match: TemplateMatch


@dataclass(slots=True)
class InterventionProbeResult:
    captured: CapturedViewport
    bgr: Any
    hit: StopAnchorHit | None
    duration_ms: int
    active_anchor_count: int
    reserved_anchor_count: int


class AutoInterventionWatcher:
    """Low-frequency in-memory anchor probe for the Auto phase.

    A probe never writes a screenshot and never invokes OCR. Only a small set
    of active stop-point templates is matched. The captured frame is returned
    so the observer can reuse it after a hit.
    """

    def __init__(
        self,
        backend,
        template_matcher: UiTemplateMatcher,
        *,
        registry: StopPointRegistry | None = None,
        probe_interval_seconds: float = 3.0,
        max_probe_interval_seconds: float = 15.0,
        viewport_guard: ViewportGuard | None = None,
        screenshots_dir: str | Path | None = None,
        aspect_ratio_tolerance: float = 0.05,
        layout_key: str = "",
        layout_key_provider=None,
        control=None,
        event_log=None,
        sleep=time.sleep,
    ) -> None:
        self.backend = backend
        self.template_matcher = template_matcher
        self.registry = registry or StopPointRegistry.default()
        self.ui_pack: UiPack = template_matcher.ui_pack
        self.probe_interval_seconds = max(0.0, float(probe_interval_seconds))
        self.max_probe_interval_seconds = max(
            self.probe_interval_seconds,
            float(max_probe_interval_seconds),
        )
        self.control = control
        self.event_log = event_log
        self.sleep = sleep
        self.viewport_guard = viewport_guard or ViewportGuard(
            backend,
            aspect_ratio_tolerance=aspect_ratio_tolerance,
            layout_key=layout_key,
            layout_key_provider=layout_key_provider,
            screenshots_dir=screenshots_dir,
            control=control,
            event_log=event_log,
        )
        self._active_templates, self._missing_template_keys = self._resolve_anchors()

    def _checkpoint(self, name: str) -> None:
        if self.control is not None:
            self.control.checkpoint(name)

    def _event(self, kind: str, message: str, **details: Any) -> None:
        if self.event_log is not None:
            self.event_log.write(kind, message, **details)

    def _resolve_anchors(
        self,
    ) -> tuple[list[tuple[StopPointAnchor, UiTemplate]], list[str]]:
        resolved: list[tuple[StopPointAnchor, UiTemplate]] = []
        missing: list[str] = []
        for anchor in self.registry.active:
            template = self.ui_pack.templates.get(anchor.template_name)
            if template is None:
                missing.append(anchor.key)
                continue
            resolved.append((anchor, template))
        return resolved, missing

    @property
    def available_anchor_keys(self) -> tuple[str, ...]:
        return tuple(anchor.key for anchor, _template in self._active_templates)

    @property
    def unavailable_anchor_keys(self) -> tuple[str, ...]:
        return tuple(self._missing_template_keys)

    @property
    def reserved_anchor_keys(self) -> tuple[str, ...]:
        return tuple(anchor.key for anchor in self.registry.reserved)

    def _ensure_ready(self) -> None:
        if self._missing_template_keys:
            missing = ", ".join(self._missing_template_keys)
            raise TaskScreenObserverError(
                f"停止点锚点模板尚未标定：{missing}"
            )
        if not self._active_templates:
            raise TaskScreenObserverError(
                "没有可用的停止点锚点模板，无法开始 Auto 停止点探测"
            )

    def probe_once(self) -> InterventionProbeResult:
        self._ensure_ready()
        self._checkpoint("task_observer:viewport_check")
        self.viewport_guard.ensure()
        self._checkpoint("task_observer:anchor_probe")
        started = time.perf_counter()
        captured = self.backend.capture_game_viewport()
        bgr = as_bgr(captured)
        candidates: list[StopAnchorHit] = []
        match_attempts: list[dict[str, Any]] = []
        for anchor, template in self._active_templates:
            match = self.template_matcher.match(bgr, template)
            matched = bool(match is not None and match.matched)
            match_attempts.append(
                {
                    "anchor_key": anchor.key,
                    "template_name": template.name,
                    "score": round(float(match.score), 4) if match is not None else 0.0,
                    "threshold": round(float(template.threshold), 4),
                    "matched": matched,
                }
            )
            if not matched:
                continue
            assert match is not None
            candidates.append(StopAnchorHit(anchor=anchor, match=match))
        hit = (
            max(
                candidates,
                key=lambda item: (item.match.score, item.anchor.priority),
            )
            if candidates
            else None
        )
        result = InterventionProbeResult(
            captured=captured,
            bgr=bgr,
            hit=hit,
            duration_ms=round((time.perf_counter() - started) * 1000),
            active_anchor_count=len(self._active_templates),
            reserved_anchor_count=len(self.registry.reserved),
        )
        best_attempt = (
            max(match_attempts, key=lambda item: float(item["score"]))
            if match_attempts
            else {
                "anchor_key": "",
                "template_name": "",
                "score": 0.0,
                "threshold": 0.0,
                "matched": False,
            }
        )
        self._event(
            "task.observer.anchor_probe",
            "Auto 停止点锚点探测完成",
            hit=hit is not None,
            anchor_key=hit.anchor.key if hit is not None else "",
            page_kind=hit.anchor.page_kind if hit is not None else "",
            score=round(hit.match.score, 4) if hit is not None else 0.0,
            best_score=best_attempt["score"],
            best_anchor_key=best_attempt["anchor_key"],
            best_matches=sorted(
                match_attempts,
                key=lambda item: float(item["score"]),
                reverse=True,
            ),
            active_anchor_count=result.active_anchor_count,
            reserved_anchor_count=result.reserved_anchor_count,
            unavailable_anchor_keys=list(self._missing_template_keys),
            capture_bytes=len(captured.data),
            duration_ms=result.duration_ms,
        )
        return result

    def wait_for_intervention(
        self,
        *,
        max_probes: int | None = None,
    ) -> InterventionProbeResult | None:
        self._ensure_ready()
        probe_limit = max(1, int(max_probes)) if max_probes is not None else None
        probes = 0
        slow_streak = 0
        while probe_limit is None or probes < probe_limit:
            result = self.probe_once()
            probes += 1
            if result.hit is not None:
                return result
            if probe_limit is not None and probes >= probe_limit:
                return None
            self._checkpoint("task_observer:anchor_wait")
            if result.duration_ms >= 1500:
                slow_streak += 3
            elif result.duration_ms >= 500:
                slow_streak += 1
            elif result.duration_ms < 250:
                slow_streak = 0
            next_interval = self.probe_interval_seconds
            if slow_streak > 0 and self.probe_interval_seconds > 0:
                multiplier = min(5.0, 1.5 ** slow_streak)
                next_interval = min(
                    self.max_probe_interval_seconds,
                    self.probe_interval_seconds * multiplier,
                )
                self._event(
                    "task.observer.anchor_probe_backoff",
                    "Auto 锚点探测耗时偏高，已降低探测频率",
                    probe_duration_ms=result.duration_ms,
                    slow_streak=slow_streak,
                    next_interval_seconds=round(next_interval, 3),
                    max_probe_interval_seconds=self.max_probe_interval_seconds,
                )
            self.sleep(next_interval)
        return None


@dataclass(slots=True)
class TaskScreenObservation:
    captured: CapturedViewport
    bgr: Any
    image_path: str
    ocr: OcrResult | None
    ocr_text: str
    ocr_page_hint: str
    ocr_error: str
    visual: VisualPageHint | None
    anchor_hit: StopAnchorHit | None
    retained_image: bool
    duration_ms: int

    @property
    def anchor_page_kind(self) -> str:
        return self.anchor_hit.anchor.page_kind if self.anchor_hit is not None else ""


class TaskScreenObserver:
    """One-capture observation service for confirmed pages.

    The optional OCR working image is overwritten/deleted unless the caller
    explicitly requests a retained diagnostic screenshot.
    """

    def __init__(
        self,
        backend,
        screenshots_dir: str | Path,
        *,
        ocr_engine=None,
        template_matcher: UiTemplateMatcher | None = None,
        viewport_guard: ViewportGuard | None = None,
        aspect_ratio_tolerance: float = 0.05,
        layout_key: str = "",
        layout_key_provider=None,
        control=None,
        event_log=None,
        working_image_name: str = ".task-observe-working.png",
        loading_timeout_seconds: float = 60.0,
        loading_poll_interval_seconds: float = 0.5,
        sleep=time.sleep,
        clock=time.monotonic,
    ) -> None:
        self.backend = backend
        self.screenshots_dir = Path(screenshots_dir)
        self.ocr_engine = ocr_engine
        self.template_matcher = template_matcher
        self.control = control
        self.event_log = event_log
        self.viewport_guard = viewport_guard or ViewportGuard(
            backend,
            aspect_ratio_tolerance=aspect_ratio_tolerance,
            layout_key=layout_key,
            layout_key_provider=layout_key_provider,
            screenshots_dir=self.screenshots_dir,
            control=control,
            event_log=event_log,
        )
        self.working_image_name = working_image_name or ".task-observe-working.png"
        self.loading_timeout_seconds = max(0.0, float(loading_timeout_seconds))
        self.loading_poll_interval_seconds = max(0.0, float(loading_poll_interval_seconds))
        self.sleep = sleep
        self.clock = clock
        self._capture_index = 0

    def _checkpoint(self, name: str) -> None:
        if self.control is not None:
            self.control.checkpoint(name)

    def _active_clock(self) -> float:
        now = float(self.clock())
        if self.control is None:
            return now
        snapshot = getattr(self.control, "snapshot", None)
        if not callable(snapshot):
            return now
        try:
            paused_seconds = max(0.0, float(getattr(snapshot(), "paused_seconds", 0.0)))
        except Exception:
            return now
        return now - paused_seconds

    def _event(self, kind: str, message: str, **details: Any) -> None:
        if self.event_log is not None:
            self.event_log.write(kind, message, **details)

    def before_action(
        self,
        *,
        observed_layout_key: str | None = None,
    ) -> ViewportCheck:
        """Validate geometry before a page adapter performs any click or drag."""

        return self.viewport_guard.ensure(observed_layout_key=observed_layout_key)

    def observe(
        self,
        captured: CapturedViewport | None = None,
        *,
        bgr=None,
        anchor_hit: StopAnchorHit | None = None,
        retain_image: bool = False,
        run_ocr: bool = True,
    ) -> TaskScreenObservation:
        self.viewport_guard.ensure()
        self._checkpoint("task_observer:observe")
        started = time.perf_counter()
        reused_capture = captured is not None
        if captured is None:
            captured = self.backend.capture_game_viewport()
        if bgr is None:
            bgr = as_bgr(captured)

        image_path = ""
        ocr: OcrResult | None = None
        ocr_text = ""
        ocr_page_hint = ""
        ocr_error = ""
        image_bytes = 0
        work_path: Path | None = None
        try:
            if retain_image or (run_ocr and self.ocr_engine is not None):
                self._capture_index += 1
                if retain_image:
                    filename = (
                        f"task-observe-{self._capture_index:04d}-{uuid.uuid4().hex[:8]}.png"
                    )
                else:
                    filename = self.working_image_name
                work_path = self.screenshots_dir / filename
                save_bgra_png(
                    work_path,
                    captured,
                    compress_level=6 if retain_image else 1,
                )
                image_bytes = work_path.stat().st_size
                if retain_image:
                    image_path = str(work_path)
            if run_ocr and self.ocr_engine is not None and work_path is not None:
                try:
                    ocr = self.ocr_engine.recognize(work_path, language="ja")
                    lines = [line.text for line in ocr.lines]
                    ocr_text = compact_ocr_text(lines)
                    ocr_page_hint = classify_ocr_lines(lines)
                except Exception as exc:
                    ocr_error = str(exc) or "页面 OCR 失败"
        finally:
            if work_path is not None and not retain_image:
                work_path.unlink(missing_ok=True)

        visual: VisualPageHint | None = None
        if self.template_matcher is not None:
            try:
                visual = self.template_matcher.best_page(bgr)
            except Exception as exc:
                self._event(
                    "task.observer.visual_failed",
                    "页面模板匹配失败",
                    error=str(exc),
                )

        duration_ms = round((time.perf_counter() - started) * 1000)
        observation = TaskScreenObservation(
            captured=captured,
            bgr=bgr,
            image_path=image_path,
            ocr=ocr,
            ocr_text=ocr_text,
            ocr_page_hint=ocr_page_hint,
            ocr_error=ocr_error,
            visual=visual,
            anchor_hit=anchor_hit,
            retained_image=retain_image,
            duration_ms=duration_ms,
        )
        self._event(
            "task.observer.observation",
            "多轮页面观察完成",
            capture_reused=reused_capture,
            run_ocr=run_ocr,
            ocr_called=ocr is not None,
            ocr_error=ocr_error,
            ocr_page_hint=ocr_page_hint,
            visual_page=visual.page if visual is not None else "",
            visual_score=round(visual.score, 4) if visual is not None else 0.0,
            anchor_key=anchor_hit.anchor.key if anchor_hit is not None else "",
            anchor_page_kind=observation.anchor_page_kind,
            retained_image=retain_image,
            image_path=image_path,
            working_image_bytes=image_bytes,
            duration_ms=duration_ms,
        )
        return observation

    def observe_stable(
        self,
        captured: CapturedViewport | None = None,
        *,
        bgr=None,
        anchor_hit: StopAnchorHit | None = None,
        retain_image: bool = False,
        run_ocr: bool = True,
        max_wait_seconds: float | None = None,
    ) -> TaskScreenObservation:
        """Observe once a transient loading screen has cleared.

        Explicit ``NOWLoading``/``読み込み中`` screens are detected from OCR and
        recaptured with the same timeout policy. Pages without loading text are
        returned unchanged; :class:`ObservedTaskPageSource` additionally retries
        temporarily unknown blank/black screens.
        """

        timeout = (
            self.loading_timeout_seconds
            if max_wait_seconds is None
            else max(0.0, float(max_wait_seconds))
        )
        started = self._active_clock()
        deadline = started + timeout
        waits = 0
        current_capture = captured
        current_bgr = bgr
        current_anchor = anchor_hit
        while True:
            observation = self.observe(
                current_capture,
                bgr=current_bgr,
                anchor_hit=current_anchor,
                retain_image=retain_image,
                run_ocr=run_ocr,
            )
            loading_source = observation.ocr_text or "".join(
                line.text for line in (observation.ocr.lines if observation.ocr is not None else [])
            )
            if not is_loading_text(loading_source):
                if waits:
                    self._event(
                        "task.observer.loading_cleared",
                        "游戏 loading 页面已结束，继续页面识别",
                        attempts=waits + 1,
                        wait_count=waits,
                        duration_ms=round((self._active_clock() - started) * 1000),
                    )
                return observation

            waits += 1
            if self._active_clock() >= deadline:
                self._event(
                    "task.observer.loading_timeout",
                    "游戏页面持续 loading，已安全暂停等待",
                    attempts=waits,
                    timeout_seconds=timeout,
                    duration_ms=round((self._active_clock() - started) * 1000),
                )
                raise TaskScreenObserverError(
                    f"游戏页面持续 loading 超过 {timeout:g} 秒，无法取得稳定页面"
                )
            self._checkpoint("task_observer:loading_wait")
            self._event(
                "task.observer.loading_wait",
                "检测到游戏 loading，等待页面稳定后重新观察",
                attempt=waits,
                timeout_seconds=timeout,
                poll_interval_seconds=self.loading_poll_interval_seconds,
            )
            self.sleep(self.loading_poll_interval_seconds)
            current_capture = None
            current_bgr = None
            current_anchor = None
