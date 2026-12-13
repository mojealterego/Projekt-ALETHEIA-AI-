from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import aletheia.infrastructure.sqlite as sqlite_module
from aletheia.infrastructure.migration_backup import (
    InvalidMigrationBackup,
    MigrationBackupError,
    create_pre_migration_backup,
)
from aletheia.infrastructure.migrations import MIGRATIONS, MigrationIntegrityError, SchemaVersionError
from aletheia.infrastructure.sqlite import (
    CorruptLedgerError,
    SQLiteEvidenceRepository,
    _validate_snapshot_database,
    _verified_sqlite_snapshot,
)


class _Cursor:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class _SourceProxy:
    def __init__(self, connection: sqlite3.Connection, *, integrity="ok", version=None, copy_mode=None):
        self.connection = connection
        self.integrity = integrity
        self.version = version
        self.copy_mode = copy_mode

    def execute(self, sql, parameters=()):
        if sql == "PRAGMA integrity_check" and self.integrity != "delegate":
            return _Cursor((self.integrity,))
        if sql == "PRAGMA user_version" and self.version is not None:
            return _Cursor((self.version,))
        return self.connection.execute(sql, parameters)

    def iterdump(self):
        return self.connection.iterdump()

    def backup(self, target):
        self.connection.backup(target)
        if self.copy_mode == "version":
            target.execute("PRAGMA user_version = 2")
        elif self.copy_mode == "schema":
            target.execute("CREATE TABLE extra(value TEXT)")
        elif self.copy_mode == "counts":
            target.execute("DELETE FROM items WHERE id = 1")
        elif self.copy_mode == "logical":
            target.execute("UPDATE items SET value = 'altered' WHERE id = 1")


class _BadIntegrityTarget(sqlite3.Connection):
    def execute(self, sql, parameters=(), /):
        if sql == "PRAGMA integrity_check":
            return _Cursor(("corrupt",))
        return super().execute(sql, parameters)


