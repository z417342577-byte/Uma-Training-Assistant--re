from __future__ import annotations

from typing import Any, cast

from uma_assistant.workflows.page_contracts import (
    HotSpringEventPage,
    PageActionError,
    PageKind,
    TaskPage,
)
from uma_assistant.workflows.task_module import TaskModuleResult


class HotSpringEventHandler:
    """Enter super-skip for a detected hot-spring event and return to Auto."""

    def __init__(self, *, control=None, event_log=None) -> None:
        self.control = control
        self.event_log = event_log

    def _checkpoint(self, name: str) -> None:
        if self.control is not None:
            self.control.checkpoint(name)

    def _event(self, message: str, **details: Any) -> None:
        if self.event_log is not None:
            self.event_log.write("task.hot_spring_event", message, **details)

    def run(self, page: TaskPage) -> TaskModuleResult:
        if page.page_kind != PageKind.HOT_SPRING_EVENT:
            return TaskModuleResult("not_required", "hot_spring_event_not_present")
        try:
            self._checkpoint("hot_spring_event:start_super_skip")
            next_page = cast(HotSpringEventPage, page).start_super_skip()
            next_kind = str(getattr(next_page, "page_kind", "") or "")
            if next_kind == PageKind.HOT_SPRING_EVENT:
                reason = "进入温泉事件超速跳过后仍停留在温泉事件页面"
                self._event(reason, next_page_kind=next_kind)
                return TaskModuleResult("paused", reason)
            self._event(
                "已点击两次 SKIP 并进入温泉事件超速跳过，交回 Auto 等待",
                next_page_kind=next_kind,
            )
            return TaskModuleResult(
                "completed",
                "hot_spring_super_skip_started",
                steps=["start_super_skip"],
                details={"next_page_kind": next_kind},
            )
        except (AttributeError, PageActionError) as exc:
            reason = str(exc) or "无法启动温泉事件超速跳过"
            self._event(reason)
            return TaskModuleResult("paused", reason)
