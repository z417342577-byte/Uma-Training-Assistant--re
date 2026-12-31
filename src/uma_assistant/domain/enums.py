from __future__ import annotations

from enum import Enum


class SelectionMode(str, Enum):
    FOLLOW_STARTUP = "follow_startup"
    FIXED = "fixed"


class TaskEntryMode(str, Enum):
    NEW_TRAINING = "new_training"
    ATTACH_ONGOING_TRAINING = "attach_ongoing_training"


class BackendStatus(str, Enum):
    AVAILABLE = "available"
    RESERVED = "reserved"
    DISABLED = "disabled"


class ScopeStatus(str, Enum):
    IN_SCOPE = "in_scope"
    RESERVED = "reserved"
    FUTURE = "future"


class BackendFamily(str, Enum):
    WINDOWS_CLIENT = "windows_client"
    ANDROID_EMULATOR = "android_emulator"
    ANDROID_DEVICE = "android_device"
    MAC_WRAPPER = "mac_wrapper"


class DeviceKind(str, Enum):
    WINDOWS_WINDOW = "windows_window"
    ANDROID_EMULATOR = "android_emulator"
    ANDROID_DEVICE = "android_device"
    REMOTE_DISPLAY = "remote_display"


class GameDisplayMode(str, Enum):
    LANDSCAPE = "landscape"
    PORTRAIT = "portrait"


class StaminaTriggerMode(str, Enum):
    EXPLICIT_SHORTAGE = "explicit_shortage"
    THRESHOLD = "threshold"


class NoItemPolicy(str, Enum):
    PAUSE = "pause"
    STOP_BATCH = "stop_batch"


class FactorType(str, Enum):
    WHITE = "white"
    BLUE = "blue"
    PINK = "pink"
    GREEN = "green"


class RunStatus(str, Enum):
    PENDING = "pending"
    COMMITTED = "committed"
    ABORTED = "aborted"


class TaskSessionStatus(str, Enum):
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    STOPPED = "stopped"
    FAILED = "failed"


class TaskExecutionPhase(str, Enum):
    STARTUP = "startup"
    TRAINING_PREPARATION = "training_preparation"
    ATTACHING_TRAINING = "attaching_training"
    TRAINING_ACTIVE = "training_active"
    SETTLEMENT = "settlement"
    ROUND_TRANSITION = "round_transition"
    COMPLETED = "completed"
    STOPPED = "stopped"


class CatalogSource(str, Enum):
    WEB_FETCH = "web_fetch"
    GAME_FILTER_SCAN = "game_filter_scan"
    IMPORTED_PACKAGE = "imported_package"


class SupervisorState(str, Enum):
    IDLE = "idle"
    PRECHECK = "precheck"
    OBSERVING = "observing"
    TAKING_OVER = "taking_over"
    WAITING_USER = "waiting_user"
    COMPLETED = "completed"
    FAILED = "failed"
