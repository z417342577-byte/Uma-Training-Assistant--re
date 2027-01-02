from __future__ import annotations

import unittest

from uma_assistant.domain.models import EndingSkillPreset, SkillPresetRule
from uma_assistant.engines.skills import SkillOffer
from uma_assistant.workflows.alarm_skill_reader import SkillAcquireReport
from uma_assistant.workflows.ending_skill import EndingSkillHandler
from uma_assistant.workflows.page_contracts import PageKind
from uma_assistant.workflows.skill_list_scan import SkillListCacheNavigationError, SkillListIntegrityError


class SimplePage:
    def __init__(self, page_kind: str) -> None:
        self.page_kind = page_kind


def _preset() -> EndingSkillPreset:
    return EndingSkillPreset(
        preset_id="ending",
        account_id="account",
        name="结局技能",
        enabled=True,
        rules=[
            SkillPresetRule("a", "A", priority=1, stage_level=1, kind="purchase"),
            SkillPresetRule("b", "B", priority=1, stage_level=1, kind="purchase"),
        ],
    )


class _Catalog:
    def __init__(self, offers) -> None:
        self.offers = tuple(offers)
        self.pages = (object(), object())


class _EventLog:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict]] = []

    def write(self, kind, message, **details) -> None:
        self.events.append((kind, message, details))


class EndingSkillWheelStrategyTests(unittest.TestCase):
    def _run(self, page, events=None):
        class Completion:
            page_kind = PageKind.COMPLETION_CONFIRM

            def open_ending_skills(self):
                return page

        return EndingSkillHandler(
            _preset(),
            event_log=events,
            legacy_learning_enabled=True,
        ).run(Completion())

    def test_wheel_path_skips_routine_reverse_rescan_and_refresh(self) -> None:
        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = 500

            def __init__(self) -> None:
                self._offers = [
                    SkillOffer("a", "A", 1, 80),
                    SkillOffer("b", "B", 1, 80),
                ]
                self.scan_calls = 0
                self.cached_calls = 0
                self.rescan_calls = 0
                self.refresh_calls = 0
                self.full_refresh_calls = 0

            @property
            def offers(self):
                return tuple(self._offers)

            def scan_skill_catalog_wheel(self):
                self.scan_calls += 1
                return _Catalog(self._offers)

            def acquire_with_report_cached(self, skill_ids, *, start_from_current=True):
                ids = tuple(skill_ids)
                self.cached_calls += 1
                selected = set(ids)
                self._offers = [
                    SkillOffer(
                        offer.skill_id,
                        offer.name,
                        offer.hint_level,
                        offer.price,
                        available=False,
                        owned=offer.owned or offer.skill_id in selected,
                        select_enabled=False,
                    )
                    for offer in self._offers
                ]
                self.skill_points -= sum(
                    offer.price for offer in self._offers if offer.skill_id in selected
                )
                return self, SkillAcquireReport(requested_ids=ids, selected_ids=ids)

            def rescan_offers(self):
                self.rescan_calls += 1
                return tuple(self._offers)

            def refresh_offers(self, previous_offers=()):
                self.refresh_calls += 1
                return tuple(self._offers)

            def refresh_all_offers(self):
                self.full_refresh_calls += 1
                return tuple(self._offers)

            def back_to_completion_confirm(self):
                return SimplePage(PageKind.COMPLETION_CONFIRM)

        page = SkillPage()

        result = self._run(page)

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.details["learned_skill_ids"], ["a", "b"])
        self.assertEqual(page.scan_calls, 1)
        self.assertEqual(page.cached_calls, 1)
        self.assertEqual(page.rescan_calls, 0)
        self.assertEqual(page.refresh_calls, 0)
        self.assertEqual(page.full_refresh_calls, 0)

    def test_scan_integrity_failure_pauses_without_legacy_rescan(self) -> None:
        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = 500

            def __init__(self) -> None:
                self._offers = [SkillOffer("a", "A", 1, 80)]
                self.scan_calls = 0
                self.old_acquire_calls = 0
                self.rescan_calls = 0
                self.disable_calls = 0

            @property
            def offers(self):
                return tuple(self._offers)

            def scan_skill_catalog_wheel(self):
                self.scan_calls += 1
                raise SkillListIntegrityError("anchor failed")

            def acquire_with_report_cached(self, skill_ids, *, start_from_current=True):
                raise AssertionError("fallback should use legacy acquire")

            def disable_wheel_cache(self):
                self.disable_calls += 1

            def rescan_offers(self):
                self.rescan_calls += 1
                return tuple(self._offers)

            def acquire_with_report(self, skill_ids, *, start_from_current=False):
                ids = tuple(skill_ids)
                self.old_acquire_calls += 1
                self._offers = [SkillOffer("a", "A", 1, 80, available=False, owned=True, select_enabled=False)]
                self.skill_points -= 80
                return self, SkillAcquireReport(requested_ids=ids, selected_ids=ids)

            def refresh_offers(self, previous_offers=()):
                return tuple(self._offers)

            def back_to_completion_confirm(self):
                return SimplePage(PageKind.COMPLETION_CONFIRM)

        page = SkillPage()
        events = _EventLog()

        result = self._run(page, events)

        self.assertEqual(result.status, "paused")
        self.assertEqual(page.scan_calls, 1)
        self.assertEqual(page.disable_calls, 1)
        self.assertEqual(page.old_acquire_calls, 0)
        self.assertEqual(page.rescan_calls, 0)
        self.assertTrue(any("已保留现场并暂停" in message for _kind, message, _details in events.events))

    def test_cached_acquire_navigation_failure_pauses_without_legacy_acquire(self) -> None:
        class SkillPage:
            page_kind = PageKind.SKILL_SELECTION
            skill_points = 500

            def __init__(self) -> None:
                self._offers = [SkillOffer("a", "A", 1, 80)]
                self.cached_calls = 0
                self.old_calls = 0
                self.disable_calls = 0

            @property
            def offers(self):
                return tuple(self._offers)

            def scan_skill_catalog_wheel(self):
                return _Catalog(self._offers)

            def acquire_with_report_cached(self, skill_ids, *, start_from_current=True):
                self.cached_calls += 1
                raise SkillListCacheNavigationError("visual anchor mismatch")

            def disable_wheel_cache(self):
                self.disable_calls += 1

            def acquire_with_report(self, skill_ids, *, start_from_current=False):
                ids = tuple(skill_ids)
                self.old_calls += 1
                self._offers = [SkillOffer("a", "A", 1, 80, available=False, owned=True, select_enabled=False)]
                self.skill_points -= 80
                return self, SkillAcquireReport(requested_ids=ids, selected_ids=ids)

            def refresh_offers(self, previous_offers=()):
                return tuple(self._offers)

            def rescan_offers(self):
                raise AssertionError("cached fallback should not rescan after successful scan")

            def back_to_completion_confirm(self):
                return SimplePage(PageKind.COMPLETION_CONFIRM)

        page = SkillPage()
        events = _EventLog()

        result = self._run(page, events)

        self.assertEqual(result.status, "paused")
        self.assertEqual(page.cached_calls, 1)
        self.assertEqual(page.old_calls, 0)
        self.assertEqual(page.disable_calls, 1)
        self.assertTrue(any("已保留现场并暂停" in message for _kind, message, _details in events.events))


if __name__ == "__main__":
    unittest.main()
