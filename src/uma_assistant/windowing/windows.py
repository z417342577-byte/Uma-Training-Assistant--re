from __future__ import annotations

from uma_assistant.devices import win32

from .models import WindowPlacement, WindowRect, WindowState


class WindowsWindowAdapter:
    """Narrow adapter between the window manager and the project's Win32 bindings."""

    @staticmethod
    def _require_windows() -> None:
        if not win32.IS_WINDOWS:
            raise RuntimeError("游戏窗口调整仅在 Windows 可用")

    def is_window(self, hwnd: int) -> bool:
        return win32.is_window(hwnd)

    def is_visible(self, hwnd: int) -> bool:
        return win32.is_window_visible(hwnd)

    def is_hung(self, hwnd: int) -> bool:
        return win32.is_hung(hwnd)

    def read_state(self, hwnd: int) -> WindowState:
        self._require_windows()
        geometry = win32.geometry_for_window(hwnd)
        outer = win32.window_rect(hwnd)
        native_placement = win32.window_placement(hwnd)
        monitor, work_area = win32.monitor_rects(hwnd)
        return WindowState(
            outer_rect=WindowRect(outer[0], outer[1], outer[2], outer[3]),
            client_width=geometry.width,
            client_height=geometry.height,
            client_x=geometry.offset_x,
            client_y=geometry.offset_y,
            dpi_scale=geometry.dpi_scale,
            minimized=bool(win32.is_iconic(hwnd)),
            maximized=bool(win32.is_zoomed(hwnd)),
            placement=WindowPlacement(
                flags=native_placement.flags,
                show_command=native_placement.show_command,
                min_x=native_placement.min_x,
                min_y=native_placement.min_y,
                max_x=native_placement.max_x,
                max_y=native_placement.max_y,
                normal_rect=WindowRect(
                    native_placement.normal_left,
                    native_placement.normal_top,
                    native_placement.normal_right - native_placement.normal_left,
                    native_placement.normal_bottom - native_placement.normal_top,
                ),
            ),
            monitor_rect=WindowRect(monitor[0], monitor[1], monitor[2], monitor[3]),
            work_area=WindowRect(work_area[0], work_area[1], work_area[2], work_area[3]),
        )

    def show_normal(self, hwnd: int) -> None:
        self._require_windows()
        win32.show_window_normal(hwnd)

    def set_window_rect(self, hwnd: int, rect: WindowRect) -> None:
        self._require_windows()
        win32.move_window(hwnd, rect.left, rect.top, rect.width, rect.height)

    def restore_placement(self, hwnd: int, placement: WindowPlacement) -> None:
        self._require_windows()
        normal = placement.normal_rect
        win32.set_window_placement(
            hwnd,
            win32.WindowPlacementInfo(
                flags=placement.flags,
                show_command=placement.show_command,
                min_x=placement.min_x,
                min_y=placement.min_y,
                max_x=placement.max_x,
                max_y=placement.max_y,
                normal_left=normal.left,
                normal_top=normal.top,
                normal_right=normal.right,
                normal_bottom=normal.bottom,
            ),
        )
