from __future__ import annotations

import unittest
from types import SimpleNamespace

from uma_assistant.ui.scroll_utils import CoalescedCanvasScroll


class FakeOwner:
    def __init__(self) -> None:
        self.callbacks: dict[str, tuple[int, object]] = {}
        self._counter = 0

    def after(self, delay: int, callback):
        self._counter += 1
        job_id = f"job-{self._counter}"
        self.callbacks[job_id] = (int(delay), callback)
        return job_id

    def after_cancel(self, job_id: str) -> None:
        self.callbacks.pop(job_id, None)

    def run_all(self) -> None:
        while self.callbacks:
            job_id = next(iter(self.callbacks))
            _delay, callback = self.callbacks.pop(job_id)
            callback()


class FakeCanvas:
    def __init__(self) -> None:
        self.options: dict[str, object] = {}
        self.scroll_calls: list[tuple[int, str]] = []
        self.yview_calls: list[tuple[str, ...]] = []
        self.repaints = 0

    def configure(self, **kwargs) -> None:
        self.options.update(kwargs)

    def yview_scroll(self, steps: int, what: str) -> None:
        self.scroll_calls.append((steps, what))

    def yview(self, *args) -> None:
        self.yview_calls.append(tuple(args))

    def update_idletasks(self) -> None:
        self.repaints += 1


class CoalescedCanvasScrollTests(unittest.TestCase):
    def test_rapid_wheel_events_are_coalesced_and_repainted_once(self) -> None:
        owner = FakeOwner()
        canvas = FakeCanvas()
        scroller = CoalescedCanvasScroll(owner, canvas)
        self.assertEqual(canvas.options["yscrollincrement"], 24)

        for _ in range(5):
            self.assertEqual(scroller.mousewheel(SimpleNamespace(delta=120)), "break")
        self.assertEqual(canvas.scroll_calls, [])
        self.assertEqual(canvas.repaints, 0)
        self.assertEqual(len(owner.callbacks), 1)

        owner.run_all()
        self.assertEqual(canvas.scroll_calls, [(-10, "units")])
        self.assertEqual(canvas.repaints, 1)
        self.assertEqual(owner.callbacks, {})

    def test_small_touchpad_deltas_accumulate_until_one_notch(self) -> None:
        owner = FakeOwner()
        canvas = FakeCanvas()
        scroller = CoalescedCanvasScroll(owner, canvas)
        for _ in range(3):
            scroller.mousewheel(SimpleNamespace(delta=30))
        self.assertEqual(owner.callbacks, {})
        self.assertEqual(canvas.scroll_calls, [])

        scroller.mousewheel(SimpleNamespace(delta=30))
        self.assertEqual(len(owner.callbacks), 1)
        owner.run_all()
        self.assertEqual(canvas.scroll_calls, [(-2, "units")])
        self.assertEqual(canvas.repaints, 1)

    def test_scrollbar_drag_coalesces_to_latest_position_and_repaints_once(self) -> None:
        owner = FakeOwner()
        canvas = FakeCanvas()
        scroller = CoalescedCanvasScroll(owner, canvas)
        scroller.mousewheel(SimpleNamespace(delta=-120))
        self.assertEqual(len(owner.callbacks), 1)

        scroller.yview("moveto", "0.25")
        scroller.yview("moveto", "0.50")
        scroller.yview("moveto", "0.75")
        self.assertEqual(len(owner.callbacks), 1)
        self.assertEqual(canvas.scroll_calls, [])
        self.assertEqual(canvas.yview_calls, [])

        owner.run_all()
        self.assertEqual(canvas.yview_calls, [("moveto", "0.75")])
        self.assertEqual(canvas.repaints, 1)

    def test_scrollbar_arrow_steps_accumulate_before_flush(self) -> None:
        owner = FakeOwner()
        canvas = FakeCanvas()
        scroller = CoalescedCanvasScroll(owner, canvas)
        scroller.yview("scroll", "1", "units")
        scroller.yview("scroll", "2", "units")
        scroller.yview("scroll", "-1", "units")
        owner.run_all()
        self.assertEqual(canvas.yview_calls, [("scroll", "2", "units")])
        self.assertEqual(canvas.repaints, 1)

    def test_destroy_cancels_scheduled_scroll(self) -> None:
        owner = FakeOwner()
        canvas = FakeCanvas()
        scroller = CoalescedCanvasScroll(owner, canvas)
        scroller.mousewheel(SimpleNamespace(delta=120))
        scroller.yview("moveto", "0.5")
        scroller.destroy()
        self.assertEqual(owner.callbacks, {})
        owner.run_all()
        self.assertEqual(canvas.scroll_calls, [])
        self.assertEqual(canvas.yview_calls, [])


if __name__ == "__main__":
    unittest.main()
