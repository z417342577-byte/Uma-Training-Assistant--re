from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from uma_assistant.devices.base import ViewportGeometry
from uma_assistant.domain.layout import viewport_display_mode
from uma_assistant.runtime.screenshots import save_bgra_png


@dataclass(frozen=True, slots=True)
class ViewportProfile:
    width: int
    height: int
    orientation: str
    aspect_ratio: float
    dpi_scale: float = 1.0
    layout_key: str = ""

    @classmethod
    def from_geometry(
        cls,
        geometry: ViewportGeometry,
        *,
        layout_key: str = "",
    ) -> ViewportProfile:
        width = int(geometry.width)
        height = int(geometry.height)
        if width <= 0 or height <= 0:
            orientation = "unknown"
            aspect_ratio = 0.0
        else:
            orientation = viewport_display_mode(width, height)
            aspect_ratio = width / height
        return cls(
            width=width,
            height=height,
            orientation=orientation,
            aspect_ratio=aspect_ratio,
            dpi_scale=float(getattr(geometry, "dpi_scale", 1.0) or 1.0),
            layout_key=str(layout_key or ""),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "width": self.width,
            "height": self.height,
            "orientation": self.orientation,
            "aspect_ratio": round(self.aspect_ratio, 6),
            "dpi_scale": self.dpi_scale,
            "layout_key": self.layout_key,
        }


@dataclass(frozen=True, slots=True)
class ViewportCheck:
    ok: bool
    reason_code: str
    message: str
    baseline: ViewportProfile
    current: ViewportProfile
    aspect_ratio_delta: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "reason_code": self.reason_code,
            "message": self.message,
            "baseline": self.baseline.as_dict(),
            "current": self.current.as_dict(),
            "aspect_ratio_delta": round(self.aspect_ratio_delta, 6),
        }


class ViewportGuardError(RuntimeError):
    """Raised when geometry changes enough that automated actions must pause."""

    def __init__(self, check: ViewportCheck, *, screenshot_path: str = "") -> None:
        super().__init__(check.message)
        self.reason_code = check.reason_code
        self.check = check
        self.details = {
            "reason_code": check.reason_code,
            "baseline": check.baseline.as_dict(),
            "current": check.current.as_dict(),
            "aspect_ratio_delta": round(check.aspect_ratio_delta, 6),
            "screenshot_path": str(screenshot_path or ""),
        }


class ViewportGuard:
    """Track the actual task viewport and pause on material geometry changes.

    The baseline is read from the live backend by default, so no fixed
    resolution is assumed. Same-orientation windows with an approximately
    equal aspect ratio continue to use normalized coordinates. Orientation,
    aspect-ratio or explicit layout changes require a new calibration profile.
    """

    def __init__(
        self,
        backend,
        *,
        baseline: ViewportProfile | None = None,
        baseline_geometry: ViewportGeometry | None = None,
        aspect_ratio_tolerance: float = 0.05,
        layout_key: str = "",
        layout_key_provider: Callable[[], str] | None = None,
        screenshots_dir: str | Path | None = None,
        control=None,
        event_log=None,
    ) -> None:
        self.backend = backend
        self.aspect_ratio_tolerance = max(0.0, float(aspect_ratio_tolerance))
        self.layout_key_provider = layout_key_provider
        self.screenshots_dir = Path(screenshots_dir) if screenshots_dir is not None else None
        self.control = control
        self.event_log = event_log
        if baseline is not None:
            self.baseline = baseline
        else:
            geometry = baseline_geometry
            if geometry is None:
                geometry = backend.get_viewport_geometry()
            self.baseline = ViewportProfile.from_geometry(
                geometry,
                layout_key=layout_key,
            )

    def _checkpoint(self, name: str) -> None:
        if self.control is not None:
            self.control.checkpoint(name)

    def _event(self, kind: str, message: str, **details: Any) -> None:
        if self.event_log is not None:
            self.event_log.write(kind, message, **details)

    def check(
        self,
        *,
        observed_layout_key: str | None = None,
    ) -> ViewportCheck:
        geometry = self.backend.get_viewport_geometry()
        layout_key = observed_layout_key
        if layout_key is None and self.layout_key_provider is not None:
            layout_key = str(self.layout_key_provider() or "")
        current = ViewportProfile.from_geometry(
            geometry,
            layout_key=str(layout_key or ""),
        )

        if current.width <= 0 or current.height <= 0:
            return ViewportCheck(
                False,
                "viewport_invalid",
                f"游戏视口尺寸无效：{current.width}×{current.height}",
                self.baseline,
                current,
                0.0,
            )

        delta = abs(current.aspect_ratio - self.baseline.aspect_ratio) / max(
            self.baseline.aspect_ratio,
            1e-9,
        )
        if current.orientation != self.baseline.orientation:
            return ViewportCheck(
                False,
                "viewport_orientation_changed",
                (
                    "游戏画面方向已变化，任务已暂停："
                    f"基线 {self.baseline.width}×{self.baseline.height} "
                    f"({self.baseline.orientation})，当前 "
                    f"{current.width}×{current.height} ({current.orientation})"
                ),
                self.baseline,
                current,
                delta,
            )
        if delta > self.aspect_ratio_tolerance:
            return ViewportCheck(
                False,
                "viewport_aspect_ratio_changed",
                (
                    "游戏窗口宽高比明显变化，任务已暂停："
                    f"基线 {self.baseline.width}×{self.baseline.height} "
                    f"({self.baseline.aspect_ratio:.4f})，当前 "
                    f"{current.width}×{current.height} ({current.aspect_ratio:.4f})"
                ),
                self.baseline,
                current,
                delta,
            )
        if (
            self.baseline.layout_key
            and current.layout_key
            and self.baseline.layout_key != current.layout_key
        ):
            return ViewportCheck(
                False,
                "viewport_layout_changed",
                (
                    "游戏页面布局与标定基线不一致，任务已暂停："
                    f"{self.baseline.layout_key} -> {current.layout_key}"
                ),
                self.baseline,
                current,
                delta,
            )
        return ViewportCheck(
            True,
            "viewport_ok",
            "游戏视口与标定基线兼容",
            self.baseline,
            current,
            delta,
        )

    def _capture_diagnostic(self, current: ViewportProfile) -> str:
        if self.screenshots_dir is None:
            return ""
        try:
            captured = self.backend.capture_game_viewport()
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            filename = (
                f"task-viewport-mismatch-{stamp}-{uuid.uuid4().hex[:6]}-"
                f"{current.width}x{current.height}.png"
            )
            path = save_bgra_png(self.screenshots_dir / filename, captured)
            return str(path)
        except Exception as exc:
            self._event(
                "task.observer.viewport_capture_failed",
                "视口变化后保存诊断截图失败",
                error=str(exc),
                baseline=self.baseline.as_dict(),
                current=current.as_dict(),
            )
            return ""

    def ensure(self, *, observed_layout_key: str | None = None) -> ViewportCheck:
        self._checkpoint("task_viewport:check")
        check = self.check(observed_layout_key=observed_layout_key)
        if check.ok:
            return check
        screenshot_path = self._capture_diagnostic(check.current)
        details = {
            **check.as_dict(),
            "screenshot_path": screenshot_path,
        }
        event_details = dict(details)
        event_details.pop("message", None)
        self._event(
            "task.observer.viewport_mismatch",
            check.message,
            **event_details,
        )
        raise ViewportGuardError(check, screenshot_path=screenshot_path)
