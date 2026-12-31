from __future__ import annotations

import ctypes
import sys
import tkinter as tk


if sys.platform == "win32":
    _windows_redraw = ctypes.WinDLL("user32", use_last_error=True).RedrawWindow
    _windows_redraw.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint,
    ]
    _windows_redraw.restype = ctypes.c_int
else:
    _windows_redraw = None


def _force_native_redraw(widget: tk.Misc) -> None:
    """Synchronously repaint a Tk window and its native child controls."""

    if _windows_redraw is None:
        return
    exists = getattr(widget, "winfo_exists", None)
    if not callable(exists):
        return
    try:
        if not exists():
            return
        handle = int(widget.winfo_id())
    except (tk.TclError, ValueError):
        return
    if not handle:
        return
    # RDW_INVALIDATE | RDW_ALLCHILDREN | RDW_UPDATENOW
    try:
        _windows_redraw(handle, None, None, 0x0001 | 0x0080 | 0x0100)
    except OSError:
        return


class CoalescedCanvasScroll:
    """Smooth Canvas scrolling without stale frames from rapid wheel input.

    Tk keeps display updates in an idle queue. Embedded frames can therefore leave
    trails when many wheel events arrive before the previous frame is painted. This
    helper combines wheel input over a short window, moves by a fixed pixel unit,
    and flushes pending redraws immediately after each actual movement.
    """

    def __init__(
        self,
        owner: tk.Misc,
        canvas: tk.Canvas,
        *,
        pixel_unit: int = 24,
        units_per_notch: int = 2,
        flush_delay_ms: int = 8,
        drag_delay_ms: int = 16,
    ) -> None:
        self.owner = owner
        self.canvas = canvas
        self.units_per_notch = max(1, int(units_per_notch))
        self.flush_delay_ms = max(1, int(flush_delay_ms))
        self.drag_delay_ms = max(1, int(drag_delay_ms))
        self._pending_steps = 0
        self._wheel_remainder = 0
        self._flush_job: str | None = None
        self._bar_command: tuple[str, ...] | None = None
        self._bar_job: str | None = None
        self._destroyed = False
        try:
            self.canvas.configure(yscrollincrement=max(1, int(pixel_unit)))
        except tk.TclError:
            pass

    @staticmethod
    def _event_delta(event) -> int:
        number = getattr(event, "num", None)
        if number == 4:
            return 120
        if number == 5:
            return -120
        try:
            return int(getattr(event, "delta", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def mousewheel(self, event) -> str:
        if self._destroyed:
            return "break"
        delta = self._event_delta(event)
        if not delta:
            return "break"
        self._cancel_bar_pending()
        self._wheel_remainder += delta
        notches = int(self._wheel_remainder / 120)
        if notches == 0:
            return "break"
        self._wheel_remainder -= notches * 120
        self._pending_steps -= notches * self.units_per_notch
        if self._flush_job is None:
            try:
                self._flush_job = self.owner.after(self.flush_delay_ms, self.flush)
            except tk.TclError:
                self._flush_job = None
                self._pending_steps = 0
        return "break"

    def flush(self) -> None:
        self._flush_job = None
        if self._destroyed:
            self._pending_steps = 0
            return
        steps = self._pending_steps
        self._pending_steps = 0
        if not steps:
            return
        try:
            self.canvas.yview_scroll(steps, "units")
            self.repaint()
        except tk.TclError:
            self._destroyed = True

    def yview(self, *args) -> None:
        """Coalesce scrollbar drag events to one Canvas move and repaint per frame."""

        self._cancel_wheel_pending()
        if self._destroyed:
            return
        if not args:
            self._flush_bar_command()
            return
        if args[0] == "moveto":
            self._bar_command = tuple(args)
        elif args[0] == "scroll" and self._bar_command and self._bar_command[0] == "scroll":
            try:
                current = int(self._bar_command[1])
                incoming = int(args[1])
                unit = args[2] if len(args) > 2 else self._bar_command[2]
                self._bar_command = ("scroll", str(current + incoming), unit)
            except (IndexError, TypeError, ValueError):
                self._bar_command = tuple(args)
        else:
            self._bar_command = tuple(args)
        if self._bar_job is None:
            try:
                self._bar_job = self.owner.after(self.drag_delay_ms, self._flush_bar_command)
            except tk.TclError:
                self._bar_job = None
                self._bar_command = None

    def _flush_bar_command(self) -> None:
        self._bar_job = None
        command = self._bar_command
        self._bar_command = None
        if self._destroyed or not command:
            return
        try:
            self.canvas.yview(*command)
            self.repaint()
        except tk.TclError:
            self._destroyed = True

    def repaint(self) -> None:
        if self._destroyed:
            return
        try:
            # Tk repaint work is idle-based; flush it before the next wheel event.
            self.canvas.update_idletasks()
            _force_native_redraw(self.canvas)
        except tk.TclError:
            self._destroyed = True

    def scroll_units(self, steps: int) -> None:
        if self._destroyed:
            return
        try:
            self.canvas.yview_scroll(int(steps), "units")
            self.repaint()
        except tk.TclError:
            self._destroyed = True

    def _cancel_pending(self) -> None:
        self._cancel_wheel_pending()
        self._cancel_bar_pending()

    def _cancel_wheel_pending(self) -> None:
        self._pending_steps = 0
        self._wheel_remainder = 0
        if self._flush_job is None:
            return
        try:
            self.owner.after_cancel(self._flush_job)
        except tk.TclError:
            pass
        self._flush_job = None

    def _cancel_bar_pending(self) -> None:
        self._bar_command = None
        if self._bar_job is None:
            return
        try:
            self.owner.after_cancel(self._bar_job)
        except tk.TclError:
            pass
        self._bar_job = None

    def destroy(self) -> None:
        self._cancel_pending()
        self._destroyed = True