class SQLiteSnapshotEdgeTests(unittest.TestCase):
    @staticmethod
    def make_source(root: Path, version: int = 1) -> sqlite3.Connection:
        connection = sqlite3.connect(root / "source.sqlite3", isolation_level=None)
        connection.execute("CREATE TABLE items(id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("INSERT INTO items(id, value) VALUES (1, 'source')")
        connection.execute(f"PRAGMA user_version = {version}")
        return connection

    def test_snapshot_rejects_existing_destination(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = self.make_source(root)
            destination = root / "snapshot.sqlite3"
            destination.write_bytes(b"keep")
            try:
                with self.assertRaises(FileExistsError):
                    _verified_sqlite_snapshot(source, destination, 1)
                self.assertEqual(destination.read_bytes(), b"keep")
            finally:
                source.close()

    def test_snapshot_rejects_bad_source_integrity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = self.make_source(root)
            try:
                with self.assertRaisesRegex(MigrationBackupError, "source SQLite database failed"):
                    _verified_sqlite_snapshot(
                        _SourceProxy(source, integrity="corrupt"), root / "out.sqlite3", 1
                    )
            finally:
                source.close()

    def test_snapshot_rejects_source_schema_version_change(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = self.make_source(root)
            try:
                with self.assertRaisesRegex(MigrationBackupError, "source schema version changed"):
                    _verified_sqlite_snapshot(
                        _SourceProxy(source, version=2), root / "out.sqlite3", 1
                    )
            finally:
                source.close()

    def test_snapshot_rejects_bad_integrity_of_copied_database(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = self.make_source(root)
            original_connect = sqlite3.connect

            def connect_bad_target(database, *args, **kwargs):
                kwargs["factory"] = _BadIntegrityTarget
                return original_connect(database, *args, **kwargs)

            try:
                with patch.object(sqlite_module.sqlite3, "connect", side_effect=connect_bad_target):
                    with self.assertRaisesRegex(MigrationBackupError, "snapshot SQLite database failed"):
                        _verified_sqlite_snapshot(source, root / "out.sqlite3", 1)
                self.assertFalse((root / "out.sqlite3").exists())
                self.assertEqual(list(root.glob(".out.sqlite3.*.tmp")), [])
            finally:
                source.close()

    def test_snapshot_rejects_copied_version_schema_counts_and_payload_mismatch(self):
        for mode, expected in (
            ("version", "schema version does not match"),
            ("schema", "schema does not match"),
            ("counts", "table counts do not match"),
            ("logical", "logical contents do not match"),
        ):
            with self.subTest(mode=mode):
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    source = self.make_source(root)
                    try:
                        with self.assertRaisesRegex(MigrationBackupError, expected):
                            _verified_sqlite_snapshot(
                                _SourceProxy(source, copy_mode=mode),
                                root / "out.sqlite3",
                                1,
                            )
                        self.assertFalse((root / "out.sqlite3").exists())
                        self.assertEqual(list(root.glob(".out.sqlite3.*.tmp")), [])
                    finally:
                        source.close()

    def test_snapshot_removes_published_destination_when_directory_fsync_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = self.make_source(root)
            destination = root / "snapshot.sqlite3"
            with patch.object(
                sqlite_module.os,
                "fsync",
                side_effect=[None, OSError("directory fsync failed")],
            ):
                try:
                    with self.assertRaisesRegex(MigrationBackupError, "publish"):
                        _verified_sqlite_snapshot(source, destination, 1)
                finally:
                    source.close()
            self.assertFalse(destination.exists())
            self.assertEqual(list(root.glob(".snapshot.sqlite3.*.tmp")), [])

    def test_validate_snapshot_database_rejects_integrity_version_and_unversioned_schema(self):
        with self.assertRaises(CorruptLedgerError):
            _validate_snapshot_database(
                _SourceProxy(sqlite3.connect(":memory:"), integrity="bad")
            )

        future = sqlite3.connect(":memory:")
        try:
            future.execute("PRAGMA user_version = 4")
            with self.assertRaises(SchemaVersionError):
                _validate_snapshot_database(future)
        finally:
            future.close()

        unversioned = sqlite3.connect(":memory:")
        try:
            unversioned.execute("CREATE TABLE unexpected(value TEXT)")
            with self.assertRaises(MigrationIntegrityError):
                _validate_snapshot_database(unversioned)
        finally:
            unversioned.close()

    @staticmethod
    def make_legacy_v1(path: Path) -> sqlite3.Connection:
        connection = sqlite3.connect(path, isolation_level=None)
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
        return connection

    def test_validate_snapshot_database_accepts_well_formed_legacy_v1(self):
        with tempfile.TemporaryDirectory() as directory:
            connection = self.make_legacy_v1(Path(directory) / "legacy.sqlite3")
            try:
                self.assertEqual(_validate_snapshot_database(connection), 1)
            finally:
                connection.close()

    def test_validate_snapshot_database_accepts_empty_version_zero(self):
        connection = sqlite3.connect(":memory:")
        try:
            self.assertEqual(_validate_snapshot_database(connection), 0)
        finally:
            connection.close()

    def test_repository_rejects_blank_migration_backup_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "migration_backup_dir"):
                SQLiteEvidenceRepository(
                    Path(directory) / "db.sqlite3",
                    migration_backup_dir=" ",
                )

    def test_last_migration_backup_alias_returns_same_snapshot_path(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "legacy.sqlite3"
            connection = self.make_legacy_v1(database)
            connection.close()
            with SQLiteEvidenceRepository(database) as repository:
                self.assertEqual(repository.schema_version, 3)
                self.assertEqual(
                    repository.last_migration_backup,
                    repository.pre_migration_backup_path,
                )

    def test_schema_version_reports_missing_sqlite_result_and_closed_state(self):
        repository = SQLiteEvidenceRepository(":memory:")
        original = repository._connection

        class MissingVersionConnection:
            @staticmethod
            def execute(sql):
                return _Cursor(None)

        repository._connection = MissingVersionConnection()  # type: ignore[assignment]
        try:
            with self.assertRaisesRegex(MigrationIntegrityError, "did not return"):
                _ = repository.schema_version
        finally:
            repository._connection = original
            repository.close()
        with self.assertRaises(Exception):
            _ = repository.schema_version

    def make_pre_migration_backup(self, root: Path) -> Path:
        connection = self.make_legacy_v1(root / "legacy.sqlite3")
        try:
            connection.execute("BEGIN IMMEDIATE")
            backup = create_pre_migration_backup(
                connection,
                3,
                root / "backups",
                pending_migrations=(
                    {"version": 2, "migration_id": "002", "checksum": "2" * 64},
                    {"version": 3, "migration_id": "003", "checksum": "3" * 64},
                ),
            )
            connection.execute("ROLLBACK")
        finally:
            connection.close()
        assert backup is not None
        return backup

    def test_restore_snapshot_validates_arguments_and_missing_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for source, destination in (
                (" ", root / "out.sqlite3"),
                (root / "missing.sqlite3", " "),
            ):
                with self.subTest(source=source, destination=destination), self.assertRaises(ValueError):
                    SQLiteEvidenceRepository.restore_snapshot_from_backup(source, destination)
            same = root / "same.sqlite3"
            same.touch()
            with self.assertRaisesRegex(ValueError, "differ"):
                SQLiteEvidenceRepository.restore_snapshot_from_backup(same, same)
            with self.assertRaises(FileNotFoundError):
                SQLiteEvidenceRepository.restore_snapshot_from_backup(
                    root / "missing.sqlite3", root / "destination.sqlite3"
                )

    def test_restore_snapshot_manifest_errors_are_preserved_or_wrapped(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backup = self.make_pre_migration_backup(root)
            destination = root / "restore.sqlite3"
            with patch.object(
                sqlite_module,
                "restore_pre_migration_backup",
                side_effect=InvalidMigrationBackup("invalid"),
            ):
                with self.assertRaisesRegex(InvalidMigrationBackup, "invalid"):
                    SQLiteEvidenceRepository.restore_snapshot_from_backup(backup, destination)
            with patch.object(
                sqlite_module,
                "restore_pre_migration_backup",
                side_effect=OSError("read failure"),
            ):
                with self.assertRaisesRegex(InvalidMigrationBackup, "restore failed"):
                    SQLiteEvidenceRepository.restore_snapshot_from_backup(backup, destination)

    def test_restore_snapshot_removes_destination_when_restored_schema_version_differs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "backup.sqlite3"
            with SQLiteEvidenceRepository(source):
                pass
            destination = root / "restored.sqlite3"

            def publish_wrong_version(_source, target, _version):
                connection = sqlite3.connect(target)
                connection.close()
                return Path(target)

            with patch.object(
                sqlite_module,
                "_validate_snapshot_database",
                side_effect=[3, 2],
            ), patch.object(
                sqlite_module,
                "_verified_sqlite_snapshot",
                side_effect=publish_wrong_version,
            ):
                with self.assertRaisesRegex(CorruptLedgerError, "version does not match"):
                    SQLiteEvidenceRepository.restore_snapshot_from_backup(source, destination)
            self.assertFalse(destination.exists())

    def test_restore_from_backup_rejects_blank_and_missing_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(ValueError, "backup_path"):
                SQLiteEvidenceRepository.restore_from_backup(" ", root / "out.sqlite3")
            with self.assertRaises(FileNotFoundError):
                SQLiteEvidenceRepository.restore_from_backup(
                    root / "missing.sqlite3", root / "out.sqlite3"
                )

    def test_restore_from_empty_version_zero_backup_migrates_without_losing_records(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backup = root / "empty-v0.sqlite3"
            connection = sqlite3.connect(backup)
            connection.close()
            restored = root / "restored.sqlite3"
            self.assertEqual(
                SQLiteEvidenceRepository.restore_from_backup(backup, restored),
                restored,
            )
            with SQLiteEvidenceRepository(restored) as repository:
                self.assertEqual(repository.schema_version, MIGRATIONS[-1].version)
                self.assertEqual(repository.list_records(), ())
