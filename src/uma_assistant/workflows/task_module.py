from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Protocol


def normalize_task_text(value: object) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", "", text).casefold()


@dataclass(slots=True)
class ScreenControl:
    """One actionable control supplied by the future page observer."""

    key: str
    label: str = ""
    role: str = "button"
    state: str = "enabled"
    target: str = ""
    group: str = ""
    point: Any | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class TaskScreenState:
    """Observer-neutral snapshot used by task module handlers."""

    text: str = ""
    controls: list[ScreenControl] = field(default_factory=list)
    image_path: str = ""
    fields: dict[str, Any] = field(default_factory=dict)

    @property
    def normalized_text(self) -> str:
        return normalize_task_text(self.text)

    def find_control(
        self,
        *,
        role: str = "",
        key: str = "",
        label_contains: str = "",
        target: str = "",
        enabled_only: bool = False,
    ) -> ScreenControl | None:
        normalized_key = normalize_task_text(key)
        normalized_label = normalize_task_text(label_contains)
        normalized_target = normalize_task_text(target)
        for control in self.controls:
            if role and normalize_task_text(control.role) != normalize_task_text(role):
                continue
            if normalized_key and normalize_task_text(control.key) != normalized_key:
                continue
            if normalized_label and normalized_label not in normalize_task_text(control.label):
                continue
            if normalized_target and normalize_task_text(control.target) != normalized_target:
                continue
            if enabled_only and normalize_task_text(control.state) in {"disabled", "inactive"}:
                continue
            return control
        return None


@dataclass(slots=True)
class TaskModuleResult:
    status: str
    reason: str = ""
    steps: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def completed(self) -> bool:
        return self.status == "completed"

    @property
    def pause(self) -> bool:
        return self.status == "paused"

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "steps": list(self.steps),
            "details": dict(self.details),
        }


class TaskScreenPort(Protocol):
    """Minimal screen contract; concrete OCR/page observation is added later."""

    def capture(self) -> TaskScreenState:
        ...

    def click(self, control: ScreenControl, *, action_id: str, label: str) -> Any:
        ...

    def sleep(self, seconds: float) -> None:
        ...
