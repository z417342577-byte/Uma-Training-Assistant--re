from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Generic, TypeVar

from uma_assistant.domain.enums import RunStatus, TaskSessionStatus
from uma_assistant.domain.models import (
    AlarmSkillPreset,
    AssistantSettings,
    ConfigurationScanSnapshot,
    CurrentConfigurationScan,
    DeviceProfile,
    EndingSkillPreset,
    HallOfFameEntry,
    InheritanceFormationPreset,
    InheritanceFactorPreset,
    MultiRoundTask,
    OwnedCharacterCard,
    OwnedSupportCard,
    RaceDefinition,
    RaceSchedulePreset,
    StaminaItemStock,
    SupportFormationPreset,
    TrainerAbilityAutoPreset,
    utc_now,
)
from uma_assistant.domain.serialization import dataclass_from_dict, to_primitive

from .database import Database


def _json(value) -> str:
    return json.dumps(to_primitive(value), ensure_ascii=False, separators=(",", ":"))


def _iso(value: datetime | None = None) -> str:
    return (value or utc_now()).isoformat()


T = TypeVar("T")


class SettingsRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def get(self) -> AssistantSettings:
        with self.database.connection() as connection:
            row = connection.execute("SELECT payload FROM assistant_settings WHERE id = 1").fetchone()
        if row is None:
            return AssistantSettings()
        return dataclass_from_dict(AssistantSettings, json.loads(row["payload"]))

    def save(self, settings: AssistantSettings) -> None:
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO assistant_settings(id, startup_backend_id, startup_device_id, payload, updated_at)
                VALUES (1, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    startup_backend_id=excluded.startup_backend_id,
                    startup_device_id=excluded.startup_device_id,
                    payload=excluded.payload,
                    updated_at=excluded.updated_at
                """,
                (settings.startup_backend_id, settings.startup_device_id, _json(settings), _iso()),
            )


class AccountRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def create(
        self,
        display_name: str,
        platform_hint: str = "",
        notes: str = "",
        account_id: str | None = None,
        trainer_id: str = "",
        trainer_name: str = "",
    ) -> str:
        display_name = display_name.strip()
        if not display_name:
            raise ValueError("账号名称不能为空")
        trainer_id = "".join(char for char in trainer_id if char.isdigit())
        trainer_name = trainer_name.strip() or display_name
        if trainer_id:
            existing = self.find_by_trainer_id(trainer_id)
            if existing:
                raise ValueError(f"训练员 ID 已绑定账号：{existing['display_name']}")
        identifier = account_id or f"acc_{uuid.uuid4().hex[:16]}"
        now = _iso()
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO accounts(account_id, display_name, trainer_id, trainer_name, platform_hint, notes, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (identifier, display_name, trainer_id, trainer_name, platform_hint, notes, now, now),
            )
        return identifier

    def list(self) -> list[dict]:
        with self.database.connection() as connection:
            rows = connection.execute("SELECT * FROM accounts ORDER BY display_name COLLATE NOCASE").fetchall()
        return [dict(row) for row in rows]

    def delete(self, account_id: str) -> None:
        with self.database.transaction() as connection:
            connection.execute("DELETE FROM accounts WHERE account_id = ?", (account_id,))

    def find_by_trainer_id(self, trainer_id: str) -> dict | None:
        normalized = "".join(char for char in trainer_id if char.isdigit())
        if not normalized:
            return None
        with self.database.connection() as connection:
            row = connection.execute("SELECT * FROM accounts WHERE trainer_id = ?", (normalized,)).fetchone()
        return dict(row) if row else None

    def find_by_trainer_name(self, trainer_name: str) -> list[dict]:
        normalized = trainer_name.strip()
        if not normalized:
            return []
        with self.database.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM accounts WHERE trainer_name = ? OR display_name = ? ORDER BY created_at",
                (normalized, normalized),
            ).fetchall()
        return [dict(row) for row in rows]

    def bind_trainer_identity(self, account_id: str, trainer_id: str, trainer_name: str) -> None:
        normalized_id = "".join(char for char in trainer_id if char.isdigit())
        normalized_name = trainer_name.strip()
        if not normalized_id or not normalized_name:
            raise ValueError("训练员 ID 和昵称不能为空")
        existing = self.find_by_trainer_id(normalized_id)
        if existing and existing["account_id"] != account_id:
            raise ValueError(f"训练员 ID 已绑定账号：{existing['display_name']}")
        with self.database.transaction() as connection:
            connection.execute(
                "UPDATE accounts SET trainer_id = ?, trainer_name = ?, updated_at = ? WHERE account_id = ?",
                (normalized_id, normalized_name, _iso(), account_id),
            )


class DeviceProfileRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def save(self, profile: DeviceProfile) -> None:
        now = _iso()
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO device_profiles(device_id, backend_id, display_name, payload, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    backend_id=excluded.backend_id, display_name=excluded.display_name,
                    payload=excluded.payload, updated_at=excluded.updated_at
                """,
                (profile.device_id, profile.backend_id, profile.display_name, _json(profile), now, now),
            )

    def get(self, device_id: str) -> DeviceProfile | None:
        with self.database.connection() as connection:
            row = connection.execute("SELECT payload FROM device_profiles WHERE device_id = ?", (device_id,)).fetchone()
        return dataclass_from_dict(DeviceProfile, json.loads(row["payload"])) if row else None

    def list(self) -> list[DeviceProfile]:
        with self.database.connection() as connection:
            rows = connection.execute("SELECT payload FROM device_profiles ORDER BY display_name").fetchall()
        return [dataclass_from_dict(DeviceProfile, json.loads(row["payload"])) for row in rows]


class TaskRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def save(self, task: MultiRoundTask) -> None:
        task.updated_at = utc_now()
        payload = _json(task)
        now = _iso()
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO tasks(task_id, account_id, name, task_version, payload, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    account_id=excluded.account_id, name=excluded.name,
                    task_version=excluded.task_version, payload=excluded.payload,
                    updated_at=excluded.updated_at
                """,
                (task.task_id, task.account_id, task.name, task.task_version, payload, _iso(task.created_at), now),
            )

    def get(self, task_id: str) -> MultiRoundTask | None:
        with self.database.connection() as connection:
            row = connection.execute("SELECT payload FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        return dataclass_from_dict(MultiRoundTask, json.loads(row["payload"])) if row else None

    def list(self, account_id: str | None = None) -> list[MultiRoundTask]:
        with self.database.connection() as connection:
            if account_id:
                rows = connection.execute("SELECT payload FROM tasks WHERE account_id = ? ORDER BY updated_at DESC", (account_id,)).fetchall()
            else:
                rows = connection.execute("SELECT payload FROM tasks ORDER BY updated_at DESC").fetchall()
        return [dataclass_from_dict(MultiRoundTask, json.loads(row["payload"])) for row in rows]

    def delete(self, task_id: str) -> None:
        with self.database.transaction() as connection:
            # Older databases keep runs without ON DELETE CASCADE. Remove every
            # task-owned row in dependency order so deleting a saved task also
            # works after it has produced session/run history.
            connection.execute("DELETE FROM stamina_usage WHERE task_id = ?", (task_id,))
            connection.execute("DELETE FROM task_sessions WHERE task_id = ?", (task_id,))
            connection.execute("DELETE FROM runs WHERE task_id = ?", (task_id,))
            connection.execute("DELETE FROM tasks WHERE task_id = ?", (task_id,))

    def bind_account(self, task_id: str, account_id: str) -> None:
        task = self.get(task_id)
        if task is None:
            raise KeyError(task_id)
        task.account_id = account_id
        self.save(task)


class StaminaInventoryRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def upsert(self, item: StaminaItemStock) -> None:
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO stamina_items(account_id, item_id, display_name, quantity, icon_fingerprint, effect, expires_at, last_checked_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id, item_id) DO UPDATE SET
                    display_name=excluded.display_name, quantity=excluded.quantity,
                    icon_fingerprint=excluded.icon_fingerprint, effect=excluded.effect,
                    expires_at=excluded.expires_at, last_checked_at=excluded.last_checked_at
                """,
                (
                    item.account_id,
                    item.item_id,
                    item.display_name,
                    item.quantity,
                    item.icon_fingerprint,
                    item.effect,
                    item.expires_at.isoformat() if item.expires_at else None,
                    _iso(item.last_checked_at),
                ),
            )

    def list(self, account_id: str) -> list[StaminaItemStock]:
        with self.database.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM stamina_items WHERE account_id = ? ORDER BY display_name",
                (account_id,),
            ).fetchall()
        items: list[StaminaItemStock] = []
        for row in rows:
            expires = datetime.fromisoformat(row["expires_at"]) if row["expires_at"] else None
            items.append(
                StaminaItemStock(
                    account_id=row["account_id"],
                    item_id=row["item_id"],
                    display_name=row["display_name"],
                    quantity=row["quantity"],
                    icon_fingerprint=row["icon_fingerprint"],
                    effect=row["effect"],
                    expires_at=expires,
                    last_checked_at=datetime.fromisoformat(row["last_checked_at"]),
                )
            )
        return items


class RunRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def create_pending(
        self,
        task: MultiRoundTask,
        round_number: int,
        payload: dict,
        run_id: str | None = None,
        *,
        account_id: str | None = None,
    ) -> str:
        """Create one pending run using the account confirmed for this session.

        The runtime ``account_id`` takes precedence over the task's optional
        legacy binding and is never written back to ``tasks.account_id``.
        """

        runtime_account_id = str(account_id or task.account_id or "").strip()
        if not runtime_account_id:
            raise ValueError("创建本轮 pending run 前必须确认当前登录账号")
        identifier = run_id or f"run_{uuid.uuid4().hex}"
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO runs(run_id, task_id, account_id, round_number, status, payload, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    identifier,
                    task.task_id,
                    runtime_account_id,
                    round_number,
                    RunStatus.PENDING.value,
                    _json(payload),
                    _iso(),
                ),
            )
        return identifier

    def commit(self, run_id: str, result_payload: dict) -> bool:
        with self.database.transaction() as connection:
            row = connection.execute("SELECT status FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                raise KeyError(run_id)
            if row["status"] == RunStatus.COMMITTED.value:
                return False
            if row["status"] == RunStatus.ABORTED.value:
                return False
            cursor = connection.execute(
                """
                UPDATE runs
                SET status = ?, result_payload = ?, committed_at = ?
                WHERE run_id = ? AND status = ?
                """,
                (
                    RunStatus.COMMITTED.value,
                    _json(result_payload),
                    _iso(),
                    run_id,
                    RunStatus.PENDING.value,
                ),
            )
            return cursor.rowcount > 0

    def abort(self, run_id: str, reason: str) -> None:
        with self.database.transaction() as connection:
            connection.execute(
                "UPDATE runs SET status = ?, result_payload = ? WHERE run_id = ? AND status = ?",
                (RunStatus.ABORTED.value, _json({"reason": reason}), run_id, RunStatus.PENDING.value),
            )

    def get(self, run_id: str) -> dict | None:
        with self.database.connection() as connection:
            row = connection.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["payload"] = json.loads(result["payload"])
        result["result_payload"] = json.loads(result["result_payload"]) if result["result_payload"] else None
        return result

    def pending(self, task_id: str | None = None) -> list[dict]:
        sql = "SELECT run_id FROM runs WHERE status = ?"
        parameters: list[Any] = [RunStatus.PENDING.value]
        if task_id:
            sql += " AND task_id = ?"
            parameters.append(task_id)
        sql += " ORDER BY created_at"
        with self.database.connection() as connection:
            rows = connection.execute(sql, parameters).fetchall()
        return [self.get(row["run_id"]) for row in rows if row]

    def recoverable_count(self) -> int:
        """Count pending runs that belong to a currently paused session."""

        with self.database.connection() as connection:
            row = connection.execute(
                """
                SELECT COUNT(DISTINCT r.run_id) AS count
                FROM runs AS r
                JOIN task_sessions AS s ON s.run_id = r.run_id
                WHERE r.status = ? AND s.status = ?
                """,
                (RunStatus.PENDING.value, TaskSessionStatus.PAUSED.value),
            ).fetchone()
        return int(row["count"] if row is not None else 0)

    def latest(self) -> dict | None:
        with self.database.connection() as connection:
            row = connection.execute("SELECT run_id FROM runs ORDER BY created_at DESC LIMIT 1").fetchone()
        return self.get(row["run_id"]) if row else None


_UNSET = object()


class TaskSessionRepository:
    """Persist coarse task phases and round pointers across process restarts."""

    VALID_STATUSES = {item.value for item in TaskSessionStatus}

    def __init__(self, database: Database) -> None:
        self.database = database

    @classmethod
    def _status_value(cls, status: TaskSessionStatus | str) -> str:
        value = status.value if isinstance(status, TaskSessionStatus) else str(status or "")
        if value not in cls.VALID_STATUSES:
            raise ValueError(f"不支持的任务会话状态：{value}")
        return value

    def create(
        self,
        task_id: str,
        *,
        account_id: str | None = None,
        status: TaskSessionStatus | str = TaskSessionStatus.RUNNING,
        phase: str = "startup",
        round_number: int = 0,
        run_id: str | None = None,
        payload: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> str:
        identifier = session_id or f"session_{uuid.uuid4().hex}"
        status_value = self._status_value(status)
        now = _iso()
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO task_sessions(
                    session_id, task_id, account_id, status, phase, round_number,
                    run_id, payload, created_at, updated_at, finished_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    identifier,
                    task_id,
                    account_id or None,
                    status_value,
                    str(phase or "startup"),
                    max(0, int(round_number)),
                    run_id or None,
                    _json(payload or {}),
                    now,
                    now,
                    now if status_value in {"completed", "stopped", "failed"} else None,
                ),
            )
        return identifier

    def save(
        self,
        session_id: str,
        *,
        account_id: Any = _UNSET,
        status: TaskSessionStatus | str = _UNSET,
        phase: str = _UNSET,
        round_number: int = _UNSET,
        run_id: Any = _UNSET,
        payload: dict[str, Any] = _UNSET,
    ) -> None:
        assignments: list[str] = []
        values: list[Any] = []
        if account_id is not _UNSET:
            assignments.append("account_id = ?")
            values.append(account_id or None)
        status_value: str | None = None
        if status is not _UNSET:
            status_value = self._status_value(status)
            assignments.append("status = ?")
            values.append(status_value)
            assignments.append("finished_at = ?")
            values.append(_iso() if status_value in {"completed", "stopped", "failed"} else None)
        if phase is not _UNSET:
            assignments.append("phase = ?")
            values.append(str(phase))
        if round_number is not _UNSET:
            assignments.append("round_number = ?")
            values.append(max(0, int(round_number)))
        if run_id is not _UNSET:
            assignments.append("run_id = ?")
            values.append(run_id or None)
        if payload is not _UNSET:
            assignments.append("payload = ?")
            values.append(_json(payload))
        if not assignments:
            return
        assignments.append("updated_at = ?")
        values.append(_iso())
        values.append(session_id)
        with self.database.transaction() as connection:
            if status_value in {
                TaskSessionStatus.RUNNING.value,
                TaskSessionStatus.PAUSED.value,
            }:
                current = connection.execute(
                    "SELECT status FROM task_sessions WHERE session_id = ?",
                    (session_id,),
                ).fetchone()
                if current is not None and current["status"] in {
                    TaskSessionStatus.COMPLETED.value,
                    TaskSessionStatus.STOPPED.value,
                    TaskSessionStatus.FAILED.value,
                }:
                    return
            cursor = connection.execute(
                f"UPDATE task_sessions SET {', '.join(assignments)} WHERE session_id = ?",
                values,
            )
            if cursor.rowcount == 0:
                raise KeyError(session_id)

    def _decode(self, row: Any) -> dict[str, Any] | None:
        if row is None:
            return None
        result = dict(row)
        result["payload"] = json.loads(result["payload"] or "{}")
        return result

    def get(self, session_id: str) -> dict[str, Any] | None:
        with self.database.connection() as connection:
            row = connection.execute(
                "SELECT * FROM task_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        return self._decode(row)

    def list(
        self,
        task_id: str | None = None,
        *,
        status: TaskSessionStatus | str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        if task_id:
            clauses.append("task_id = ?")
            parameters.append(task_id)
        if status is not None:
            clauses.append("status = ?")
            parameters.append(self._status_value(status))
        sql = "SELECT * FROM task_sessions"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY updated_at DESC, created_at DESC"
        with self.database.connection() as connection:
            rows = connection.execute(sql, parameters).fetchall()
        return [self._decode(row) for row in rows if row is not None]

    def latest_open(self, task_id: str) -> dict[str, Any] | None:
        with self.database.connection() as connection:
            row = connection.execute(
                """
                SELECT * FROM task_sessions
                WHERE task_id = ? AND status IN ('running', 'paused')
                ORDER BY updated_at DESC, created_at DESC
                LIMIT 1
                """,
                (task_id,),
            ).fetchone()
        return self._decode(row)


class StaminaUsageRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def used_counts(self, task_id: str, round_number: int) -> tuple[int, int]:
        with self.database.connection() as connection:
            round_row = connection.execute(
                "SELECT COALESCE(SUM(quantity), 0) AS total FROM stamina_usage WHERE task_id = ? AND round_number = ? AND status = 'verified'",
                (task_id, round_number),
            ).fetchone()
            batch_row = connection.execute(
                "SELECT COALESCE(SUM(quantity), 0) AS total FROM stamina_usage WHERE task_id = ? AND status = 'verified'",
                (task_id,),
            ).fetchone()
        return int(round_row["total"]), int(batch_row["total"])

    def begin(self, run_id: str, task: MultiRoundTask, round_number: int, item_id: str, quantity: int, stamina_before: int | None) -> int:
        with self.database.transaction() as connection:
            cursor = connection.execute(
                """
                INSERT INTO stamina_usage(run_id, task_id, account_id, round_number, item_id, quantity, stamina_before, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (run_id, task.task_id, task.account_id, round_number, item_id, quantity, stamina_before, _iso()),
            )
            return int(cursor.lastrowid)

    def verify(self, usage_id: int, *, stamina_after: int, quantity_after: int) -> None:
        with self.database.transaction() as connection:
            row = connection.execute("SELECT * FROM stamina_usage WHERE usage_id = ?", (usage_id,)).fetchone()
            if row is None:
                raise KeyError(usage_id)
            if row["status"] == "verified":
                return
            current = connection.execute(
                "SELECT quantity FROM stamina_items WHERE account_id = ? AND item_id = ?",
                (row["account_id"], row["item_id"]),
            ).fetchone()
            if current is None or int(current["quantity"]) < row["quantity"]:
                raise ValueError("道具库存不足，无法完成验证")
            expected_after = int(current["quantity"]) - int(row["quantity"])
            if quantity_after != expected_after:
                raise ValueError("验证后的库存数量与实际消耗不一致")
            connection.execute(
                "UPDATE stamina_items SET quantity = ?, last_checked_at = ? WHERE account_id = ? AND item_id = ?",
                (quantity_after, _iso(), row["account_id"], row["item_id"]),
            )
            connection.execute(
                "UPDATE stamina_usage SET stamina_after = ?, status = 'verified', verified_at = ? WHERE usage_id = ?",
                (stamina_after, _iso(), usage_id),
            )

    def fail(self, usage_id: int, reason: str) -> None:
        with self.database.transaction() as connection:
            connection.execute(
                "UPDATE stamina_usage SET status = 'failed', reason = ?, verified_at = ? WHERE usage_id = ? AND status = 'pending'",
                (reason, _iso(), usage_id),
            )

    def pending(self, run_id: str | None = None) -> list[dict]:
        sql = "SELECT * FROM stamina_usage WHERE status = 'pending'"
        parameters: tuple = ()
        if run_id:
            sql += " AND run_id = ?"
            parameters = (run_id,)
        sql += " ORDER BY created_at"
        with self.database.connection() as connection:
            rows = connection.execute(sql, parameters).fetchall()
        return [dict(row) for row in rows]


class AccountLibraryRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def upsert_character(self, item: OwnedCharacterCard) -> None:
        item.updated_at = utc_now()
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO account_characters(account_id, item_id, display_name, rarity, variant, limit_break, fingerprint, payload, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id, item_id) DO UPDATE SET
                    display_name=excluded.display_name, rarity=excluded.rarity, variant=excluded.variant,
                    limit_break=excluded.limit_break, fingerprint=excluded.fingerprint,
                    payload=excluded.payload, updated_at=excluded.updated_at
                """,
                (
                    item.account_id,
                    item.item_id,
                    item.display_name,
                    item.rarity,
                    item.variant,
                    item.limit_break,
                    item.fingerprint,
                    _json(item),
                    _iso(item.updated_at),
                ),
            )

    def list_characters(self, account_id: str) -> list[OwnedCharacterCard]:
        with self.database.connection() as connection:
            rows = connection.execute(
                "SELECT payload FROM account_characters WHERE account_id = ? ORDER BY display_name COLLATE NOCASE",
                (account_id,),
            ).fetchall()
        return [dataclass_from_dict(OwnedCharacterCard, json.loads(row["payload"])) for row in rows]

    def delete_character(self, account_id: str, item_id: str) -> None:
        with self.database.transaction() as connection:
            connection.execute("DELETE FROM account_characters WHERE account_id = ? AND item_id = ?", (account_id, item_id))

    def clear_characters(self, account_id: str) -> int:
        with self.database.transaction() as connection:
            cursor = connection.execute(
                "DELETE FROM account_characters WHERE account_id = ?",
                (account_id,),
            )
            return int(cursor.rowcount)

    def upsert_support_card(self, item: OwnedSupportCard) -> None:
        item.updated_at = utc_now()
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO account_support_cards(account_id, card_id, display_name, rarity, card_type, level, limit_break, fingerprint, payload, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id, card_id) DO UPDATE SET
                    display_name=excluded.display_name, rarity=excluded.rarity, card_type=excluded.card_type,
                    level=excluded.level, limit_break=excluded.limit_break, fingerprint=excluded.fingerprint,
                    payload=excluded.payload, updated_at=excluded.updated_at
                """,
                (
                    item.account_id,
                    item.card_id,
                    item.display_name,
                    item.rarity,
                    item.card_type,
                    item.level,
                    item.limit_break,
                    item.fingerprint,
                    _json(item),
                    _iso(item.updated_at),
                ),
            )

    def list_support_cards(self, account_id: str) -> list[OwnedSupportCard]:
        with self.database.connection() as connection:
            rows = connection.execute(
                "SELECT payload FROM account_support_cards WHERE account_id = ? ORDER BY rarity DESC, display_name COLLATE NOCASE",
                (account_id,),
            ).fetchall()
        return [dataclass_from_dict(OwnedSupportCard, json.loads(row["payload"])) for row in rows]

    def delete_support_card(self, account_id: str, card_id: str) -> None:
        with self.database.transaction() as connection:
            connection.execute("DELETE FROM account_support_cards WHERE account_id = ? AND card_id = ?", (account_id, card_id))

    def upsert_hall_of_fame(self, item: HallOfFameEntry) -> None:
        item.recorded_at = utc_now()
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO account_hall_of_fame(account_id, entry_id, display_name, variant, rank, rating, scenario, fingerprint, payload, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id, entry_id) DO UPDATE SET
                    display_name=excluded.display_name, variant=excluded.variant, rank=excluded.rank,
                    rating=excluded.rating, scenario=excluded.scenario, fingerprint=excluded.fingerprint,
                    payload=excluded.payload, updated_at=excluded.updated_at
                """,
                (
                    item.account_id,
                    item.entry_id,
                    item.display_name,
                    item.variant,
                    item.rank,
                    item.rating,
                    item.scenario,
                    item.fingerprint,
                    _json(item),
                    _iso(item.recorded_at),
                ),
            )

    def list_hall_of_fame(self, account_id: str) -> list[HallOfFameEntry]:
        with self.database.connection() as connection:
            rows = connection.execute(
                "SELECT payload FROM account_hall_of_fame WHERE account_id = ? ORDER BY rating DESC, display_name COLLATE NOCASE",
                (account_id,),
            ).fetchall()
        return [dataclass_from_dict(HallOfFameEntry, json.loads(row["payload"])) for row in rows]

    def delete_hall_of_fame(self, account_id: str, entry_id: str) -> None:
        with self.database.transaction() as connection:
            connection.execute("DELETE FROM account_hall_of_fame WHERE account_id = ? AND entry_id = ?", (account_id, entry_id))


class RaceRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    @staticmethod
    def _definition_values(race: RaceDefinition) -> tuple[Any, ...]:
        return (
            race.race_id,
            race.display_name,
            race.grade,
            race.venue,
            race.surface,
            race.distance,
            race.direction,
            race.fan_count,
            _json(race),
            _iso(),
        )

    @staticmethod
    def _upsert_definition_statement() -> str:
        return """
            INSERT INTO race_definitions(race_id, display_name, grade, venue, surface, distance, direction, fan_count, payload, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(race_id) DO UPDATE SET
                display_name=excluded.display_name, grade=excluded.grade, venue=excluded.venue,
                surface=excluded.surface, distance=excluded.distance, direction=excluded.direction,
                fan_count=excluded.fan_count, payload=excluded.payload, updated_at=excluded.updated_at
        """

    def upsert_definition(self, race: RaceDefinition) -> None:
        with self.database.transaction() as connection:
            connection.execute(self._upsert_definition_statement(), self._definition_values(race))

    def upsert_definitions(self, races: list[RaceDefinition]) -> int:
        if not races:
            return 0
        statement = self._upsert_definition_statement()
        with self.database.transaction() as connection:
            connection.executemany(statement, [self._definition_values(race) for race in races])
        return len(races)

    def list_definitions(self) -> list[RaceDefinition]:
        with self.database.connection() as connection:
            rows = connection.execute("SELECT payload FROM race_definitions ORDER BY display_name COLLATE NOCASE").fetchall()
        return [dataclass_from_dict(RaceDefinition, json.loads(row["payload"])) for row in rows]

    def delete_definition(self, race_id: str) -> None:
        with self.database.transaction() as connection:
            connection.execute("DELETE FROM race_definitions WHERE race_id = ?", (race_id,))

    def save_schedule(self, preset: RaceSchedulePreset) -> None:
        preset.updated_at = utc_now()
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO race_schedule_presets(preset_id, name, game_binding_slot, payload, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(preset_id) DO UPDATE SET
                    name=excluded.name, game_binding_slot=excluded.game_binding_slot,
                    payload=excluded.payload, updated_at=excluded.updated_at
                """,
                (preset.preset_id, preset.name, preset.game_binding_slot, _json(preset), _iso(preset.updated_at)),
            )

    def get_schedule(self, preset_id: str) -> RaceSchedulePreset | None:
        with self.database.connection() as connection:
            row = connection.execute("SELECT payload FROM race_schedule_presets WHERE preset_id = ?", (preset_id,)).fetchone()
        return dataclass_from_dict(RaceSchedulePreset, json.loads(row["payload"])) if row else None

    def list_schedules(self) -> list[RaceSchedulePreset]:
        with self.database.connection() as connection:
            rows = connection.execute("SELECT payload FROM race_schedule_presets ORDER BY name COLLATE NOCASE").fetchall()
        return [dataclass_from_dict(RaceSchedulePreset, json.loads(row["payload"])) for row in rows]

    def delete_schedule(self, preset_id: str) -> None:
        with self.database.transaction() as connection:
            connection.execute("DELETE FROM race_schedule_presets WHERE preset_id = ?", (preset_id,))


class FormationRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def save_support(self, preset: SupportFormationPreset) -> None:
        preset.updated_at = utc_now()
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO support_formations(preset_id, account_id, name, payload, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(preset_id) DO UPDATE SET
                    account_id=excluded.account_id, name=excluded.name,
                    payload=excluded.payload, updated_at=excluded.updated_at
                """,
                (preset.preset_id, preset.account_id, preset.name, _json(preset), _iso(preset.updated_at)),
            )

    def list_support(self, account_id: str | None = None) -> list[SupportFormationPreset]:
        with self.database.connection() as connection:
            if account_id:
                rows = connection.execute("SELECT payload FROM support_formations WHERE account_id = ? ORDER BY name COLLATE NOCASE", (account_id,)).fetchall()
            else:
                rows = connection.execute("SELECT payload FROM support_formations ORDER BY name COLLATE NOCASE").fetchall()
        return [dataclass_from_dict(SupportFormationPreset, json.loads(row["payload"])) for row in rows]

    def delete_support(self, preset_id: str) -> None:
        with self.database.transaction() as connection:
            connection.execute("DELETE FROM support_formations WHERE preset_id = ?", (preset_id,))

    def save_inheritance(self, preset: InheritanceFormationPreset) -> None:
        preset.updated_at = utc_now()
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO inheritance_formations(preset_id, account_id, name, payload, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(preset_id) DO UPDATE SET
                    account_id=excluded.account_id, name=excluded.name,
                    payload=excluded.payload, updated_at=excluded.updated_at
                """,
                (preset.preset_id, preset.account_id, preset.name, _json(preset), _iso(preset.updated_at)),
            )

    def list_inheritance(self, account_id: str | None = None) -> list[InheritanceFormationPreset]:
        with self.database.connection() as connection:
            if account_id:
                rows = connection.execute("SELECT payload FROM inheritance_formations WHERE account_id = ? ORDER BY name COLLATE NOCASE", (account_id,)).fetchall()
            else:
                rows = connection.execute("SELECT payload FROM inheritance_formations ORDER BY name COLLATE NOCASE").fetchall()
        return [dataclass_from_dict(InheritanceFormationPreset, json.loads(row["payload"])) for row in rows]

    def delete_inheritance(self, preset_id: str) -> None:
        with self.database.transaction() as connection:
            connection.execute("DELETE FROM inheritance_formations WHERE preset_id = ?", (preset_id,))


class ConfigurationScanRepository:
    """Persist the most recent support/inheritance snapshot for each account."""

    def __init__(self, database: Database) -> None:
        self.database = database

    def save(self, scan: CurrentConfigurationScan) -> None:
        if not scan.account_id:
            raise ValueError("当前配置扫描缺少 account_id")
        scan.scanned_at = utc_now()
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO current_configuration_scans(account_id, scenario_id, payload, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(account_id) DO UPDATE SET
                    scenario_id=excluded.scenario_id,
                    payload=excluded.payload,
                    updated_at=excluded.updated_at
                """,
                (scan.account_id, scan.scenario_id, _json(scan), _iso(scan.scanned_at)),
            )

    def get(self, account_id: str) -> CurrentConfigurationScan | None:
        with self.database.connection() as connection:
            row = connection.execute(
                "SELECT payload FROM current_configuration_scans WHERE account_id = ?",
                (account_id,),
            ).fetchone()
        if row is None:
            return None
        return dataclass_from_dict(CurrentConfigurationScan, json.loads(row["payload"]))

    def list_all(self) -> list[CurrentConfigurationScan]:
        with self.database.connection() as connection:
            rows = connection.execute(
                "SELECT payload FROM current_configuration_scans ORDER BY updated_at DESC"
            ).fetchall()
        return [
            dataclass_from_dict(CurrentConfigurationScan, json.loads(row["payload"]))
            for row in rows
        ]


class ConfigurationScanSnapshotRepository:
    """Persist immutable scan history plus user-curated effective white factors."""

    def __init__(self, database: Database) -> None:
        self.database = database

    def save(self, snapshot: ConfigurationScanSnapshot) -> None:
        if not snapshot.snapshot_id or not snapshot.account_id or not snapshot.name.strip():
            raise ValueError("配置扫描快照缺少必要字段")
        snapshot.updated_at = utc_now()
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO configuration_scan_snapshots(
                    snapshot_id, account_id, name, scenario_id, payload, scanned_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(snapshot_id) DO UPDATE SET
                    name=excluded.name,
                    scenario_id=excluded.scenario_id,
                    payload=excluded.payload,
                    scanned_at=excluded.scanned_at,
                    updated_at=excluded.updated_at
                """,
                (
                    snapshot.snapshot_id,
                    snapshot.account_id,
                    snapshot.name.strip(),
                    snapshot.scenario_id,
                    _json(snapshot),
                    _iso(snapshot.scanned_at),
                    _iso(snapshot.updated_at),
                ),
            )

    def get(self, snapshot_id: str) -> ConfigurationScanSnapshot | None:
        with self.database.connection() as connection:
            row = connection.execute(
                "SELECT payload FROM configuration_scan_snapshots WHERE snapshot_id = ?",
                (snapshot_id,),
            ).fetchone()
        if row is None:
            return None
        return dataclass_from_dict(ConfigurationScanSnapshot, json.loads(row["payload"]))

    def list(self, account_id: str | None = None) -> list[ConfigurationScanSnapshot]:
        with self.database.connection() as connection:
            if account_id:
                rows = connection.execute(
                    """
                    SELECT payload FROM configuration_scan_snapshots
                    WHERE account_id = ? ORDER BY scanned_at DESC, snapshot_id DESC
                    """,
                    (account_id,),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT payload FROM configuration_scan_snapshots
                    ORDER BY scanned_at DESC, snapshot_id DESC
                    """
                ).fetchall()
        return [
            dataclass_from_dict(ConfigurationScanSnapshot, json.loads(row["payload"]))
            for row in rows
        ]

    def delete(self, snapshot_id: str) -> None:
        with self.database.transaction() as connection:
            connection.execute(
                "DELETE FROM configuration_scan_snapshots WHERE snapshot_id = ?",
                (snapshot_id,),
            )


class TrainerAbilityPresetRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def save(self, preset: TrainerAbilityAutoPreset) -> None:
        preset.updated_at = utc_now()
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO trainer_ability_presets(preset_id, account_id, name, payload, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(preset_id) DO UPDATE SET
                    account_id=excluded.account_id, name=excluded.name,
                    payload=excluded.payload, updated_at=excluded.updated_at
                """,
                (preset.preset_id, preset.account_id, preset.name, _json(preset), _iso(preset.updated_at)),
            )

    def list(self, account_id: str | None = None) -> list[TrainerAbilityAutoPreset]:
        with self.database.connection() as connection:
            if account_id:
                rows = connection.execute(
                    "SELECT payload FROM trainer_ability_presets WHERE account_id = ? ORDER BY name COLLATE NOCASE",
                    (account_id,),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT payload FROM trainer_ability_presets ORDER BY name COLLATE NOCASE"
                ).fetchall()
        return [dataclass_from_dict(TrainerAbilityAutoPreset, json.loads(row["payload"])) for row in rows]

    def get(self, preset_id: str) -> TrainerAbilityAutoPreset | None:
        with self.database.connection() as connection:
            row = connection.execute(
                "SELECT payload FROM trainer_ability_presets WHERE preset_id = ?", (preset_id,)
            ).fetchone()
        return dataclass_from_dict(TrainerAbilityAutoPreset, json.loads(row["payload"])) if row else None

    def delete(self, preset_id: str) -> None:
        with self.database.transaction() as connection:
            connection.execute("DELETE FROM trainer_ability_presets WHERE preset_id = ?", (preset_id,))


class AccountPresetRepository(Generic[T]):
    """Shared account-scoped payload repository for structured task presets."""

    ALLOWED_TABLES = {
        "alarm_skill_presets",
        "ending_skill_presets",
        "inheritance_factor_presets",
    }

    def __init__(self, database: Database, table: str, model: type[T]) -> None:
        if table not in self.ALLOWED_TABLES:
            raise ValueError(f"不支持的预设数据表：{table}")
        self.database = database
        self.table = table
        self.model = model

    def save(self, preset: T) -> None:
        if not getattr(preset, "account_id", ""):
            raise ValueError("账号预设缺少 account_id")
        if not str(getattr(preset, "name", "")).strip():
            raise ValueError("账号预设名称不能为空")
        if hasattr(preset, "updated_at"):
            setattr(preset, "updated_at", utc_now())
        with self.database.transaction() as connection:
            connection.execute(
                f"""
                INSERT INTO {self.table}(preset_id, account_id, name, payload, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(preset_id) DO UPDATE SET
                    account_id=excluded.account_id, name=excluded.name,
                    payload=excluded.payload, updated_at=excluded.updated_at
                """,
                (
                    preset.preset_id,
                    preset.account_id,
                    preset.name,
                    _json(preset),
                    _iso(preset.updated_at),
                ),
            )

    def list(self, account_id: str | None = None) -> list[T]:
        with self.database.connection() as connection:
            if account_id:
                rows = connection.execute(
                    f"SELECT payload FROM {self.table} WHERE account_id = ? ORDER BY name COLLATE NOCASE",
                    (account_id,),
                ).fetchall()
            else:
                rows = connection.execute(
                    f"SELECT payload FROM {self.table} ORDER BY name COLLATE NOCASE"
                ).fetchall()
        return [dataclass_from_dict(self.model, json.loads(row["payload"])) for row in rows]

    def get(self, preset_id: str) -> T | None:
        with self.database.connection() as connection:
            row = connection.execute(
                f"SELECT payload FROM {self.table} WHERE preset_id = ?",
                (preset_id,),
            ).fetchone()
        return dataclass_from_dict(self.model, json.loads(row["payload"])) if row else None

    def delete(self, preset_id: str) -> None:
        with self.database.transaction() as connection:
            connection.execute(f"DELETE FROM {self.table} WHERE preset_id = ?", (preset_id,))


class LlmUsageRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def record(
        self,
        *,
        provider: str,
        model: str,
        purpose: str,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
        success: bool = True,
        error: str = "",
        metadata: dict | None = None,
    ) -> int:
        prompt_tokens = max(0, int(prompt_tokens))
        completion_tokens = max(0, int(completion_tokens))
        total_tokens = max(0, int(total_tokens or prompt_tokens + completion_tokens))
        with self.database.transaction() as connection:
            cursor = connection.execute(
                """
                INSERT INTO llm_usage(timestamp, provider, model, purpose, prompt_tokens, completion_tokens, total_tokens, success, error, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (_iso(), provider, model, purpose, prompt_tokens, completion_tokens, total_tokens, int(success), error, _json(metadata or {})),
            )
            return int(cursor.lastrowid)

    def summary(self, now: datetime | None = None) -> dict:
        now = now or utc_now()
        today = now.date().isoformat()
        month = now.strftime("%Y-%m")
        with self.database.connection() as connection:
            today_row = connection.execute(
                "SELECT COUNT(*) AS calls, COALESCE(SUM(total_tokens),0) AS tokens FROM llm_usage WHERE substr(timestamp,1,10) = ?",
                (today,),
            ).fetchone()
            month_row = connection.execute(
                "SELECT COUNT(*) AS calls, COALESCE(SUM(total_tokens),0) AS tokens FROM llm_usage WHERE substr(timestamp,1,7) = ?",
                (month,),
            ).fetchone()
            model_rows = connection.execute(
                """
                SELECT provider, model, COUNT(*) AS calls, COALESCE(SUM(total_tokens),0) AS tokens
                FROM llm_usage WHERE substr(timestamp,1,7) = ?
                GROUP BY provider, model ORDER BY tokens DESC, calls DESC
                """,
                (month,),
            ).fetchall()
            recent_rows = connection.execute(
                "SELECT * FROM llm_usage ORDER BY usage_id DESC LIMIT 200"
            ).fetchall()
        return {
            "today": {"calls": int(today_row["calls"]), "tokens": int(today_row["tokens"])},
            "month": {"calls": int(month_row["calls"]), "tokens": int(month_row["tokens"])},
            "by_model": [dict(row) for row in model_rows],
            "recent": [dict(row) for row in recent_rows],
        }
