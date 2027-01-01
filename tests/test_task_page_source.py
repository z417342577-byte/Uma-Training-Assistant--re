from __future__ import annotations

import shutil
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

from uma_assistant.assets.ui_pack import UiPack
from uma_assistant.devices.base import CapturedViewport, ViewportGeometry
from uma_assistant.workflows.page_contracts import PageActionError, PageKind
from uma_assistant.workflows.task_page_classifier import PageClassification
from uma_assistant.workflows.task_page_source import ObservedTaskPageSource


class SimplePage:
    def __init__(self, page_kind: str) -> None:
        self.page_kind = page_kind


class FakeBackend:
    def get_viewport_geometry(self):
        return ViewportGeometry(1000, 562)


class FakeClickExecutor:
    def __init__(self) -> None:
        self.clicks: list[tuple[object, str, str]] = []

    def click(self, point, *, action_id, label, expected_page):
        self.clicks.append((point, action_id, label))


class FakeObserver:
    def __init__(self, observations) -> None:
        self.observations = list(observations)
        self.calls: list[dict] = []

    def observe(self, captured=None, **kwargs):
        self.calls.append({"captured": captured, **kwargs})
        if not self.observations:
            raise AssertionError("missing observation")
        return self.observations.pop(0)


class FakeWatcher:
    def __init__(self, probes) -> None:
        self.probes = list(probes)
        self.calls = 0

    def wait_for_intervention(self):
        self.calls += 1
        if not self.probes:
            raise AssertionError("missing probe")
        return self.probes.pop(0)


class FakeClassifier:
    def __init__(self, classifications) -> None:
        self.classifications = list(classifications)

    def classify(self, _observation):
        if not self.classifications:
            raise AssertionError("missing classification")
        return self.classifications.pop(0)


class FakeFactory:
    def __init__(self) -> None:
        self.calls: list[tuple[object, object]] = []

    def create(self, observation, classification, source):
        self.calls.append((observation, classification))
        return SimplePage(classification.page_kind)


class ObservedTaskPageSourceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        self.root.mkdir(parents=True)
        self.ui_pack = UiPack(root=self.root, manifest={"display_mode": "landscape"})

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _source(
        self,
        *,
        observations,
        probes=None,
        classifications,
        factory=None,
        click_executor=None,
        unknown_page_timeout_seconds=0.0,
        unknown_page_poll_interval_seconds=0.0,
        sleep=None,
        clock=None,
        control=None,
    ):
        backend = FakeBackend()
        observer = FakeObserver(observations)
        watcher = FakeWatcher(probes or [])
        classifier = FakeClassifier(classifications)
        factory = factory or FakeFactory()
        source = ObservedTaskPageSource(
            backend,
            self.ui_pack,
            click_executor or SimpleNamespace(),
            screenshots_dir=self.root,
            viewport_guard=SimpleNamespace(),
            observer=observer,
            watcher=watcher,
            classifier=classifier,
            page_factory=factory,
            max_anchor_conflicts=2,
            unknown_page_timeout_seconds=unknown_page_timeout_seconds,
            unknown_page_poll_interval_seconds=unknown_page_poll_interval_seconds,
            sleep=sleep or (lambda _seconds: None),
            clock=clock or time.monotonic,
            control=control,
        )
        return source, observer, watcher, factory

    def test_constructor_wires_loading_policy_into_observer(self) -> None:
        source = ObservedTaskPageSource(
            FakeBackend(),
            self.ui_pack,
            SimpleNamespace(),
            screenshots_dir=self.root,
            loading_timeout_seconds=7.5,
            loading_poll_interval_seconds=0.25,
            unknown_page_timeout_seconds=8.5,
        )

        self.assertEqual(source.observer.loading_timeout_seconds, 7.5)
        self.assertEqual(source.observer.loading_poll_interval_seconds, 0.25)
        self.assertEqual(source.unknown_page_timeout_seconds, 8.5)

    def test_wait_for_actionable_page_retries_after_anchor_conflict(self) -> None:
        captured = CapturedViewport(16, 9, 64, "BGRA", bytes(16 * 9 * 4))
        probe1 = SimpleNamespace(captured=captured, bgr=None, hit=SimpleNamespace())
        probe2 = SimpleNamespace(captured=captured, bgr=None, hit=SimpleNamespace())
        observation = SimpleNamespace(ocr_text="")
        factory = FakeFactory()
        source, observer, watcher, factory = self._source(
            observations=[observation, observation],
            probes=[probe1, probe2],
            classifications=[
                PageClassification(PageKind.TRAINING_ACTIVE, 0.9, "anchor"),
                PageClassification(PageKind.ALARM_DIALOG, 0.9, "anchor"),
            ],
            factory=factory,
        )

        page = source.wait_for_actionable_page({PageKind.TRAINING_ACTIVE})

        self.assertEqual(page.page_kind, PageKind.ALARM_DIALOG)
        self.assertEqual(watcher.calls, 2)
        self.assertEqual(len(observer.calls), 2)
        self.assertIs(observer.calls[0]["captured"], captured)
        self.assertEqual(len(factory.calls), 1)

    def test_post_evolution_progress_clicks_visible_next_button(self) -> None:
        next_ocr = SimpleNamespace(
            image_width=1000,
            image_height=562,
            lines=[
                SimpleNamespace(
                    text="次へ",
                    words=[SimpleNamespace(x=420, y=500, width=80, height=20)],
                )
            ],
        )
        observation = SimpleNamespace(ocr_text="次へ", ocr=next_ocr)
        clicker = FakeClickExecutor()
        source, observer, _watcher, factory = self._source(
            observations=[observation, SimpleNamespace(ocr_text="評価点 RANK", ocr=None)],
            classifications=[
                PageClassification("", 0.0, "unknown"),
                PageClassification(PageKind.RESULT_REWARD, 0.95, "ocr"),
            ],
            click_executor=clicker,
            unknown_page_timeout_seconds=5.0,
            unknown_page_poll_interval_seconds=0.0,
        )

        page = source.wait_for_post_evolution_progress(
            previous_page_kind=PageKind.EVOLUTION_RESULT_ANIMATION,
            progress_point=(0.288, 0.912),
        )

        self.assertEqual(page.page_kind, PageKind.RESULT_REWARD)
        self.assertEqual(len(observer.calls), 2)
        self.assertEqual(len(factory.calls), 1)
        self.assertEqual(len(clicker.clicks), 1)
        point, action_id, _label = clicker.clicks[0]
        self.assertEqual(action_id, "task.evolution.post_result_next")
        self.assertAlmostEqual(point.x, 0.46)
        self.assertAlmostEqual(point.y, 510 / 562)

    def test_false_hot_spring_anchor_without_ocr_evidence_is_ignored(self) -> None:
        captured = CapturedViewport(16, 9, 64, "BGRA", bytes(16 * 9 * 4))
        hot_hit = SimpleNamespace(
            anchor=SimpleNamespace(key="hot_spring_event", page_kind="hot_spring_event"),
            match=SimpleNamespace(score=0.8465),
        )
        next_hit = SimpleNamespace(
            anchor=SimpleNamespace(key="alarm_failure", page_kind="alarm_failure"),
            match=SimpleNamespace(score=0.9),
        )
        normal_event = SimpleNamespace(
            ocr_text="育成ウマ娘イベント武者震いおまかせ中呼び止める",
            ocr=None,
            visual=SimpleNamespace(page=PageKind.TRAINING_MAIN, score=0.9967),
        )
        next_observation = SimpleNamespace(ocr_text="コンティニュー", ocr=None, visual=None)
        source, _observer, watcher, factory = self._source(
            observations=[normal_event, next_observation],
            probes=[
                SimpleNamespace(captured=captured, bgr=None, hit=hot_hit),
                SimpleNamespace(captured=captured, bgr=None, hit=next_hit),
            ],
            classifications=[
                PageClassification(PageKind.TRAINING_MAIN, 0.9967, "visual"),
                PageClassification(PageKind.ALARM_DIALOG, 0.9, "ocr"),
            ],
        )

        page = source.wait_for_actionable_page(
            {PageKind.TRAINING_ACTIVE, PageKind.TRAINING_MAIN}
        )

        self.assertEqual(page.page_kind, PageKind.ALARM_DIALOG)
        self.assertEqual(watcher.calls, 2)
        self.assertEqual(len(factory.calls), 1)

    def test_hot_spring_anchor_with_ocr_evidence_is_returned(self) -> None:
        captured = CapturedViewport(16, 9, 64, "BGRA", bytes(16 * 9 * 4))
        hot_hit = SimpleNamespace(
            anchor=SimpleNamespace(key="hot_spring_event", page_kind="hot_spring_event"),
            match=SimpleNamespace(score=0.98),
        )
        observation = SimpleNamespace(
            ocr_text="挑戦終了温泉旅行SKIPOFF温泉旅行",
            ocr=None,
            visual=None,
        )
        source, _observer, watcher, _factory = self._source(
            observations=[observation],
            probes=[SimpleNamespace(captured=captured, bgr=None, hit=hot_hit)],
            classifications=[
                PageClassification(PageKind.HOT_SPRING_EVENT, 0.98, "anchor")
            ],
        )

        page = source.wait_for_actionable_page(
            {PageKind.TRAINING_ACTIVE, PageKind.TRAINING_MAIN}
        )

        self.assertEqual(page.page_kind, PageKind.HOT_SPRING_EVENT)
        self.assertEqual(watcher.calls, 1)

    def test_wait_stops_after_repeated_anchor_conflicts(self) -> None:
        captured = CapturedViewport(16, 9, 64, "BGRA", bytes(16 * 9 * 4))
        probes = [
            SimpleNamespace(captured=captured, bgr=None, hit=SimpleNamespace())
            for _ in range(2)
        ]
        source, _observer, _watcher, _factory = self._source(
            observations=[SimpleNamespace(ocr_text=""), SimpleNamespace(ocr_text="")],
            probes=probes,
            classifications=[
                PageClassification("", 0.0, "unknown"),
                PageClassification("", 0.0, "unknown"),
            ],
        )

        with self.assertRaises(PageActionError):
            source.wait_for_actionable_page({PageKind.TRAINING_ACTIVE})

    def test_current_page_rejects_unknown_page(self) -> None:
        source, _observer, _watcher, _factory = self._source(
            observations=[SimpleNamespace(ocr_text="unknown text")],
            classifications=[PageClassification("", 0.0, "unknown")],
        )

        with self.assertRaises(PageActionError):
            source.current_page()

    def test_current_page_waits_through_blank_transition_before_classifying(self) -> None:
        sleeps: list[float] = []
        source, observer, _watcher, factory = self._source(
            observations=[
                SimpleNamespace(ocr_text=""),
                SimpleNamespace(ocr_text="ホーム"),
            ],
            classifications=[
                PageClassification("", 0.0, "unknown"),
                PageClassification(PageKind.HOME, 0.9, "ocr"),
            ],
            unknown_page_timeout_seconds=1.0,
            unknown_page_poll_interval_seconds=0.0,
            sleep=sleeps.append,
        )

        page = source.current_page()

        self.assertEqual(page.page_kind, PageKind.HOME)
        self.assertEqual(len(observer.calls), 2)
        self.assertEqual(sleeps, [0.0])
        self.assertEqual(factory.calls[0][1].page_kind, PageKind.HOME)

    def test_page_change_wait_skips_old_page_and_unrecognized_animation(self) -> None:
        sleeps: list[float] = []
        source, observer, _watcher, factory = self._source(
            observations=[
                SimpleNamespace(ocr_text="最終確認"),
                SimpleNamespace(ocr_text=""),
                SimpleNamespace(ocr_text=""),
            ],
            classifications=[
                PageClassification(PageKind.FINAL_CONFIRM, 0.9, "ocr"),
                PageClassification("", 0.0, "unknown"),
                PageClassification(PageKind.TRAINING_OPENING_SKIP, 0.96, "visual", substate="story"),
            ],
            unknown_page_timeout_seconds=1.0,
            unknown_page_poll_interval_seconds=0.0,
            sleep=sleeps.append,
        )

        page = source.wait_for_page_change(PageKind.FINAL_CONFIRM, "")

        self.assertEqual(page.page_kind, PageKind.TRAINING_OPENING_SKIP)
        self.assertEqual(len(observer.calls), 3)
        self.assertEqual(sleeps, [0.0, 0.0])
        self.assertEqual(len(factory.calls), 1)

    def test_page_change_wait_ignores_wrong_transition_page_until_accepted_page(self) -> None:
        sleeps: list[float] = []
        source, observer, _watcher, factory = self._source(
            observations=[
                SimpleNamespace(ocr_text="サポート編成"),
                SimpleNamespace(ocr_text=""),
            ],
            classifications=[
                PageClassification(PageKind.SUPPORT_CONFIRMATION, 0.8, "ocr"),
                PageClassification(
                    PageKind.TRAINING_OPENING_SKIP,
                    0.95,
                    "visual",
                    substate="story",
                ),
            ],
            unknown_page_timeout_seconds=1.0,
            unknown_page_poll_interval_seconds=0.0,
            sleep=sleeps.append,
        )

        page = source.wait_for_page_change(
            PageKind.FINAL_CONFIRM,
            "",
            accepted_page_kinds={PageKind.TP_SHORTAGE_PROMPT, PageKind.TRAINING_OPENING_SKIP},
        )

        self.assertEqual(page.page_kind, PageKind.TRAINING_OPENING_SKIP)
        self.assertEqual(len(observer.calls), 2)
        self.assertEqual(sleeps, [0.0])
        self.assertEqual(factory.calls[0][1].substate, "story")

    def test_page_change_timeout_excludes_time_spent_paused(self) -> None:
        paused = [0.0]

        class PausingControl:
            def __init__(self) -> None:
                self.paused_once = False

            def checkpoint(self, _name: str = "") -> None:
                if self.paused_once:
                    return
                self.paused_once = True
                started = time.monotonic()
                time.sleep(0.2)
                paused[0] += time.monotonic() - started

            def snapshot(self):
                return SimpleNamespace(paused_seconds=paused[0])

        source, observer, _watcher, _factory = self._source(
            observations=[
                SimpleNamespace(ocr_text="旧比赛结果"),
                SimpleNamespace(ocr_text="技能获得"),
            ],
            classifications=[
                PageClassification(PageKind.RESULT_REWARD, 0.95, "ocr"),
                PageClassification(PageKind.SKILL_SELECTION, 0.98, "ocr"),
            ],
            unknown_page_timeout_seconds=0.05,
            unknown_page_poll_interval_seconds=0.0,
            control=PausingControl(),
        )

        page = source.wait_for_page_change(
            PageKind.ALARM_DIALOG,
            "",
            accepted_page_kinds={PageKind.SKILL_SELECTION},
        )

        self.assertEqual(page.page_kind, PageKind.SKILL_SELECTION)
        self.assertEqual(len(observer.calls), 2)
        self.assertGreaterEqual(paused[0], 0.15)

    def test_rematch_outcome_ignores_fading_old_failure_and_accepts_auto_page(self) -> None:
        now = [0.0]
        sleeps: list[float] = []

        def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            now[0] += seconds

        observation = SimpleNamespace(ocr_text="")
        source, observer, _watcher, factory = self._source(
            observations=[observation] * 6,
            classifications=[
                PageClassification(PageKind.ALARM_FAILURE, 0.96, "visual"),
                PageClassification(PageKind.ALARM_FAILURE, 0.94, "visual"),
                PageClassification("", 0.0, "unknown"),
                PageClassification("", 0.0, "unknown"),
                PageClassification(PageKind.TRAINING_MAIN, 0.99, "visual"),
                PageClassification(PageKind.TRAINING_MAIN, 0.99, "visual"),
            ],
            unknown_page_timeout_seconds=1.0,
            unknown_page_poll_interval_seconds=1.0,
            sleep=sleep,
            clock=lambda: now[0],
        )

        page = source.wait_for_alarm_rematch_outcome(guard_seconds=4.0, stable_seconds=1.0)

        self.assertEqual(page.page_kind, PageKind.TRAINING_MAIN)
        self.assertEqual(len(observer.calls), 6)
        self.assertEqual(sleeps, [1.0] * 5)
        self.assertEqual(len(factory.calls), 1)

    def test_rematch_outcome_only_accepts_new_failure_after_guard_and_stability(self) -> None:
        now = [0.0]
        sleeps: list[float] = []

        def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            now[0] += seconds

        observation = SimpleNamespace(ocr_text="")
        source, observer, _watcher, factory = self._source(
            observations=[observation] * 6,
            classifications=[
                PageClassification(PageKind.ALARM_FAILURE, 0.97, "visual"),
                PageClassification(PageKind.ALARM_FAILURE, 0.93, "visual"),
                PageClassification("", 0.0, "unknown"),
                PageClassification("", 0.0, "unknown"),
                PageClassification(PageKind.ALARM_FAILURE, 0.96, "visual"),
                PageClassification(PageKind.ALARM_FAILURE, 0.96, "visual"),
            ],
            unknown_page_timeout_seconds=1.0,
            unknown_page_poll_interval_seconds=1.0,
            sleep=sleep,
            clock=lambda: now[0],
        )

        page = source.wait_for_alarm_rematch_outcome(guard_seconds=4.0, stable_seconds=1.0)

        self.assertEqual(page.page_kind, PageKind.ALARM_FAILURE)
        self.assertEqual(len(observer.calls), 6)
        self.assertEqual(sleeps, [1.0] * 5)
        self.assertEqual(len(factory.calls), 1)

    def test_rematch_outcome_times_out_while_old_failure_stays_inside_guard(self) -> None:
        now = [0.0]

        def sleep(seconds: float) -> None:
            now[0] += seconds

        observation = SimpleNamespace(ocr_text="")
        source, _observer, _watcher, _factory = self._source(
            observations=[observation] * 4,
            classifications=[
                PageClassification(PageKind.ALARM_FAILURE, 0.96, "visual")
                for _ in range(4)
            ],
            unknown_page_timeout_seconds=1.0,
            unknown_page_poll_interval_seconds=1.0,
            sleep=sleep,
            clock=lambda: now[0],
        )

        with self.assertRaisesRegex(PageActionError, "仍未出现稳定的新页面"):
            source.wait_for_alarm_rematch_outcome(
                guard_seconds=4.0,
                stable_seconds=1.0,
                timeout_seconds=3.0,
            )

    def test_settlement_wait_accepts_consecutive_same_kind_pages(self) -> None:
        observation = SimpleNamespace(ocr_text="")
        source, observer, _watcher, factory = self._source(
            observations=[observation, observation],
            classifications=[
                PageClassification(PageKind.RESULT_REWARD, 0.95, "ocr", substate="fans"),
                PageClassification(PageKind.RESULT_REWARD, 0.95, "ocr", substate="fans"),
            ],
            unknown_page_timeout_seconds=5.0,
            unknown_page_poll_interval_seconds=0.0,
        )

        page = source.wait_for_page_change(
            PageKind.RESULT_REWARD,
            "fans",
            allow_same_page_kind=True,
        )

        self.assertEqual(page.page_kind, PageKind.RESULT_REWARD)
        self.assertEqual(len(observer.calls), 2)
        self.assertEqual(len(factory.calls), 1)


if __name__ == "__main__":
    unittest.main()
