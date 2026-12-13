from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from aletheia.domain.evidence import ClaimKind, EvidenceRecord, VerificationStatus
from aletheia.infrastructure.migrations import (
    MIGRATIONS,
    Migration,
    MigrationIntegrityError,
    SchemaVersionError,
    _apply_migration,
    _ensure_migration_history,
    _record_legacy_v1,
    _verify_history,
    apply_schema_migrations,
)
from aletheia.infrastructure.sqlite import MigrationBackupError, SQLiteEvidenceRepository


class MigrationTests(unittest.TestCase):
    @staticmethod
    def make_record() -> EvidenceRecord:
        return EvidenceRecord(
            claim_id="migration.claim",
            statement="A preserved evidence event",
            kind=ClaimKind.DEFINITION,
            status=VerificationStatus.OPEN,
            producer="migration-test",
            occurred_at=datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc),
        )

    @staticmethod
    def create_legacy_v1(
        database: str | Path,
        *,
        with_table: bool = True,
        with_triggers: bool = True,
        correct_columns: bool = True,
        include_unique_key: bool = True,
        valid_trigger_definitions: bool = True,
        record: EvidenceRecord | None = None,
    ) -> None:
        connection = sqlite3.connect(database)
        try:
            if with_table:
                if correct_columns:
                    unique_constraint = "UNIQUE" if include_unique_key else ""
                    connection.execute(
                        f"""CREATE TABLE evidence_events (
                            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                            idempotency_key TEXT NOT NULL {unique_constraint} CHECK(length(trim(idempotency_key)) > 0),
                            record_hash TEXT NOT NULL CHECK(length(record_hash) = 64),
                            canonical_json TEXT NOT NULL
                        )"""
                    )
                else:
                    connection.execute("CREATE TABLE evidence_events (id INTEGER PRIMARY KEY)")
                if with_triggers and correct_columns:
                    connection.execute(
                        """CREATE TRIGGER evidence_events_no_update BEFORE UPDATE ON evidence_events
                           BEGIN SELECT RAISE(ABORT, 'evidence ledger is append-only'); END"""
                        if valid_trigger_definitions else "CREATE TRIGGER evidence_events_no_update BEFORE UPDATE ON evidence_events BEGIN SELECT 1; END"
                    )
                    connection.execute(
                        """CREATE TRIGGER evidence_events_no_delete BEFORE DELETE ON evidence_events
                           BEGIN SELECT RAISE(ABORT, 'evidence ledger is append-only'); END"""
                        if valid_trigger_definitions else "CREATE TRIGGER evidence_events_no_delete BEFORE DELETE ON evidence_events BEGIN SELECT 1; END"
                    )
                if record is not None and correct_columns:
                    connection.execute(
                        "INSERT INTO evidence_events(idempotency_key, record_hash, canonical_json) VALUES (?, ?, ?)",
                        ("legacy-key", record.content_hash, record.canonical_json()),
                    )
            connection.execute("PRAGMA user_version = 1")
            connection.commit()
        finally:
            connection.close()

    def test_fresh_database_runs_all_migrations_and_verifies_checksums(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "fresh.sqlite3"
            with SQLiteEvidenceRepository(database):
                pass
            connection = sqlite3.connect(database)
            connection.row_factory = sqlite3.Row
            try:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 3)
                rows = connection.execute(
                    "SELECT version, migration_id, checksum, applied_at FROM schema_migrations ORDER BY version"
                ).fetchall()
                self.assertEqual(len(rows), len(MIGRATIONS))
                self.assertEqual([row["checksum"] for row in rows], [m.checksum for m in MIGRATIONS])
                self.assertTrue(all(row["applied_at"].endswith("Z") for row in rows))
                index = connection.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type='index' AND name='evidence_events_hash_idx'"
                ).fetchone()
                self.assertIsNotNone(index)
            finally:
                connection.close()

    def test_legacy_v1_database_is_upgraded_without_losing_records(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "legacy.sqlite3"
            record = self.make_record()
            self.create_legacy_v1(database, record=record)
            with SQLiteEvidenceRepository(database) as upgraded:
                self.assertEqual(upgraded.list_records(), (record,))
            connection = sqlite3.connect(database)
            try:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 3)
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0], 3)
            finally:
                connection.close()

    def test_current_database_open_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "current.sqlite3"
            with SQLiteEvidenceRepository(database):
                pass
            with SQLiteEvidenceRepository(database):
                pass
            connection = sqlite3.connect(database)
            try:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 3)
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0], 3)
            finally:
                connection.close()

    def test_future_and_negative_schema_versions_are_rejected(self) -> None:
        for version in (-1, 4):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as directory:
                database = Path(directory) / "unsupported.sqlite3"
                connection = sqlite3.connect(database)
                connection.execute(f"PRAGMA user_version = {version}")
                connection.close()
                with self.assertRaises(SchemaVersionError):
                    SQLiteEvidenceRepository(database)

    def test_versioned_database_without_history_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "missing-history.sqlite3"
            connection = sqlite3.connect(database)
            connection.execute("PRAGMA user_version = 3")
            connection.close()
            with self.assertRaisesRegex(MigrationIntegrityError, "schema_migrations table is missing"):
                SQLiteEvidenceRepository(database)

    def test_legacy_schema_without_table_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "missing-events.sqlite3"
            self.create_legacy_v1(database, with_table=False)
            with self.assertRaisesRegex(MigrationIntegrityError, "missing evidence_events"):
                SQLiteEvidenceRepository(database)

    def test_legacy_schema_with_wrong_columns_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "wrong-columns.sqlite3"
            self.create_legacy_v1(database, correct_columns=False)
            with self.assertRaisesRegex(MigrationIntegrityError, "columns do not match"):
                SQLiteEvidenceRepository(database)

    def test_legacy_schema_with_invalid_column_constraints_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "invalid-column-constraints.sqlite3"
            connection = sqlite3.connect(database)
            connection.execute(
                """CREATE TABLE evidence_events (
                    sequence INTEGER NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    record_hash TEXT NOT NULL,
                    canonical_json TEXT
                )"""
            )
            connection.execute("CREATE TRIGGER evidence_events_no_update BEFORE UPDATE ON evidence_events BEGIN SELECT RAISE(ABORT, 'append-only'); END")
            connection.execute("CREATE TRIGGER evidence_events_no_delete BEFORE DELETE ON evidence_events BEGIN SELECT RAISE(ABORT, 'append-only'); END")
            connection.execute("PRAGMA user_version = 1")
            connection.close()
            with self.assertRaisesRegex(MigrationIntegrityError, "constraints do not match"):
                SQLiteEvidenceRepository(database)

    def test_legacy_schema_without_unique_idempotency_constraint_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "missing-unique.sqlite3"
            self.create_legacy_v1(database, include_unique_key=False)
            connection = sqlite3.connect(database)
            connection.execute("CREATE INDEX evidence_events_record_hash_non_unique ON evidence_events(record_hash)")
            connection.execute("CREATE UNIQUE INDEX evidence_events_unique_record_hash ON evidence_events(record_hash)")
            connection.commit()
            connection.close()
            with self.assertRaisesRegex(MigrationIntegrityError, "uniqueness constraint is missing"):
                SQLiteEvidenceRepository(database)

    def test_legacy_schema_with_forged_trigger_definitions_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "invalid-triggers.sqlite3"
            self.create_legacy_v1(database, valid_trigger_definitions=False)
            with self.assertRaisesRegex(MigrationIntegrityError, "missing or invalid"):
                SQLiteEvidenceRepository(database)

    def test_missing_migration_history_guards_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "missing-history-trigger.sqlite3"
            with SQLiteEvidenceRepository(database):
                pass
            connection = sqlite3.connect(database)
            try:
                connection.execute("DROP TRIGGER schema_migrations_no_delete")
                connection.commit()
            finally:
                connection.close()
            with self.assertRaisesRegex(MigrationIntegrityError, "append-only triggers are missing"):
                SQLiteEvidenceRepository(database)

    def test_legacy_schema_without_append_only_triggers_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "missing-triggers.sqlite3"
            self.create_legacy_v1(database, with_triggers=False)
            with self.assertRaisesRegex(MigrationIntegrityError, "triggers are missing"):
                SQLiteEvidenceRepository(database)

    def test_migration_history_is_append_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "history.sqlite3"
            with SQLiteEvidenceRepository(database):
                pass
            connection = sqlite3.connect(database)
            try:
                with self.assertRaisesRegex(sqlite3.IntegrityError, "migration history is append-only"):
                    connection.execute("UPDATE schema_migrations SET checksum = '0' WHERE version = 1")
                with self.assertRaisesRegex(sqlite3.IntegrityError, "migration history is append-only"):
                    connection.execute("DELETE FROM schema_migrations WHERE version = 1")
            finally:
                connection.close()

    def test_changed_migration_checksum_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "changed-checksum.sqlite3"
            with SQLiteEvidenceRepository(database):
                pass
            connection = sqlite3.connect(database)
            try:
                connection.execute("DROP TRIGGER schema_migrations_no_update")
                connection.execute("DROP TRIGGER schema_migrations_no_delete")
                connection.execute("UPDATE schema_migrations SET checksum = ? WHERE version = 1", ("0" * 64,))
                connection.execute("CREATE TRIGGER schema_migrations_no_update BEFORE UPDATE ON schema_migrations BEGIN SELECT RAISE(ABORT, 'migration history is append-only'); END")
                connection.execute("CREATE TRIGGER schema_migrations_no_delete BEFORE DELETE ON schema_migrations BEGIN SELECT RAISE(ABORT, 'migration history is append-only'); END")
                connection.commit()
            finally:
                connection.close()
            with self.assertRaisesRegex(MigrationIntegrityError, "checksum or identity"):
                SQLiteEvidenceRepository(database)

    def test_missing_migration_history_row_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "missing-row.sqlite3"
            with SQLiteEvidenceRepository(database):
                pass
            connection = sqlite3.connect(database)
            try:
                connection.execute("DROP TRIGGER schema_migrations_no_update")
                connection.execute("DROP TRIGGER schema_migrations_no_delete")
                connection.execute("DELETE FROM schema_migrations WHERE version = 1")
                connection.execute("CREATE TRIGGER schema_migrations_no_update BEFORE UPDATE ON schema_migrations BEGIN SELECT RAISE(ABORT, 'migration history is append-only'); END")
                connection.execute("CREATE TRIGGER schema_migrations_no_delete BEFORE DELETE ON schema_migrations BEGIN SELECT RAISE(ABORT, 'migration history is append-only'); END")
                connection.commit()
            finally:
                connection.close()
            with self.assertRaisesRegex(MigrationIntegrityError, "history length"):
                SQLiteEvidenceRepository(database)

    def test_version_zero_with_conflicting_metadata_view_rolls_back(self) -> None:
        connection = sqlite3.connect(":memory:")
        connection.execute("CREATE VIEW schema_migrations AS SELECT 1 AS version")
        with self.assertRaises(sqlite3.OperationalError):
            apply_schema_migrations(connection)
        self.assertFalse(connection.in_transaction)
        self.assertEqual(
            connection.execute("SELECT type FROM sqlite_schema WHERE name='schema_migrations'").fetchone()[0],
            "view",
        )
        connection.close()

    def test_migration_statement_failure_rolls_back_all_statements(self) -> None:
        connection = sqlite3.connect(":memory:")
        connection.execute("CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY)")
        migration = Migration(1, "test_broken_migration", ("CREATE TABLE transient_table (id INTEGER)", "NOT SQL"))
        with self.assertRaises(sqlite3.OperationalError):
            _apply_migration(connection, migration)
        self.assertFalse(connection.in_transaction)
        self.assertIsNone(
            connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='transient_table'"
            ).fetchone()
        )
        self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 0)
        connection.close()

    def test_migration_checksum_is_deterministic(self) -> None:
        migration = Migration(10, "stable", ("CREATE TABLE a(id INTEGER)", "CREATE INDEX i ON a(id)"))
        self.assertEqual(migration.checksum, migration.checksum)
        self.assertNotEqual(
            migration.checksum,
            Migration(10, "stable", ("CREATE TABLE a(id INTEGER)",)).checksum,
        )

    def test_legacy_sequence_gap_is_rejected_during_chain_backfill(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "legacy-gap.sqlite3"
            first, second = self.make_record(), self.make_record()
            self.create_legacy_v1(database, record=first)
            connection = sqlite3.connect(database)
            try:
                connection.execute(
                    "INSERT INTO evidence_events(idempotency_key, record_hash, canonical_json) VALUES (?, ?, ?)",
                    ("legacy-key-2", second.content_hash, second.canonical_json()),
                )
                connection.execute("DROP TRIGGER evidence_events_no_delete")
                connection.execute("DELETE FROM evidence_events WHERE sequence = 1")
                connection.execute(
                    "CREATE TRIGGER evidence_events_no_delete BEFORE DELETE ON evidence_events "
                    "BEGIN SELECT RAISE(ABORT, 'evidence ledger is append-only'); END"
                )
                connection.commit()
            finally:
                connection.close()
            with self.assertRaisesRegex(MigrationIntegrityError, "sequence is not contiguous"):
                SQLiteEvidenceRepository(database)

    def test_v3_chain_record_must_match_base_event_row(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "detached-chain.sqlite3"
            with SQLiteEvidenceRepository(database) as repository:
                repository.append(self.make_record(), "linked-event")
            connection = sqlite3.connect(database)
            try:
                connection.execute("DROP TRIGGER evidence_events_no_update")
                connection.execute(
                    "UPDATE evidence_events SET record_hash = ? WHERE sequence = 1", ("f" * 64,)
                )
                connection.commit()
            finally:
                connection.close()
            with self.assertRaisesRegex(MigrationIntegrityError, "does not match its base event"):
                SQLiteEvidenceRepository(database)

    def test_v3_database_with_missing_chain_event_row_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "missing-chain-row.sqlite3"
            with SQLiteEvidenceRepository(database) as repository:
                repository.append(self.make_record(), "missing-chain-row")
            connection = sqlite3.connect(database)
            try:
                connection.execute("DROP TRIGGER evidence_event_chain_no_delete")
                connection.execute("DELETE FROM evidence_event_chain WHERE sequence = 1")
                connection.execute(
                    "CREATE TRIGGER evidence_event_chain_no_delete BEFORE DELETE ON evidence_event_chain "
                    "BEGIN SELECT RAISE(ABORT, 'evidence event chain is append-only'); END"
                )
                connection.commit()
            finally:
                connection.close()
            with self.assertRaisesRegex(MigrationIntegrityError, "chain length"):
                SQLiteEvidenceRepository(database)

    def test_v3_chain_orphaned_sequence_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "orphaned-sequence.sqlite3"
            with SQLiteEvidenceRepository(database) as repository:
                repository.append(self.make_record(), "orphaned-sequence")
            connection = sqlite3.connect(database)
            try:
                connection.execute("DROP TRIGGER evidence_event_chain_no_update")
                connection.execute("UPDATE evidence_event_chain SET sequence = 2 WHERE sequence = 1")
                connection.execute(
                    "CREATE TRIGGER evidence_event_chain_no_update BEFORE UPDATE ON evidence_event_chain "
                    "BEGIN SELECT RAISE(ABORT, 'evidence event chain is append-only'); END"
                )
                connection.commit()
            finally:
                connection.close()
            with self.assertRaisesRegex(MigrationIntegrityError, "orphaned entry"):
                SQLiteEvidenceRepository(database)

    def test_v3_database_without_event_chain_table_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "missing-chain-table.sqlite3"
            with SQLiteEvidenceRepository(database):
                pass
            connection = sqlite3.connect(database)
            try:
                connection.execute("DROP TABLE evidence_event_chain")
                connection.commit()
            finally:
                connection.close()
            with self.assertRaisesRegex(MigrationIntegrityError, "hash chain table is missing"):
                SQLiteEvidenceRepository(database)

    def test_v3_database_without_valid_chain_guards_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "missing-chain-guards.sqlite3"
            with SQLiteEvidenceRepository(database):
                pass
            connection = sqlite3.connect(database)
            try:
                connection.execute("DROP TRIGGER evidence_event_chain_no_update")
                connection.commit()
            finally:
                connection.close()
            with self.assertRaisesRegex(MigrationIntegrityError, "append-only triggers are missing"):
                SQLiteEvidenceRepository(database)

    def test_verify_history_rejects_missing_table(self) -> None:
        connection = sqlite3.connect(":memory:")
        with self.assertRaisesRegex(MigrationIntegrityError, "table is missing"):
            _verify_history(connection, 0)
        connection.close()

    def test_exception_cleanup_handles_sqlite_automatic_rollback(self) -> None:
        class AutoRollbackConnection:
            def __init__(self, wrapped: sqlite3.Connection, failing_prefix: str) -> None:
                self.wrapped = wrapped
                self.failing_prefix = failing_prefix

            @property
            def in_transaction(self) -> bool:
                return self.wrapped.in_transaction

            def execute(self, statement: str, parameters=()):
                if statement.startswith(self.failing_prefix):
                    if self.wrapped.in_transaction:
                        self.wrapped.execute("ROLLBACK")
                    raise sqlite3.OperationalError("simulated automatic rollback")
                return self.wrapped.execute(statement, parameters)

        history_connection = sqlite3.connect(":memory:")
        with self.assertRaisesRegex(sqlite3.OperationalError, "automatic rollback"):
            _ensure_migration_history(
                AutoRollbackConnection(history_connection, "CREATE TABLE IF NOT EXISTS schema_migrations")
            )  # type: ignore[arg-type]
        self.assertFalse(history_connection.in_transaction)
        history_connection.close()

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "legacy-auto-rollback.sqlite3"
            self.create_legacy_v1(database)
            connection = sqlite3.connect(database)
            _ensure_migration_history(connection)
            with self.assertRaisesRegex(sqlite3.OperationalError, "automatic rollback"):
                _record_legacy_v1(
                    AutoRollbackConnection(connection, "INSERT INTO schema_migrations")
                )  # type: ignore[arg-type]
            self.assertFalse(connection.in_transaction)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0], 0)
            connection.close()

        migration_connection = sqlite3.connect(":memory:")
        migration_connection.execute("CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY)")
        migration = Migration(1, "automatic_rollback", ("CREATE TABLE never_created(id INTEGER)",))
        with self.assertRaisesRegex(sqlite3.OperationalError, "automatic rollback"):
            _apply_migration(
                AutoRollbackConnection(migration_connection, "CREATE TABLE never_created"),
                migration,
            )  # type: ignore[arg-type]
        self.assertFalse(migration_connection.in_transaction)
        self.assertIsNone(
            migration_connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='never_created'"
            ).fetchone()
        )
        migration_connection.close()

    def test_legacy_history_insert_failure_rolls_back(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "legacy-insert-fail.sqlite3"
            self.create_legacy_v1(database)
            raw_connection = sqlite3.connect(database)

            class FailingConnection:
                def __init__(self, wrapped: sqlite3.Connection) -> None:
                    self.wrapped = wrapped

                @property
                def in_transaction(self) -> bool:
                    return self.wrapped.in_transaction

                def execute(self, statement: str, parameters=()):
                    if statement.startswith("INSERT INTO schema_migrations"):
                        raise sqlite3.OperationalError("simulated migration history write failure")
                    return self.wrapped.execute(statement, parameters)

            _ensure_migration_history(raw_connection)
            wrapped = FailingConnection(raw_connection)
            with self.assertRaisesRegex(sqlite3.OperationalError, "simulated"):
                _record_legacy_v1(wrapped)  # type: ignore[arg-type]
            self.assertFalse(raw_connection.in_transaction)
            self.assertEqual(raw_connection.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0], 0)
            raw_connection.close()


    def test_legacy_upgrade_creates_a_verified_pre_migration_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "legacy.sqlite3"
            backup_dir = root / "operator-backups"
            record = self.make_record()
            self.create_legacy_v1(database, record=record)
            with SQLiteEvidenceRepository(database, migration_backup_dir=backup_dir) as repository:
                self.assertEqual(repository.schema_version, 3)
                backup = repository.pre_migration_backup_path
                self.assertIsNotNone(backup)
                self.assertEqual(backup.parent, backup_dir)
                self.assertTrue(backup.is_file())

            connection = sqlite3.connect(backup)
            try:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
                self.assertEqual(
                    connection.execute("SELECT COUNT(*) FROM evidence_events").fetchone()[0], 1
                )
                self.assertIsNone(
                    connection.execute(
                        "SELECT 1 FROM sqlite_schema WHERE name='schema_migrations'"
                    ).fetchone()
                )
            finally:
                connection.close()

    def test_fresh_database_does_not_create_unnecessary_migration_backup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with SQLiteEvidenceRepository(root / "fresh.sqlite3") as repository:
                self.assertEqual(repository.schema_version, 3)
                self.assertIsNone(repository.pre_migration_backup_path)
            self.assertFalse((root / ".aletheia-backups").exists())

    def test_current_schema_reopen_does_not_create_migration_backup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "current.sqlite3"
            with SQLiteEvidenceRepository(database):
                pass
            with SQLiteEvidenceRepository(database) as reopened:
                self.assertEqual(reopened.schema_version, 3)
                self.assertIsNone(reopened.pre_migration_backup_path)
            self.assertFalse((root / ".aletheia-backups").exists())

    def test_backup_failure_prevents_any_schema_migration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "legacy.sqlite3"
            self.create_legacy_v1(database, record=self.make_record())
            with patch(
                "aletheia.infrastructure.migrations.create_pre_migration_backup",
                side_effect=MigrationBackupError("simulated backup device failure"),
            ):
                with self.assertRaisesRegex(MigrationBackupError, "simulated"):
                    SQLiteEvidenceRepository(database)
            connection = sqlite3.connect(database)
            try:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
                self.assertIsNone(
                    connection.execute(
                        "SELECT 1 FROM sqlite_schema WHERE name='schema_migrations'"
                    ).fetchone()
                )
            finally:
                connection.close()

    def test_failed_upgrade_keeps_recoverable_snapshot_at_original_schema_version(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "legacy-with-conflict.sqlite3"
            record = self.make_record()
            self.create_legacy_v1(database, record=record)
            connection = sqlite3.connect(database)
            try:
                connection.execute("CREATE TABLE evidence_event_chain (unexpected_column TEXT)")
                connection.commit()
            finally:
                connection.close()

            with self.assertRaises(sqlite3.OperationalError):
                SQLiteEvidenceRepository(database)
            backups = list((root / ".aletheia-backups").glob("*.sqlite3"))
            self.assertEqual(len(backups), 1)
            restored = root / "recovered-v1.sqlite3"
            SQLiteEvidenceRepository.restore_snapshot_from_backup(backups[0], restored)
            connection = sqlite3.connect(restored)
            try:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
                self.assertEqual(
                    connection.execute("SELECT canonical_json FROM evidence_events").fetchone()[0],
                    record.canonical_json(),
                )
                self.assertIsNone(
                    connection.execute(
                        "SELECT 1 FROM sqlite_schema WHERE name='schema_migrations'"
                    ).fetchone()
                )
            finally:
                connection.close()

    def test_snapshot_restore_refuses_overwrite_and_invalid_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backup = root / "not-sqlite.sqlite3"
            backup.write_text("not a database", encoding="utf-8")
            existing = root / "existing.sqlite3"
            existing.write_bytes(b"keep")
            with self.assertRaises(FileExistsError):
                SQLiteEvidenceRepository.restore_snapshot_from_backup(backup, existing)
            with self.assertRaises(sqlite3.DatabaseError):
                SQLiteEvidenceRepository.restore_snapshot_from_backup(
                    backup, root / "must-not-exist.sqlite3"
                )
            self.assertFalse((root / "must-not-exist.sqlite3").exists())
            self.assertEqual(existing.read_bytes(), b"keep")

    def test_operator_recovery_cli_restores_exact_legacy_version(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "legacy.sqlite3"
            record = self.make_record()
            self.create_legacy_v1(source, record=record)
            with SQLiteEvidenceRepository(source) as upgraded:
                self.assertEqual(upgraded.schema_version, 3)
                self.assertEqual(upgraded.list_records(), (record,))
                backup = upgraded.pre_migration_backup_path
                self.assertIsNotNone(backup)

            manifest = json.loads(
                Path(f"{backup}.manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(manifest["source_schema_version"], 1)
            self.assertEqual(manifest["target_schema_version"], 3)
            self.assertEqual(
                [item["version"] for item in manifest["pending_migrations"]],
                [2, 3],
            )

            destination = root / "operator-restored.sqlite3"
            project_root = Path(__file__).resolve().parents[1]
            completed = subprocess.run(
                [
                    sys.executable,
                    str(project_root / "scripts" / "recover_database.py"),
                    "--backup", str(backup),
                    "--destination", str(destination),
                ],
                cwd=project_root,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            result = json.loads(completed.stdout)
            self.assertEqual(result["status"], "restored")
            self.assertEqual(result["destination"], str(destination))
            self.assertEqual(result["schema_version"], 1)
            self.assertEqual(result["integrity_check"], "ok")
            self.assertFalse(result["migration_applied"])

            connection = sqlite3.connect(destination)
            try:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
                self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(
                    connection.execute(
                        "SELECT idempotency_key, record_hash, canonical_json "
                        "FROM evidence_events"
                    ).fetchone(),
                    ("legacy-key", record.content_hash, record.canonical_json()),
                )
                self.assertIsNone(
                    connection.execute(
                        "SELECT 1 FROM sqlite_schema WHERE name='schema_migrations'"
                    ).fetchone()
                )
                self.assertIsNone(
                    connection.execute(
                        "SELECT 1 FROM sqlite_schema WHERE name='evidence_event_chain'"
                    ).fetchone()
                )
            finally:
                connection.close()

if __name__ == "__main__":
    unittest.main()
