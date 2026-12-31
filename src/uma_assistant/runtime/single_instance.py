from __future__ import annotations

import ctypes
import hashlib
import os
from pathlib import Path


_ERROR_ALREADY_EXISTS = 183


class SingleInstanceLock:
    """Keep one interactive assistant process per data directory."""

    def __init__(self, identity: str | os.PathLike[str]) -> None:
        normalized = os.path.normcase(os.path.abspath(os.fspath(identity)))
        digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]
        self._name = f"Local\\UmaTrainingAssistant-{digest}"
        self._handle: int | None = None
        self._file_handle = None
        self._file_lock_path = Path(os.fspath(identity)).with_suffix(
            Path(os.fspath(identity)).suffix + ".instance.lock"
        )

    @property
    def name(self) -> str:
        return self._name

    def acquire(self) -> bool:
        if self._handle is not None or self._file_handle is not None:
            return True
        if os.name == "nt":
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            create_mutex = kernel32.CreateMutexW
            create_mutex.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
            create_mutex.restype = ctypes.c_void_p
            ctypes.set_last_error(0)
            handle = create_mutex(None, False, self._name)
            if not handle:
                raise OSError(ctypes.get_last_error(), "无法创建单实例互斥量")
            if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
                kernel32.CloseHandle(handle)
                return False
            self._handle = int(handle)
            return True

        import fcntl

        self._file_lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = self._file_lock_path.open("a+b")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            return False
        self._file_handle = handle
        return True

    def release(self) -> None:
        if self._handle is not None:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_bool
            kernel32.CloseHandle(self._handle)
            self._handle = None
        if self._file_handle is not None:
            import fcntl

            try:
                fcntl.flock(self._file_handle.fileno(), fcntl.LOCK_UN)
            finally:
                self._file_handle.close()
                self._file_handle = None

    def __enter__(self) -> "SingleInstanceLock":
        if not self.acquire():
            raise RuntimeError("助手已经在运行")
        return self

    def __exit__(self, _exc_type, _exc, _traceback) -> None:
        self.release()


def notify_already_running(app_name: str) -> None:
    message = "助手已经在本机运行。请切换到现有窗口，不要重复启动。"
    if os.name == "nt":
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.MessageBoxW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
        user32.MessageBoxW.restype = ctypes.c_int
        user32.MessageBoxW(None, message, app_name, 0x40)
        return
    print(f"{app_name}: {message}")
