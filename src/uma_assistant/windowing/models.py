from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

KEEP_CURRENT_SIZE_KEY = "keep_current"


@dataclass(frozen=True, slots=True)
class ClientSizeChoice:
    key: str
    label: str
    width: int
    height: int


SUPPORTED_CLIENT_SIZES = (
    ClientSizeChoice("1600x900", "1600 × 900（客户端区）", 1600, 900),
    ClientSizeChoice("1366x768", "1366 × 768（客户端区）", 1366, 768),
)

_SUPPORTED_SIZE_MAP = {item.key: item for item in SUPPORTED_CLIENT_SIZES}


def normalize_client_size_key(key: str) -> str:
    normalized = str(key or KEEP_CURRENT_SIZE_KEY).strip().lower()
    if normalized == KEEP_CURRENT_SIZE_KEY:
        return normalized
    parts = normalized.split("x")
    if len(parts) != 2:
        raise ValueError(f"游戏客户区尺寸格式无效：{key}")
    try:
        width, height = (int(part) for part in parts)
    except ValueError as exc:
        raise ValueError(f"游戏客户区尺寸格式无效：{key}") from exc
    if width <= 0 or height <= 0 or width > 16384 or height > 16384:
        raise ValueError(f"游戏客户区尺寸超出支持范围：{key}")
    return f"{width}x{height}"


def client_size_choice_from_key(key: str) -> ClientSizeChoice | None:
    normalized = normalize_client_size_key(key)
    if normalized == KEEP_CURRENT_SIZE_KEY:
        return None
    supported = _SUPPORTED_SIZE_MAP.get(normalized)
    if supported is not None:
        return supported
    width, height = (int(part) for part in normalized.split("x"))
    return ClientSizeChoice(normalized, f"{width} × {height}（客户端区）", width, height)


def target_size_for_key(key: str, saved_keys: Iterable[str] = ()) -> ClientSizeChoice | None:
    normalized = normalize_client_size_key(key)
    if normalized == KEEP_CURRENT_SIZE_KEY:
        return None
    supported = _SUPPORTED_SIZE_MAP.get(normalized)
    if supported is not None:
        return supported
    saved = {normalize_client_size_key(item) for item in saved_keys}
    if normalized in saved:
        width, height = (int(part) for part in normalized.split("x"))
        return ClientSizeChoice(normalized, f"{width} × {height}（客户端区）", width, height)
    raise ValueError(f"不支持的目标游戏客户区尺寸：{key}")


def normalize_saved_client_size_keys(keys: Iterable[str]) -> list[str]:
    normalized_keys: list[str] = []
    for key in keys:
        normalized = normalize_client_size_key(key)
        if normalized == KEEP_CURRENT_SIZE_KEY or normalized in _SUPPORTED_SIZE_MAP:
            continue
        if normalized not in normalized_keys:
            normalized_keys.append(normalized)
    return normalized_keys


@dataclass(frozen=True, slots=True)
class WindowRect:
    left: int
    top: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height


@dataclass(frozen=True, slots=True)
class WindowPlacement:
    flags: int
    show_command: int
    min_x: int
    min_y: int
    max_x: int
    max_y: int
    normal_rect: WindowRect


@dataclass(frozen=True, slots=True)
class WindowState:
    outer_rect: WindowRect
    client_width: int
    client_height: int
    client_x: int
    client_y: int
    dpi_scale: float
    minimized: bool
    maximized: bool
    placement: WindowPlacement
    monitor_rect: WindowRect
    work_area: WindowRect

    @property
    def covers_full_monitor(self) -> bool:
        return self.outer_rect == self.monitor_rect


@dataclass(frozen=True, slots=True)
class WindowOperationResult:
    ok: bool
    changed: bool
    message: str
    target: ClientSizeChoice | None = None
    state: WindowState | None = None
    already_target: bool = False
    restored: bool = False
