from __future__ import annotations

import time
from collections.abc import Collection, Mapping
from pathlib import Path

from uma_assistant.assets.ui_pack import UiPack
from uma_assistant.devices.base import NormalizedPoint
from uma_assistant.recognition.image_analysis import UiTemplateMatcher
from uma_assistant.workflows.page_contracts import (
    PageActionError,
    PageKind,
    TaskPage,
)
from uma_assistant.workflows.task_page_adapters import TaskPageFactory
from uma_assistant.workflows.task_page_classifier import (
    PageClassification,
    TaskPageClassifier,
    hot_spring_ocr_confirmed,
    match_key,
)
from uma_assistant.workflows.task_screen_observer import (
    AutoInterventionWatcher,
    StopPointRegistry,
    TaskScreenObserver,
    TaskScreenObserverError,
)
from uma_assistant.workflows.task_viewport import ViewportGuard


class ObservedTaskPageSource:
    """Production multi-round page source joining anchor polling to typed pages."""

    def __init__(
        self,
        backend,
        ui_pack: UiPack,
        click_executor,
        *,
        screenshots_dir: str | Path,
        ocr_engine=None,
        template_matcher: UiTemplateMatcher | None = None,
        viewport_guard: ViewportGuard | None = None,
        stop_registry: StopPointRegistry | None = None,
        observer: TaskScreenObserver | None = None,
        watcher: AutoInterventionWatcher | None = None,
        classifier: TaskPageClassifier | None = None,
        page_factory: TaskPageFactory | None = None,
        probe_interval_seconds: float = 3.0,
        max_anchor_conflicts: int = 3,
        loading_timeout_seconds: float = 60.0,
        loading_poll_interval_seconds: float = 0.5,
        unknown_page_timeout_seconds: float = 30.0,
        unknown_page_poll_interval_seconds: float = 1.0,
        skill_ids_by_name: Mapping[str, str] | None = None,
        factor_ids_by_name: Mapping[str, str] | None = None,
        name_refiner=None,
        name_refiner_shadow: bool = False,
        learning_collector=None,
        control=None,
        event_log=None,
        sleep=time.sleep,
        clock=time.monotonic,
    ) -> None:
        self.backend = backend
        self.ui_pack = ui_pack
        self.click_executor = click_executor
        self.control = control
        self.event_log = event_log
        self.sleep = sleep
        self.clock = clock
        self.max_anchor_conflicts = max(1, int(max_anchor_conflicts))
        self.unknown_page_timeout_seconds = max(0.0, float(unknown_page_timeout_seconds))
        self.unknown_page_poll_interval_seconds = max(
            0.0,
            float(unknown_page_poll_interval_seconds),
        )
        self.viewport_guard = viewport_guard or ViewportGuard(
            backend,
            screenshots_dir=screenshots_dir,
            control=control,
            event_log=event_log,
        )
        self.template_matcher = template_matcher or UiTemplateMatcher(ui_pack)
        self.observer = observer or TaskScreenObserver(
            backend,
            screenshots_dir,
            ocr_engine=ocr_engine,
            template_matcher=self.template_matcher,
            viewport_guard=self.viewport_guard,
            control=control,
            event_log=event_log,
            loading_timeout_seconds=loading_timeout_seconds,
            loading_poll_interval_seconds=loading_poll_interval_seconds,
            sleep=sleep,
            clock=clock,
        )
        self.watcher = watcher or AutoInterventionWatcher(
            backend,
            self.template_matcher,
            registry=stop_registry,
            probe_interval_seconds=probe_interval_seconds,
            viewport_guard=self.viewport_guard,
            screenshots_dir=screenshots_dir,
            control=control,
            event_log=event_log,
            sleep=sleep,
        )
        self.classifier = classifier or TaskPageClassifier()
        self.factory = page_factory or TaskPageFactory(
            self.observer,
            click_executor,
            ui_pack,
            skill_ids_by_name=skill_ids_by_name,
            factor_ids_by_name=factor_ids_by_name,
            name_refiner=name_refiner,
            name_refiner_shadow=name_refiner_shadow,
            learning_collector=learning_collector,
        )

    def _event(self, kind: str, message: str, **details) -> None:
        if self.event_log is not None:
            self.event_log.write(kind, message, **details)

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

    def _page_from_observation(self, observation, classification=None) -> TaskPage:
        if classification is None:
            classification = self.classifier.classify(observation)
        if not classification.known:
            raise PageActionError(
                f"无法识别当前游戏页面；OCR 摘要：{observation.ocr_text[:120]}"
            )
        return self.factory.create(observation, classification, self)

    def _observe_stable(
        self,
        captured=None,
        *,
        bgr=None,
        anchor_hit=None,
    ):
        stable = getattr(self.observer, "observe_stable", None)
        if callable(stable):
            return stable(
                captured,
                bgr=bgr,
                anchor_hit=anchor_hit,
                run_ocr=True,
            )
        return self.observer.observe(
            captured,
            bgr=bgr,
            anchor_hit=anchor_hit,
            run_ocr=True,
        )

    def _observe_classified(self, captured=None, *, bgr=None, anchor_hit=None):
        """Wait through blank/black transitions that have no loading text yet."""

        deadline = self._active_clock() + self.unknown_page_timeout_seconds
        current_capture = captured
        current_bgr = bgr
        current_anchor = anchor_hit
        waits = 0
        while True:
            observation = self._observe_stable(
                current_capture,
                bgr=current_bgr,
                anchor_hit=current_anchor,
            )
            classification = self.classifier.classify(observation)
            if classification.known:
                if waits:
                    self._event(
                        "task.page_source.transition_resolved",
                        "页面过渡已结束并识别到稳定页面",
                        attempts=waits + 1,
                        page_kind=classification.page_kind,
                    )
                return observation, classification
            if self._active_clock() >= deadline:
                return observation, classification
            waits += 1
            self._checkpoint("task_page_source:transition_wait")
            self._event(
                "task.page_source.transition_wait",
                "页面尚未产生可识别内容，按加载过渡继续等待",
                attempt=waits,
                timeout_seconds=self.unknown_page_timeout_seconds,
                poll_interval_seconds=self.unknown_page_poll_interval_seconds,
            )
            self.sleep(self.unknown_page_poll_interval_seconds)
            current_capture = None
            current_bgr = None
            current_anchor = None

    def current_page(self) -> TaskPage:
        observation, classification = self._observe_classified()
        return self._page_from_observation(observation, classification)

    def wait_for_page_change(
        self,
        previous_page_kind: str,
        previous_substate: str = "",
        *,
        accepted_page_kinds: Collection[str] | None = None,
        allow_same_page_kind: bool = False,
    ) -> TaskPage:
        """Wait after an action until a different stable page is observed.

        This covers outgoing-page fade frames, Connecting overlays, opening
        animations, and other temporary visuals that are not themselves task
        pages. A same-kind substate transition is also accepted.
        """

        previous_signature = (
            str(previous_page_kind or ""),
            str(previous_substate or ""),
        )
        accepted = {str(item) for item in (accepted_page_kinds or ()) if str(item or "")}
        deadline = self._active_clock() + self.unknown_page_timeout_seconds
        waits = 0
        while True:
            observation = self._observe_stable()
            classification = self.classifier.classify(observation)
            signature = (
                str(classification.page_kind or ""),
                str(classification.substate or ""),
            )
            same_kind_transition = bool(
                allow_same_page_kind
                and classification.known
                and classification.page_kind == previous_page_kind
                and waits >= 1
            )
            if (
                classification.known
                and (signature != previous_signature or same_kind_transition)
                and (not accepted or classification.page_kind in accepted)
            ):
                self._event(
                    "task.page_source.page_change_resolved",
                    "动作后的过渡画面已结束并识别到新页面",
                    attempts=waits + 1,
                    previous_page_kind=previous_page_kind,
                    page_kind=classification.page_kind,
                    substate=classification.substate,
                    same_page_kind_transition=same_kind_transition,
                )
                return self.factory.create(observation, classification, self)
            if self._active_clock() >= deadline:
                reason = (
                    f"页面动作后超时，仍停留在 {classification.page_kind or '未知过渡画面'}"
                    if classification.known
                    else "页面动作后持续显示无法识别的动画或过渡画面"
                )
                self._event(
                    "task.page_source.page_change_timeout",
                    reason,
                    previous_page_kind=previous_page_kind,
                    previous_substate=previous_substate,
                    page_kind=classification.page_kind,
                    substate=classification.substate,
                    timeout_seconds=self.unknown_page_timeout_seconds,
                )
                raise PageActionError(reason)
            waits += 1
            self._checkpoint("task_page_source:page_change_wait")
            self._event(
                "task.page_source.page_change_wait",
                "等待页面动作后的新页面或动画结束",
                attempt=waits,
                previous_page_kind=previous_page_kind,
                previous_substate=previous_substate,
                page_kind=classification.page_kind,
                timeout_seconds=self.unknown_page_timeout_seconds,
                poll_interval_seconds=self.unknown_page_poll_interval_seconds,
            )
            self.sleep(self.unknown_page_poll_interval_seconds)

    @staticmethod
    def _progress_target_from_ocr(
        observation,
        labels: Collection[str],
    ) -> tuple[float, float] | None:
        ocr = getattr(observation, "ocr", None)
        lines = getattr(ocr, "lines", ()) if ocr is not None else ()
        if not lines:
            return None
        captured = getattr(observation, "captured", None)
        width = float(
            getattr(ocr, "image_width", 0)
            or getattr(captured, "width", 0)
            or 0
        )
        height = float(
            getattr(ocr, "image_height", 0)
            or getattr(captured, "height", 0)
            or 0
        )
        if width <= 0 or height <= 0:
            return None
        wanted = {match_key(label) for label in labels if match_key(label)}
        for line in lines:
            key = match_key(getattr(line, "text", ""))
            if not key or not any(label in key for label in wanted):
                continue
            words = getattr(line, "words", ()) or ()
            if not words:
                continue
            left = min(float(getattr(word, "x", 0.0)) for word in words)
            top = min(float(getattr(word, "y", 0.0)) for word in words)
            right = max(
                float(getattr(word, "x", 0.0)) + float(getattr(word, "width", 0.0))
                for word in words
            )
            bottom = max(
                float(getattr(word, "y", 0.0)) + float(getattr(word, "height", 0.0))
                for word in words
            )
            x = min(0.98, max(0.02, (left + right) / 2 / width))
            y = min(0.98, max(0.02, (top + bottom) / 2 / height))
            if x <= 0.50:
                return x, y
        return None

    @staticmethod
    def _unsafe_progress_ocr(observation) -> bool:
        key = match_key(getattr(observation, "ocr_text", ""))
        return any(
            marker in key
            for marker in (
                "キャンセル",
                "戻る",
                "購入",
                "更新",
                "終了",
                "ホームへ",
            )
        )

    def wait_for_post_evolution_progress(
        self,
        *,
        previous_page_kind: str,
        progress_point: tuple[float, float],
        progress_labels: Collection[str] = ("次へ", "つぎへ", "TAP", "タップ"),
        max_progress_clicks: int = 8,
    ) -> TaskPage:
        """Advance informational pages between evolution result and the next known page.

        The game can require several TAP/次へ presses after the first evolution
        result animation. Only this narrow post-evolution transition is allowed
        to click unknown pages, and an explicit OCR progress control is preferred
        over the calibrated fallback point.
        """

        previous_signature = (str(previous_page_kind or ""), "")
        deadline = self._active_clock() + self.unknown_page_timeout_seconds
        click_limit = max(0, int(max_progress_clicks))
        waits = 0
        clicks = 0
        unknown_streak = 0
        while True:
            observation = self._observe_stable()
            classification = self.classifier.classify(observation)
            signature = (
                str(classification.page_kind or ""),
                str(classification.substate or ""),
            )
            if classification.known and signature != previous_signature:
                if waits:
                    self._event(
                        "task.page_source.page_change_resolved",
                        "动作后的过渡画面已结束并识别到新页面",
                        attempts=waits + 1,
                        previous_page_kind=previous_page_kind,
                        page_kind=classification.page_kind,
                        substate=classification.substate,
                    )
                return self.factory.create(observation, classification, self)
            if self._active_clock() >= deadline:
                reason = (
                    f"页面动作后超时，仍停留在 {classification.page_kind or '未知过渡画面'}"
                    if classification.known
                    else "页面动作后持续显示无法识别的动画或过渡画面"
                )
                self._event(
                    "task.page_source.page_change_timeout",
                    reason,
                    previous_page_kind=previous_page_kind,
                    previous_substate="",
                    page_kind=classification.page_kind,
                    substate=classification.substate,
                    timeout_seconds=self.unknown_page_timeout_seconds,
                    post_evolution_clicks=clicks,
                )
                raise PageActionError(reason)

            waits += 1
            unknown_streak += 1
            self._checkpoint("task_page_source:page_change_wait")
            self._event(
                "task.page_source.page_change_wait",
                "等待页面动作后的新页面或动画结束",
                attempt=waits,
                previous_page_kind=previous_page_kind,
                previous_substate="",
                page_kind=classification.page_kind,
                substate=classification.substate,
                timeout_seconds=self.unknown_page_timeout_seconds,
                poll_interval_seconds=self.unknown_page_poll_interval_seconds,
                post_evolution_clicks=clicks,
            )

            if clicks < click_limit:
                target = self._progress_target_from_ocr(observation, progress_labels)
                target_source = "ocr"
                if target is None:
                    repeated_previous = signature == previous_signature and unknown_streak >= 2
                    stable_unknown = not classification.known and unknown_streak >= 3
                    if (
                        (repeated_previous or stable_unknown)
                        and not self._unsafe_progress_ocr(observation)
                    ):
                        target = (float(progress_point[0]), float(progress_point[1]))
                        target_source = "calibrated"
                if target is not None:
                    before_action = getattr(self.observer, "before_action", None)
                    if callable(before_action):
                        before_action()
                    clicks += 1
                    self._checkpoint("task_page_source:post_evolution_advance")
                    self._event(
                        "task.page_source.post_evolution_advance",
                        "技能进化后仍有过渡页面，继续点击下一步",
                        click_count=clicks,
                        target_source=target_source,
                        point=[round(target[0], 6), round(target[1], 6)],
                        page_kind=classification.page_kind,
                        ocr_excerpt=str(getattr(observation, "ocr_text", "") or "")[:200],
                    )
                    self.click_executor.click(
                        NormalizedPoint(float(target[0]), float(target[1])),
                        action_id="task.evolution.post_result_next",
                        label="推进技能进化后的过渡页面",
                        expected_page=previous_page_kind,
                    )
                    unknown_streak = 0
            self.sleep(self.unknown_page_poll_interval_seconds)

    def wait_for_actionable_page(
        self,
        active_page_kinds: Collection[str],
    ) -> TaskPage:
        active = {str(item) for item in active_page_kinds}
        conflicts = 0
        while True:
            self._checkpoint("task_page_source:wait_actionable")
            try:
                probe = self.watcher.wait_for_intervention()
            except TaskScreenObserverError as exc:
                raise PageActionError(str(exc) or "停止点锚点素材不可用") from exc
            if probe is None:
                continue
            observation, classification = self._observe_classified(
                probe.captured,
                bgr=probe.bgr,
                anchor_hit=probe.hit,
            )
            anchor = getattr(probe.hit, "anchor", None)
            anchor_key = str(getattr(anchor, "key", "") or "")
            if anchor_key == "hot_spring_event" and not hot_spring_ocr_confirmed(
                observation
            ):
                match = getattr(probe.hit, "match", None)
                self._event(
                    "task.page_source.anchor_rejected",
                    "温泉事件锚点缺少 OCR 特征确认，忽略本次命中",
                    anchor_key=anchor_key,
                    template_score=round(
                        float(getattr(match, "score", 0.0) or 0.0),
                        4,
                    ),
                    page_kind=classification.page_kind,
                    source=classification.source,
                    visual_page=str(
                        getattr(getattr(observation, "visual", None), "page", "")
                        or ""
                    ),
                    ocr_excerpt=str(getattr(observation, "ocr_text", "") or "")[:200],
                )
                continue
            if classification.known and classification.page_kind not in active:
                return self.factory.create(observation, classification, self)

            conflicts += 1
            self._event(
                "task.page_source.anchor_conflict",
                "停止点锚点命中后未能确认为可介入页面",
                conflicts=conflicts,
                page_kind=classification.page_kind,
                source=classification.source,
                anchor_key=anchor_key,
            )
            if conflicts >= self.max_anchor_conflicts:
                raise PageActionError(
                    "连续停止点锚点冲突，无法确认当前介入页面"
                )

    def wait_for_alarm_rematch_outcome(
        self,
        *,
        guard_seconds: float = 4.0,
        stable_seconds: float = 1.5,
        timeout_seconds: float | None = None,
    ) -> TaskPage:
        """Wait for a new outcome after consuming an alarm clock.

        Closing the alarm dialog briefly exposes the old failure result again.
        That fade-out frame must not be mistaken for the result of the new race.
        Failure pages are therefore ignored during a transition guard and only
        accepted after the same page has remained stable for several samples.
        """

        guard = max(0.0, float(guard_seconds))
        stable = max(0.0, float(stable_seconds))
        timeout = (
            max(60.0, float(self.unknown_page_timeout_seconds), guard + stable + 30.0)
            if timeout_seconds is None
            else max(0.0, float(timeout_seconds))
        )
        started = self._active_clock()
        deadline = started + timeout
        active_outcomes = {
            PageKind.TRAINING_ACTIVE,
            PageKind.TRAINING_MAIN,
            PageKind.TRAINING_OBSERVING,
            PageKind.ALARM_REMATCH_FIRST,
        }
        candidate: TaskPage | None = None
        candidate_kind = ""
        candidate_since = 0.0
        waits = 0
        while True:
            observation = self._observe_stable()
            classification = self.classifier.classify(observation)
            now = self._active_clock()
            kind = classification.page_kind if classification.known else ""
            acceptable = kind in active_outcomes or (
                kind == PageKind.ALARM_FAILURE and now - started >= guard
            )
            if acceptable:
                if kind != candidate_kind:
                    candidate = self.factory.create(observation, classification, self)
                    candidate_kind = kind
                    candidate_since = now
                if now - candidate_since >= stable:
                    self._event(
                        "task.page_source.rematch_outcome_resolved",
                        "闹钟重赛后的新稳定页面已确认",
                        attempts=waits + 1,
                        page_kind=kind,
                        substate=classification.substate,
                        elapsed_seconds=round(now - started, 3),
                        guard_seconds=guard,
                        stable_seconds=stable,
                    )
                    assert candidate is not None
                    return candidate
            else:
                candidate = None
                candidate_kind = ""
                candidate_since = 0.0
            if now >= deadline:
                reason = (
                    f"闹钟重赛后超过 {timeout:g} 秒仍未出现稳定的新页面"
                    f"（最后识别：{kind or '未知过渡画面'}）"
                )
                self._event(
                    "task.page_source.rematch_outcome_timeout",
                    reason,
                    page_kind=kind,
                    substate=classification.substate,
                    elapsed_seconds=round(now - started, 3),
                    guard_seconds=guard,
                    stable_seconds=stable,
                    timeout_seconds=timeout,
                )
                raise PageActionError(reason)
            waits += 1
            self._checkpoint("task_page_source:rematch_outcome_wait")
            self._event(
                "task.page_source.rematch_outcome_wait",
                "等待闹钟重赛产生新的稳定结果",
                attempt=waits,
                page_kind=kind,
                substate=classification.substate,
                in_transition_guard=now - started < guard,
                candidate_page_kind=candidate_kind,
                elapsed_seconds=round(now - started, 3),
                guard_seconds=guard,
                stable_seconds=stable,
            )
            self.sleep(self.unknown_page_poll_interval_seconds)
