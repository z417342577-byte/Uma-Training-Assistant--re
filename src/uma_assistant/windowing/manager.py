from __future__ import annotations

import threading
from typing import Protocol

from .models import (
    ClientSizeChoice,
    WindowOperationResult,
    WindowPlacement,
    WindowRect,
    WindowState,
)


class WindowAdapter(Protocol):
    def is_window(self, hwnd: int) -> bool: ...

    def is_visible(self, hwnd: int) -> bool: ...

    def is_hung(self, hwnd: int) -> bool: ...

    def read_state(self, hwnd: int) -> WindowState: ...

    def show_normal(self, hwnd: int) -> None: ...

    def set_window_rect(self, hwnd: int, rect: WindowRect) -> None: ...

    def restore_placement(self, hwnd: int, placement: WindowPlacement) -> None: ...


class GameWindowManager:
    """Resize a game window's client area and preserve its original placement."""

    def __init__(self, adapter: WindowAdapter) -> None:
        self.adapter = adapter
        self._originals: dict[int, WindowPlacement] = {}
        self._order: list[int] = []
        self._lock = threading.RLock()

    @property
    def has_saved_state(self) -> bool:
        with self._lock:
            return bool(self._order)

    @property
    def active_hwnd(self) -> int | None:
        with self._lock:
            return self._order[-1] if self._order else None

    def has_saved_state_for(self, hwnd: int) -> bool:
        with self._lock:
            return int(hwnd) in self._originals

    def _validate_target(self, target: ClientSizeChoice) -> None:
        if target.width <= 0 or target.height <= 0:
            raise ValueError("目标客户区尺寸必须为正整数")

    def _remember_order(self, hwnd: int) -> None:
        if hwnd in self._order:
            self._order.remove(hwnd)
        self._order.append(hwnd)

    def _rollback(
        self,
        hwnd: int,
        placement: WindowPlacement,
        original_error: str,
    ) -> str:
        try:
            self.adapter.restore_placement(hwnd, placement)
        except Exception as exc:
            return f"{original_error}；回滚原窗口状态也失败：{exc}"
        return original_error

    def apply(self, hwnd: int, target: ClientSizeChoice) -> WindowOperationResult:
        hwnd = int(hwnd or 0)
        with self._lock:
            try:
                self._validate_target(target)
            except ValueError as exc:
                return WindowOperationResult(False, False, str(exc), target=target)
            if hwnd <= 0:
                return WindowOperationResult(False, False, "未提供有效的游戏窗口句柄", target=target)
            try:
                if not self.adapter.is_window(hwnd):
                    return WindowOperationResult(False, False, "游戏窗口已经关闭", target=target)
                if not self.adapter.is_visible(hwnd):
                    return WindowOperationResult(False, False, "游戏窗口当前不可见，无法调整", target=target)
                if self.adapter.is_hung(hwnd):
                    return WindowOperationResult(False, False, "游戏窗口当前无响应，无法调整", target=target)
                initial = self.adapter.read_state(hwnd)
            except Exception as exc:
                return WindowOperationResult(False, False, f"读取游戏窗口状态失败：{exc}", target=target)

            if initial.client_width == target.width and initial.client_height == target.height:
                return WindowOperationResult(
                    True,
                    False,
                    f"窗口客户区已经为 {target.width}×{target.height}，无需调整",
                    target=target,
                    state=initial,
                    already_target=True,
                )

            if not initial.minimized and not initial.maximized and initial.covers_full_monitor:
                return WindowOperationResult(
                    False,
                    False,
                    "游戏窗口当前铺满显示器，可能处于独占全屏或无边框全屏；请先切换为窗口化模式",
                    target=target,
                    state=initial,
                )

            placement_before_attempt = initial.placement
            changed = False
            try:
                normal_state = initial
                if initial.minimized or initial.maximized:
                    self.adapter.show_normal(hwnd)
                    changed = True
                    normal_state = self.adapter.read_state(hwnd)

                frame_width = max(0, normal_state.outer_rect.width - normal_state.client_width)
                frame_height = max(0, normal_state.outer_rect.height - normal_state.client_height)
                target_outer = WindowRect(
                    normal_state.outer_rect.left,
                    normal_state.outer_rect.top,
                    target.width + frame_width,
                    target.height + frame_height,
                )
                if (
                    target_outer.width > normal_state.work_area.width
                    or target_outer.height > normal_state.work_area.height
                ):
                    error = (
                        f"目标窗口外尺寸 {target_outer.width}×{target_outer.height} "
                        f"超过当前显示器工作区 {normal_state.work_area.width}×{normal_state.work_area.height}"
                    )
                    if changed:
                        error = self._rollback(hwnd, placement_before_attempt, error)
                    return WindowOperationResult(False, changed, error, target=target, state=normal_state)

                self.adapter.set_window_rect(hwnd, target_outer)
                changed = True
                actual = self.adapter.read_state(hwnd)
                width_error = target.width - actual.client_width
                height_error = target.height - actual.client_height
                if width_error or height_error:
                    corrected = WindowRect(
                        actual.outer_rect.left,
                        actual.outer_rect.top,
                        max(1, actual.outer_rect.width + width_error),
                        max(1, actual.outer_rect.height + height_error),
                    )
                    self.adapter.set_window_rect(hwnd, corrected)
                    actual = self.adapter.read_state(hwnd)

                if actual.client_width != target.width or actual.client_height != target.height:
                    raise OSError(
                        f"调整后实际客户区为 {actual.client_width}×{actual.client_height}，"
                        f"未达到目标 {target.width}×{target.height}"
                    )
            except Exception as exc:
                message = self._rollback(hwnd, placement_before_attempt, f"调整游戏窗口失败：{exc}")
                return WindowOperationResult(False, changed, message, target=target)

            if hwnd not in self._originals:
                self._originals[hwnd] = placement_before_attempt
            self._remember_order(hwnd)
            return WindowOperationResult(
                True,
                True,
                f"游戏窗口客户区已调整为 {target.width}×{target.height}",
                target=target,
                state=actual,
            )

    def restore(self, hwnd: int | None = None) -> WindowOperationResult:
        with self._lock:
            selected = int(hwnd) if hwnd is not None else (self._order[-1] if self._order else 0)
            placement = self._originals.get(selected)
            if selected <= 0 or placement is None:
                return WindowOperationResult(True, False, "当前没有由助手保存的游戏窗口状态需要恢复")
            try:
                if not self.adapter.is_window(selected):
                    self._originals.pop(selected, None)
                    if selected in self._order:
                        self._order.remove(selected)
                    return WindowOperationResult(False, False, "游戏窗口已经关闭，无法恢复原窗口状态")
                self.adapter.restore_placement(selected, placement)
                state = self.adapter.read_state(selected)
            except Exception as exc:
                return WindowOperationResult(False, False, f"恢复原游戏窗口状态失败：{exc}")
            self._originals.pop(selected, None)
            if selected in self._order:
                self._order.remove(selected)
            return WindowOperationResult(
                True,
                True,
                "已恢复助手调整前的游戏窗口尺寸和窗口状态",
                state=state,
                restored=True,
            )

    def restore_all(self) -> list[WindowOperationResult]:
        with self._lock:
            handles = list(reversed(self._order))
            return [self.restore(hwnd) for hwnd in handles]
