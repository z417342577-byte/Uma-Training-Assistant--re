from __future__ import annotations

import shutil
import sqlite3
import unittest
import uuid
from pathlib import Path

from uma_assistant.data.database import Database
from uma_assistant.domain.models import MultiRoundTask
from uma_assistant.runtime.paths import AppPaths
from uma_assistant.service import AppService


class AccountIdentificationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path.cwd() / ".tmp_tests" / uuid.uuid4().hex
        self.root.mkdir(parents=True)
        self.service = AppService(AppPaths(self.root), bundled_catalog_path=self.root / "missing.json")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_task_can_be_saved_without_account_and_bound_after_identification(self) -> None:
        task = MultiRoundTask(task_id="task_unbound", name="育成任务", account_id=None)
        self.service.save_task(task)
        loaded = self.service.tasks.get("task_unbound")
        self.assertIsNone(loaded.account_id)
        result, bound = self.service.identify_and_bind_task(
            "task_unbound",
            "123 456 789",
            "测试训练员",
        )
        self.assertEqual(result.status, "created")
        self.assertEqual(result.trainer_id, "123456789")
        self.assertEqual(result.display_name, "训练员 6789")
        self.assertEqual(bound.account_id, result.account_id)
        account = self.service.accounts.find_by_trainer_id("123456789")
        self.assertEqual(account["trainer_name"], "训练员 6789")

    def test_account_can_be_registered_without_any_task(self) -> None:
        self.assertIsNone(self.service.active_task())
        result = self.service.identify_and_register_account("987654321", "独立账号")
        self.assertEqual(result.status, "created")
        self.assertEqual(result.display_name, "训练员 4321")
        current = self.service.current_account()
        self.assertEqual(current["account_id"], result.account_id)
        self.assertEqual(current["trainer_id"], "987654321")

    def _create_existing_account(
        self,
        trainer_id: str,
        display_name: str,
        trainer_name: str = "",
    ) -> str:
        return self.service.accounts.create(
            display_name,
            account_id=f"trainer_{trainer_id}",
            trainer_id=trainer_id,
            trainer_name=trainer_name or display_name,
        )

    def test_existing_trainer_id_matches_regardless_of_nickname_result(self) -> None:
        account_id = self._create_existing_account(
            "456730148",
            "テストトレーナー",
            "テストトレーナー",
        )

        for observed_name in ("テストトレーナー", "テスト", "完全不同的昵称", ""):
            with self.subTest(observed_name=observed_name):
                result = self.service.identify_account_by_trainer_id(
                    "456 730 148",
                    observed_name,
                )
                self.assertEqual(result.status, "matched")
                self.assertFalse(result.requires_confirmation)
                self.assertEqual(result.account_id, account_id)
                stored = self.service.accounts.find_by_trainer_id("456730148")
                self.assertEqual(stored["trainer_name"], "テストトレーナー")
                self.assertEqual(stored["display_name"], "テストトレーナー")
                self.assertEqual(self.service.current_account()["account_id"], account_id)

    def test_new_account_uses_stable_id_display_name_instead_of_observed_nickname(self) -> None:
        result = self.service.identify_account_by_trainer_id(
            "456-730-148",
            "テストトレーナー",
        )

        self.assertEqual(result.status, "created")
        self.assertEqual(result.display_name, "训练员 0148")
        self.assertEqual(result.trainer_name, "训练员 0148")
        stored = self.service.accounts.find_by_trainer_id("456730148")
        self.assertEqual(stored["display_name"], "训练员 0148")
        self.assertEqual(stored["trainer_name"], "训练员 0148")

    def test_new_account_with_empty_nickname_uses_stable_id_display_name(self) -> None:
        result = self.service.identify_account_by_trainer_id("123456789", "")

        self.assertEqual(result.status, "created")
        self.assertEqual(result.display_name, "训练员 6789")
        self.assertEqual(self.service.current_account()["account_id"], result.account_id)

    def test_stable_id_display_name_conflict_appends_full_trainer_id(self) -> None:
        first = self.service.identify_account_by_trainer_id("123450148", "")
        second = self.service.identify_account_by_trainer_id("678980148", "")

        self.assertEqual(first.display_name, "训练员 0148")
        self.assertEqual(second.display_name, "训练员 0148 (678980148)")
        self.assertNotEqual(first.account_id, second.account_id)

    def test_missing_or_invalid_trainer_id_never_matches_by_nickname(self) -> None:
        legacy_id = self.service.accounts.create("历史账号", trainer_name="相同昵称")

        for invalid_id in ("", "12345", "12345678A"):
            with self.subTest(invalid_id=invalid_id):
                result = self.service.identify_account_by_trainer_id(
                    invalid_id,
                    "相同昵称",
                )
                self.assertEqual(result.status, "paused")
                self.assertIsNone(result.account_id)
                self.assertEqual(self.service.settings().current_account_id, "")
                legacy = next(
                    item
                    for item in self.service.accounts.list()
                    if item["account_id"] == legacy_id
                )
                self.assertEqual(legacy["trainer_id"], "")

    def test_legacy_account_without_trainer_id_is_not_automatically_bound_by_nickname(self) -> None:
        legacy_id = self.service.accounts.create("历史账号", trainer_name="历史昵称")

        result = self.service.identify_account_by_trainer_id("987654321", "历史昵称")

        self.assertEqual(result.status, "created")
        self.assertNotEqual(result.account_id, legacy_id)
        self.assertEqual(result.display_name, "训练员 4321")
        legacy = next(
            item
            for item in self.service.accounts.list()
            if item["account_id"] == legacy_id
        )
        self.assertEqual(legacy["trainer_id"], "")

    def test_same_nickname_with_different_trainer_ids_stays_separate(self) -> None:
        first_id = self._create_existing_account("123456789", "共享昵称账号一", "共享昵称")
        second_id = self._create_existing_account("987654321", "共享昵称账号二", "共享昵称")

        result = self.service.identify_account_by_trainer_id("987654321", "共享昵称")

        self.assertEqual(result.status, "matched")
        self.assertEqual(result.account_id, second_id)
        self.assertNotEqual(result.account_id, first_id)

    def test_manually_confirmed_nickname_is_saved_only_for_new_account(self) -> None:
        created = self.service.identify_account_by_trainer_id(
            "147258369",
            "低置信度 OCR 昵称",
            confirmed_display_name="用户确认昵称",
        )

        self.assertEqual(created.status, "created")
        self.assertEqual(created.display_name, "用户确认昵称")
        stored = self.service.accounts.find_by_trainer_id("147258369")
        self.assertEqual(stored["trainer_name"], "用户确认昵称")

    def test_task_runtime_wrapper_uses_id_only_strategy(self) -> None:
        created = self.service.identify_account("456730148", "テストトレーナー")

        result = self.service.identify_task_runtime_account("456730148", "テスト")

        self.assertEqual(result.status, "matched")
        self.assertFalse(result.requires_confirmation)
        self.assertEqual(result.account_id, created.account_id)
        stored = self.service.accounts.find_by_trainer_id("456730148")
        self.assertEqual(stored["trainer_name"], "训练员 0148")
        self.assertEqual(self.service.current_account()["account_id"], created.account_id)

    def test_old_database_is_migrated_for_nullable_task_account_and_trainer_columns(self) -> None:
        legacy_path = self.root / "legacy.sqlite3"
        connection = sqlite3.connect(legacy_path)
        connection.executescript(
            """
            CREATE TABLE accounts (
                account_id TEXT PRIMARY KEY, display_name TEXT NOT NULL UNIQUE,
                platform_hint TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE tasks (
                task_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, name TEXT NOT NULL,
                task_version INTEGER NOT NULL, payload TEXT NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE CASCADE
            );
            INSERT INTO accounts VALUES ('acc','Old','', '', 'now', 'now');
            INSERT INTO tasks VALUES ('t','acc','Old task',1,'{}','now','now');
            """
        )
        connection.commit()
        connection.close()
        database = Database(legacy_path)
        database.initialize()
        with database.connection() as migrated:
            account_columns = {row["name"] for row in migrated.execute("PRAGMA table_info(accounts)").fetchall()}
            task_column = next(row for row in migrated.execute("PRAGMA table_info(tasks)").fetchall() if row["name"] == "account_id")
            task_count = migrated.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        self.assertIn("trainer_id", account_columns)
        self.assertIn("trainer_name", account_columns)
        self.assertEqual(int(task_column["notnull"]), 0)
        self.assertEqual(task_count, 1)


if __name__ == "__main__":
    unittest.main()
