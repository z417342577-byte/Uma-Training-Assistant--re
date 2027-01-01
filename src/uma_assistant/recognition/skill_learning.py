from __future__ import annotations

import hashlib
import json
import queue
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass(frozen=True, slots=True)
class LearningSample:
    crop_png: bytes
    source_hash: str
    image_width: int
    image_height: int
    page_type: str = "skill_selection"
    candidate_text: str = ""
    refined_text: str = ""
    symbol: str = "none"
    text_confidence: float = 0.0
    symbol_confidence: float = 0.0
    model_version: str = ""
    reason: str = "unresolved"
    quality_flags: tuple[str, ...] = ()


class LearningCollector:
    """Read-only runtime sampler; it never trains or modifies model weights."""

    def __init__(self, root: str | Path, *, max_queue_size: int = 64) -> None:
        self.root = Path(root)
        self.images_dir = self.root / "images"
        self.database_path = self.root / "samples.sqlite3"
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self._initialize_database()
        self._queue: queue.Queue[LearningSample | None] = queue.Queue(
            maxsize=max(1, int(max_queue_size))
        )
        self._condition = threading.Condition()
        self._pending = 0
        self._dropped = 0
        self._stored = 0
        self._closed = False
        self._seen = self._load_seen_ids()
        self._worker = threading.Thread(
            target=self._run,
            name="uma-skill-learning-collector",
            daemon=True,
        )
        self._worker.start()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize_database(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS learning_samples (
                    sample_id TEXT PRIMARY KEY,
                    source_hash TEXT NOT NULL DEFAULT '',
                    image_width INTEGER NOT NULL DEFAULT 0,
                    image_height INTEGER NOT NULL DEFAULT 0,
                    page_type TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    candidate_text TEXT NOT NULL DEFAULT '',
                    refined_text TEXT NOT NULL DEFAULT '',
                    symbol TEXT NOT NULL DEFAULT 'none',
                    text_confidence REAL NOT NULL DEFAULT 0,
                    symbol_confidence REAL NOT NULL DEFAULT 0,
                    model_version TEXT NOT NULL DEFAULT '',
                    quality_flags_json TEXT NOT NULL DEFAULT '[]',
                    image_path TEXT NOT NULL
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_learning_reason ON learning_samples(reason)"
            )

    def _load_seen_ids(self) -> set[str]:
        with self._connect() as connection:
            rows = connection.execute("SELECT sample_id FROM learning_samples").fetchall()
        return {str(row["sample_id"]) for row in rows}

    def enqueue(self, sample: LearningSample) -> bool:
        if self._closed or not sample.crop_png:
            return False
        sample_id = hashlib.sha256(sample.crop_png).hexdigest()
        with self._condition:
            if sample_id in self._seen:
                return False
            self._seen.add(sample_id)
            self._pending += 1
        try:
            self._queue.put_nowait(sample)
            return True
        except queue.Full:
            with self._condition:
                self._seen.discard(sample_id)
                self._pending -= 1
                self._dropped += 1
                self._condition.notify_all()
            return False

    def _store(self, sample: LearningSample) -> None:
        sample_id = hashlib.sha256(sample.crop_png).hexdigest()
        image_path = self.images_dir / f"{sample_id}.png"
        if not image_path.is_file():
            temporary = image_path.with_suffix(f".{threading.get_ident()}.tmp")
            temporary.write_bytes(sample.crop_png)
            temporary.replace(image_path)
        created_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO learning_samples(
                    sample_id, source_hash, image_width, image_height, page_type,
                    created_at, reason, candidate_text, refined_text, symbol,
                    text_confidence, symbol_confidence, model_version,
                    quality_flags_json, image_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sample_id,
                    sample.source_hash,
                    int(sample.image_width),
                    int(sample.image_height),
                    sample.page_type,
                    created_at,
                    sample.reason,
                    sample.candidate_text,
                    sample.refined_text,
                    sample.symbol,
                    float(sample.text_confidence),
                    float(sample.symbol_confidence),
                    sample.model_version,
                    json.dumps(list(sample.quality_flags), ensure_ascii=False),
                    str(image_path.relative_to(self.root)),
                ),
            )
            if cursor.rowcount:
                self._stored += 1

    def _run(self) -> None:
        while True:
            sample = self._queue.get()
            try:
                if sample is None:
                    return
                try:
                    self._store(sample)
                except Exception:
                    # Collection is a best-effort side channel and must never
                    # affect the task runtime.
                    pass
            finally:
                self._queue.task_done()
                if sample is not None:
                    with self._condition:
                        self._pending = max(0, self._pending - 1)
                        self._condition.notify_all()

    def flush(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._condition:
            while self._pending > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    return False
                self._condition.wait(remaining)
            return True

    def stats(self) -> dict[str, int]:
        with self._condition:
            return {
                "pending": self._pending,
                "dropped": self._dropped,
                "stored": self._stored,
                "known": len(self._seen),
            }

    def close(self, *, timeout: float = 5.0) -> None:
        if self._closed:
            return
        self.flush(timeout)
        self._closed = True
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            self._queue.put(None)
        self._worker.join(timeout=max(0.1, float(timeout)))
