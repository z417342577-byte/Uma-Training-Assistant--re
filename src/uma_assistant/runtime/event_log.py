from __future__ import annotations

import json
import threading
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from uma_assistant.domain.serialization import to_primitive


class EventLog:
    """Append-only structured event log with bounded rotation and time queries."""

    DEFAULT_MAX_BYTES = 8 * 1024 * 1024
    DEFAULT_BACKUP_COUNT = 4

    def __init__(
        self,
        path: Path,
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        backup_count: int = DEFAULT_BACKUP_COUNT,
    ) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_bytes = max(0, int(max_bytes))
        self.backup_count = max(0, int(backup_count))
        self._lock = threading.RLock()

    def _archive_path(self, index: int) -> Path:
        return self.path.with_name(f"{self.path.name}.{index}")

    def _paths_oldest_first(self) -> list[Path]:
        backups = [
            self._archive_path(index)
            for index in range(self.backup_count, 0, -1)
            if self._archive_path(index).is_file()
        ]
        if self.path.is_file():
            backups.append(self.path)
        return backups

    def _rotate_locked(self) -> None:
        if self.backup_count <= 0:
            return
        oldest = self._archive_path(self.backup_count)
        if oldest.exists():
            oldest.unlink(missing_ok=True)
        for index in range(self.backup_count - 1, 0, -1):
            source = self._archive_path(index)
            if source.exists():
                source.replace(self._archive_path(index + 1))
        if self.path.exists():
            self.path.replace(self._archive_path(1))

    def write(self, kind: str, message: str, **details: Any) -> None:
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "kind": kind,
            "message": message,
            "details": to_primitive(details),
        }
        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            if self.max_bytes > 0 and self.path.is_file() and self.path.stat().st_size >= self.max_bytes:
                self._rotate_locked()
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")

    @staticmethod
    def _parse_entry(line: str) -> dict[str, Any] | None:
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            return None
        return entry if isinstance(entry, dict) else None

    @staticmethod
    def _entry_timestamp(entry: dict[str, Any]) -> datetime | None:
        try:
            timestamp = datetime.fromisoformat(str(entry.get("timestamp") or ""))
        except (TypeError, ValueError):
            return None
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        return timestamp.astimezone(timezone.utc)

    def tail(self, limit: int = 200) -> list[dict[str, Any]]:
        size = max(0, int(limit))
        if size == 0:
            return []
        with self._lock:
            paths = self._paths_oldest_first()
            lines: deque[dict[str, Any]] = deque(maxlen=size)
            for path in paths:
                with path.open("r", encoding="utf-8", errors="replace") as handle:
                    for line in handle:
                        entry = self._parse_entry(line)
                        if entry is not None:
                            lines.append(entry)
        return list(lines)

    def tail_since(self, cutoff: datetime, limit: int = 200) -> list[dict[str, Any]]:
        entries, _total = self.tail_since_with_total(cutoff, limit)
        return entries

    def tail_since_with_total(self, cutoff: datetime, limit: int = 200) -> tuple[list[dict[str, Any]], int]:
        """Return the newest entries in the window and the full count in that window."""
        cutoff_utc = cutoff.astimezone(timezone.utc) if cutoff.tzinfo else cutoff.replace(tzinfo=timezone.utc)
        size = max(0, int(limit))
        entries: deque[dict[str, Any]] = deque(maxlen=size if size else 1)
        total = 0
        with self._lock:
            for path in self._paths_oldest_first():
                with path.open("r", encoding="utf-8", errors="replace") as handle:
                    for line in handle:
                        entry = self._parse_entry(line)
                        if entry is None:
                            continue
                        timestamp = self._entry_timestamp(entry)
                        if timestamp is None or timestamp < cutoff_utc:
                            continue
                        total += 1
                        if size:
                            entries.append(entry)
        return (list(entries) if size else []), total

    def prune_before(self, cutoff: datetime) -> int:
        """Remove entries older than cutoff from the active file and all rotated shards."""
        cutoff_utc = cutoff.astimezone(timezone.utc) if cutoff.tzinfo else cutoff.replace(tzinfo=timezone.utc)
        removed = 0
        with self._lock:
            for path in self._paths_oldest_first():
                kept: list[str] = []
                path_removed = 0
                with path.open("r", encoding="utf-8", errors="replace") as handle:
                    for line in handle:
                        entry = self._parse_entry(line)
                        if entry is None:
                            path_removed += 1
                            continue
                        timestamp = self._entry_timestamp(entry)
                        if timestamp is None or timestamp < cutoff_utc:
                            path_removed += 1
                        else:
                            kept.append(line if line.endswith("\n") else line + "\n")
                if not path_removed:
                    continue
                removed += path_removed
                if not kept and path != self.path:
                    path.unlink(missing_ok=True)
                    continue
                temporary = path.with_name(f"{path.name}.tmp")
                temporary.write_text("".join(kept), encoding="utf-8")
                temporary.replace(path)
        return removed
