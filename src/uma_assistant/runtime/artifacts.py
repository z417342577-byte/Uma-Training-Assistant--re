from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path


SCREENSHOT_CLEANUP_INTERVAL = timedelta(hours=6)
SKILL_LEARNING_CLEANUP_INTERVAL = timedelta(hours=24)
SKILL_LEARNING_MAX_BYTES = 256 * 1024 * 1024


def normalize_cleanup_time(value: datetime | None = None) -> datetime:
    current = value or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc)


def prune_expired_files(
    directory: str | Path,
    *,
    retention_days: int,
    now: datetime | None = None,
) -> int:
    """Delete expired top-level files from one artifact directory."""

    root = Path(directory)
    if not root.is_dir():
        return 0
    current = normalize_cleanup_time(now)
    cutoff = (current - timedelta(days=max(1, int(retention_days)))).timestamp()
    removed = 0
    for item in list(root.iterdir()):
        try:
            if not item.is_file() or item.stat().st_mtime >= cutoff:
                continue
            item.unlink(missing_ok=True)
            removed += 1
        except OSError:
            continue
    return removed


def _cleanup_timestamp(value: object) -> datetime:
    parsed = datetime.fromisoformat(str(value or ""))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _relative_image_path(root: Path, value: object) -> Path | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    candidate = (root / raw).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None
    return candidate


def cleanup_skill_learning_samples(
    root: str | Path,
    *,
    retention_days: int,
    max_total_bytes: int = SKILL_LEARNING_MAX_BYTES,
    now: datetime | None = None,
) -> dict[str, int]:
    """Apply the learning-sample age and size policy without touching screenshots."""

    learning_root = Path(root)
    database_path = learning_root / "samples.sqlite3"
    result = {"images_removed": 0, "records_removed": 0}
    if not database_path.is_file():
        return result

    current = normalize_cleanup_time(now)
    cutoff = current - timedelta(days=max(1, int(retention_days)))
    connection = sqlite3.connect(database_path, timeout=5.0)
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute(
            "SELECT sample_id, created_at, image_path FROM learning_samples"
        ).fetchall()
        retained: list[tuple[datetime, str, Path | None, int]] = []
        removals: dict[str, Path | None] = {}
        for row in rows:
            sample_id = str(row["sample_id"])
            image_path = _relative_image_path(learning_root, row["image_path"])
            try:
                created_at = _cleanup_timestamp(row["created_at"])
            except (TypeError, ValueError):
                created_at = datetime.min.replace(tzinfo=timezone.utc)
            if created_at < cutoff:
                removals[sample_id] = image_path
                continue
            size = 0
            if image_path is not None and image_path.is_file():
                try:
                    size = image_path.stat().st_size
                except OSError:
                    size = 0
            retained.append((created_at, sample_id, image_path, size))

        total_bytes = sum(item[3] for item in retained)
        size_limit = max(0, int(max_total_bytes))
        if total_bytes > size_limit:
            for _created_at, sample_id, image_path, size in sorted(retained):
                if total_bytes <= size_limit:
                    break
                removals[sample_id] = image_path
                total_bytes -= size

        removed_ids: list[str] = []
        for sample_id, image_path in removals.items():
            if image_path is not None and image_path.exists():
                try:
                    image_path.unlink()
                    result["images_removed"] += 1
                except OSError:
                    continue
            removed_ids.append(sample_id)
        if removed_ids:
            with connection:
                connection.executemany(
                    "DELETE FROM learning_samples WHERE sample_id = ?",
                    [(sample_id,) for sample_id in removed_ids],
                )
            result["records_removed"] = len(removed_ids)
        return result
    finally:
        connection.close()
