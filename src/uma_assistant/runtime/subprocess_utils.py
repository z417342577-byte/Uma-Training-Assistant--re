from __future__ import annotations

import os
import subprocess
from typing import Any


def silent_windows_subprocess_kwargs(*, extra_creationflags: int = 0) -> dict[str, Any]:
    """Return process options that prevent console windows on Windows."""

    if os.name != "nt":
        return {}
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 0
    creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) | int(extra_creationflags)
    return {
        "creationflags": creationflags,
        "startupinfo": info,
    }
