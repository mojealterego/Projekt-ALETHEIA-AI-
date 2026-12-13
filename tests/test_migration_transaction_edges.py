from __future__ import annotations

import sqlite3
import unittest

from aletheia.infrastructure.migrations import (
    Migration,
    MigrationIntegrityError,
    SchemaVersionError,
    _apply_migration,
    _ensure_migration_history,
    _record_legacy_v1,
    apply_schema_migrations,
)


class _VersionRaceConnection(sqlite3.Connection):
    switch_to: int | None = None

    def execute(self, sql, parameters=(), /):
        result = super().execute(sql, parameters)
        if sql == "BEGIN IMMEDIATE" and self.switch_to is not None:
            super().execute(f"PRAGMA user_version = {self.switch_to}")
        return result


class MigrationTransactionEdgeTests(unittest.TestCase):
    @staticmethod
    def connect_race() -> _VersionRaceConnection:
        connection = sqlite3.connect(":memory:", factory=_VersionRaceConnection)
        connection.row_factory = sqlite3.Row
        return connection

    def test_apply_schema_migrations_rejects_invalid_connection_and_callback(self) -> None:
        with self.assertRaisesRegex(TypeError, "sqlite3.Connection"):
            apply_schema_migrations(object())  # type: ignore[arg-type]
        connection = sqlite3.connect(":memory:")
        try:
            with self.assertRaisesRegex(TypeError, "backup_callback"):
                apply_schema_migrations(connection, backup_callback="not-callable")  # type: ignore[arg-type]
        finally:
            connection.close()

    def test_ensure_history_rolls_back_when_existing_object_is_a_view(self) -> None:
        connection = sqlite3.connect(":memory:")
        try:
            connection.execute("CREATE VIEW schema_migrations AS SELECT 1 AS version")
            with self.assertRaises(sqlite3.OperationalError):
                _ensure_migration_history(connection)
            self.assertFalse(connection.in_transaction)
            self.assertEqual(
                connection.execute(
                    "SELECT type FROM sqlite_schema WHERE name='schema_migrations'"
                ).fetchone()[0],
                "view",
            )
        finally:
            connection.close()

    def test_record_legacy_v1_commits_verified_history_row(self) -> None:
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        try:
            connection.execute(
                """CREATE TABLE evidence_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    idempotency_key TEXT NOT NULL UNIQUE CHECK(length(trim(idempotency_key)) > 0),
                    record_hash TEXT NOT NULL CHECK(length(record_hash) = 64),
                    canonical_json TEXT NOT NULL
                )"""
            )
            connection.execute(
                """CREATE TRIGGER evidence_events_no_update BEFORE UPDATE ON evidence_events
                   BEGIN SELECT RAISE(ABORT, 'evidence ledger is append-only'); END"""
            )
            connection.execute(
                """CREATE TRIGGER evidence_events_no_delete BEFORE DELETE ON evidence_events
                   BEGIN SELECT RAISE(ABORT, 'evidence ledger is append-only'); END"""
            )
            connection.execute("PRAGMA user_version = 1")
            _ensure_migration_history(connection)
            _record_legacy_v1(connection)
            self.assertFalse(connection.in_transaction)
            self.assertEqual(
                connection.execute("SELECT version FROM schema_migrations").fetchone()[0],
                1,
            )
        finally:
            connection.close()

    def test_apply_migration_commits_all_statements_and_version(self) -> None:
        connection = sqlite3.connect(":memory:")
        try:
            connection.execute(
                "CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY, migration_id TEXT, "
                "checksum TEXT, applied_at TEXT)"
            )
            migration = Migration(1, "edge-success", ("CREATE TABLE edge_table(value TEXT)",))
            _apply_migration(connection, migration)
            self.assertFalse(connection.in_transaction)
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertIsNotNone(
                connection.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='edge_table'"
                ).fetchone()
            )
            self.assertEqual(
                connection.execute("SELECT migration_id FROM schema_migrations").fetchone()[0],
                "edge-success",
            )
        finally:
            connection.close()

    def test_version_change_to_latest_after_begin_is_revalidated_and_committed(self) -> None:
        connection = self.connect_race()
        try:
            self.assertEqual(apply_schema_migrations(connection), 3)
            connection.execute("PRAGMA user_version = 2")
            connection.switch_to = 3
            result = apply_schema_migrations(connection)
            self.assertEqual(result, 3)
            self.assertFalse(connection.in_transaction)
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 3)
        finally:
            connection.close()

    def test_version_change_to_unsupported_schema_after_begin_rolls_back(self) -> None:
        connection = self.connect_race()
        try:
            self.assertEqual(apply_schema_migrations(connection), 3)
            connection.execute("PRAGMA user_version = 2")
            connection.switch_to = 4
            with self.assertRaises(SchemaVersionError):
                apply_schema_migrations(connection)
            self.assertFalse(connection.in_transaction)
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 2)
        finally:
            connection.close()

    def test_existing_v2_migration_history_skips_legacy_history_creation(self) -> None:
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        try:
            self.assertEqual(apply_schema_migrations(connection), 3)
            connection.execute("DROP TABLE evidence_event_chain")
            connection.execute("DROP TRIGGER schema_migrations_no_update")
            connection.execute("DROP TRIGGER schema_migrations_no_delete")
            connection.execute("DELETE FROM schema_migrations WHERE version = 3")
            connection.execute(
                "CREATE TRIGGER schema_migrations_no_update BEFORE UPDATE ON schema_migrations "
                "BEGIN SELECT RAISE(ABORT, 'migration history is append-only'); END"
            )
            connection.execute(
                "CREATE TRIGGER schema_migrations_no_delete BEFORE DELETE ON schema_migrations "
                "BEGIN SELECT RAISE(ABORT, 'migration history is append-only'); END"
            )
            connection.execute("PRAGMA user_version = 2")
            connection.commit()
            self.assertEqual(apply_schema_migrations(connection), 3)
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 3)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0], 3)
        finally:
            connection.close()

    def test_version_two_without_migration_history_fails_closed(self) -> None:
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        try:
            self.assertEqual(apply_schema_migrations(connection), 3)
            connection.execute("DROP TABLE schema_migrations")
            connection.execute("PRAGMA user_version = 2")
            with self.assertRaisesRegex(MigrationIntegrityError, "history is missing"):
                apply_schema_migrations(connection)
            self.assertFalse(connection.in_transaction)
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 2)
        finally:
            connection.close()

    def test_schema_runner_does_not_issue_second_rollback_after_sqlite_auto_rollback(self) -> None:
        class AutoRollbackConnection(sqlite3.Connection):
            def execute(self, sql, parameters=(), /):
                if sql == "CREATE INDEX IF NOT EXISTS evidence_events_hash_idx ON evidence_events(record_hash)":
                    if self.in_transaction:
                        super().execute("ROLLBACK")
                    raise sqlite3.OperationalError("simulated automatic rollback")
                return super().execute(sql, parameters)

        connection = sqlite3.connect(":memory:", factory=AutoRollbackConnection)
        try:
            with self.assertRaisesRegex(sqlite3.OperationalError, "automatic rollback"):
                apply_schema_migrations(connection)
            self.assertFalse(connection.in_transaction)
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 0)
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main()
