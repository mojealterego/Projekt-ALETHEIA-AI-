from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import aletheia.infrastructure.migration_backup as backup_module
from aletheia.infrastructure.migration_backup import (
    InvalidMigrationBackup,
    MigrationBackupError,
    create_pre_migration_backup,
    inspect_pre_migration_backup,
    restore_pre_migration_backup,
)


class _Cursor:
    def __init__(self, row):
        self.row = row

    def fetchall(self):
        return [self.row]

    def fetchone(self):
        return self.row


class _BadIntegrityConnection:
    def execute(self, statement):
        return _Cursor(("malformed",))


class _CopySource:
    def __init__(self, version: int, table_name: str = "copied"):
        self.version = version
        self.table_name = table_name

    def backup(self, destination):
        destination.execute(f"CREATE TABLE {self.table_name} (id INTEGER PRIMARY KEY, value TEXT)")
        destination.execute(f"INSERT INTO {self.table_name}(value) VALUES ('changed')")
        destination.execute(f"PRAGMA user_version = {self.version}")

    def close(self):
        return None


class _FinalReadOnlyConnection:
    def execute(self, statement):
        if statement == "PRAGMA integrity_check":
            return _Cursor(("ok",))
        if statement == "PRAGMA user_version":
            return _Cursor((99,))
        raise AssertionError(f"Unexpected SQL: {statement}")

    def iterdump(self):
        return iter(("different final snapshot",))

    def close(self):
        return None


class MigrationBackupFailurePathTests(unittest.TestCase):
    @staticmethod
    def create_source(path: Path, version: int = 1) -> sqlite3.Connection:
        connection = sqlite3.connect(path, isolation_level=None)
        connection.execute("CREATE TABLE original (id INTEGER PRIMARY KEY, value TEXT)")
        connection.execute("INSERT INTO original(value) VALUES ('source')")
        connection.execute(f"PRAGMA user_version = {version}")
        return connection

    def create_backup(self, root: Path) -> Path:
        source = root / "source.sqlite3"
        connection = self.create_source(source)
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

    def load_manifest(self, backup: Path) -> tuple[Path, dict]:
        path = Path(f"{backup}.manifest.json")
        return path, json.loads(path.read_text(encoding="utf-8"))

    def test_integrity_check_rejects_non_ok_result(self):
        with self.assertRaises(InvalidMigrationBackup):
            backup_module._integrity_check(_BadIntegrityConnection())

    def test_directory_fsync_failures_are_best_effort(self):
        with patch.object(backup_module.os, "open", side_effect=OSError("open denied")):
            backup_module._fsync_directory(Path("/unused"))
        with patch.object(backup_module.os, "open", return_value=456), \
             patch.object(backup_module.os, "fsync", side_effect=OSError("fsync denied")), \
             patch.object(backup_module.os, "close") as close:
            backup_module._fsync_directory(Path("/unused"))
            close.assert_called_once_with(456)

    def test_current_schema_is_not_backed_up_again(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "current.sqlite3"
            connection = self.create_source(path, version=3)
            try:
                connection.execute("BEGIN IMMEDIATE")
                self.assertIsNone(create_pre_migration_backup(connection, 3))
                connection.execute("ROLLBACK")
            finally:
                connection.close()

    def test_schema_zero_with_existing_user_table_is_backed_up(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "unversioned.sqlite3"
            connection = self.create_source(path, version=0)
            try:
                connection.execute("BEGIN IMMEDIATE")
                backup = create_pre_migration_backup(
                    connection,
                    3,
                    Path(directory) / "backups",
                    pending_migrations=(
                        {"version": 1, "migration_id": "001"},
                        {"version": 2, "migration_id": "002"},
                        {"version": 3, "migration_id": "003"},
                    ),
                )
                connection.execute("ROLLBACK")
                self.assertIsNotNone(backup)
                self.assertEqual(inspect_pre_migration_backup(backup)["source_schema_version"], 0)
            finally:
                connection.close()

    def test_invalid_backup_directory_argument_and_non_directory_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.sqlite3"
            connection = self.create_source(path)
            try:
                connection.execute("BEGIN IMMEDIATE")
                for invalid in ("", object()):
                    with self.subTest(invalid=type(invalid).__name__), self.assertRaises(ValueError):
                        create_pre_migration_backup(connection, 3, invalid)
                with patch.object(Path, "is_dir", return_value=False):
                    with self.assertRaises(MigrationBackupError):
                        create_pre_migration_backup(connection, 3, Path(directory) / "not-dir")
                connection.execute("ROLLBACK")
            finally:
                connection.close()

    def test_backup_schema_version_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.sqlite3"
            connection = self.create_source(source)
            try:
                connection.execute("BEGIN IMMEDIATE")
                with patch.object(backup_module, "_read_only_connection", return_value=_CopySource(2)):
                    with self.assertRaisesRegex(MigrationBackupError, "schema version differs"):
                        create_pre_migration_backup(
                            connection, 3, root / "backups",
                            pending_migrations=({"version": 2, "migration_id": "002"},
                                                {"version": 3, "migration_id": "003"}),
                        )
                connection.execute("ROLLBACK")
            finally:
                connection.close()

    def test_backup_logical_digest_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.sqlite3"
            connection = self.create_source(source)
            try:
                connection.execute("BEGIN IMMEDIATE")
                with patch.object(backup_module, "_read_only_connection", return_value=_CopySource(1)):
                    with self.assertRaisesRegex(MigrationBackupError, "logical digest differs"):
                        create_pre_migration_backup(
                            connection, 3, root / "backups",
                            pending_migrations=({"version": 2, "migration_id": "002"},
                                                {"version": 3, "migration_id": "003"}),
                        )
                connection.execute("ROLLBACK")
            finally:
                connection.close()

    def test_backup_failure_preserves_domain_error_and_cleans_temporary_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.sqlite3"
            connection = self.create_source(source)
            try:
                connection.execute("BEGIN IMMEDIATE")
                with patch.object(backup_module, "_fsync_file", side_effect=MigrationBackupError("disk")):
                    with self.assertRaisesRegex(MigrationBackupError, "disk"):
                        create_pre_migration_backup(
                            connection, 3, root / "backups",
                            pending_migrations=({"version": 2, "migration_id": "002"},
                                                {"version": 3, "migration_id": "003"}),
                        )
                self.assertEqual(list((root / "backups").iterdir()), [])
                connection.execute("ROLLBACK")
            finally:
                connection.close()

    def test_unexpected_backup_failure_is_wrapped_and_cleans_temporary_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.sqlite3"
            connection = self.create_source(source)
            try:
                connection.execute("BEGIN IMMEDIATE")
                with patch.object(backup_module, "_fsync_file", side_effect=OSError("disk")):
                    with self.assertRaisesRegex(MigrationBackupError, "creation failed"):
                        create_pre_migration_backup(
                            connection, 3, root / "backups",
                            pending_migrations=({"version": 2, "migration_id": "002"},
                                                {"version": 3, "migration_id": "003"}),
                        )
                self.assertEqual(list((root / "backups").iterdir()), [])
                connection.execute("ROLLBACK")
            finally:
                connection.close()

    def test_failed_manifest_publication_removes_already_published_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.sqlite3"
            connection = self.create_source(source)
            real_publish = backup_module._publish_without_overwrite
            calls = 0

            def fail_second_publish(temporary, destination):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError("manifest publication failed")
                return real_publish(temporary, destination)

            try:
                connection.execute("BEGIN IMMEDIATE")
                with patch.object(backup_module, "_publish_without_overwrite", side_effect=fail_second_publish):
                    with self.assertRaisesRegex(MigrationBackupError, "creation failed"):
                        create_pre_migration_backup(
                            connection, 3, root / "backups",
                            pending_migrations=({"version": 2, "migration_id": "002"},
                                                {"version": 3, "migration_id": "003"}),
                        )
                self.assertEqual(list((root / "backups").iterdir()), [])
                connection.execute("ROLLBACK")
            finally:
                connection.close()

    def test_inspection_rejects_invalid_paths_format_and_timestamp(self):
        for invalid in (None, ""):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                inspect_pre_migration_backup(invalid)
        with tempfile.TemporaryDirectory() as directory:
            backup = self.create_backup(Path(directory))
            manifest_path, original = self.load_manifest(backup)
            for changed in (
                dict(original, format="other"),
                dict(original, format_version=True),
                dict(original, created_at="invalidZ"),
            ):
                manifest_path.write_text(json.dumps(changed), encoding="utf-8")
                with self.assertRaises(InvalidMigrationBackup):
                    inspect_pre_migration_backup(backup)

    def test_inspection_rejects_pending_migration_shapes(self):
        with tempfile.TemporaryDirectory() as directory:
            backup = self.create_backup(Path(directory))
            manifest_path, original = self.load_manifest(backup)
            invalid_pending = (
                "not-a-list",
                [None],
                [{"version": 2}],
                [{"version": 2, "migration_id": "002", "extra": True}],
                [
                    {"version": 2, "migration_id": "002", "checksum": "bad"},
                    {"version": 3, "migration_id": "003", "checksum": "3" * 64},
                ],
            )
            for pending in invalid_pending:
                with self.subTest(pending=pending):
                    manifest_path.write_text(
                        json.dumps(dict(original, pending_migrations=pending)),
                        encoding="utf-8",
                    )
                    with self.assertRaises(InvalidMigrationBackup):
                        inspect_pre_migration_backup(backup)

    def test_inspection_reports_unopenable_database_and_metadata_mismatches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backup = self.create_backup(root)
            manifest_path, original = self.load_manifest(backup)

            backup.write_bytes(b"not a sqlite database")
            broken = dict(
                original,
                backup_file_sha256=hashlib.sha256(backup.read_bytes()).hexdigest(),
            )
            manifest_path.write_text(json.dumps(broken), encoding="utf-8")
            with self.assertRaisesRegex(InvalidMigrationBackup, "cannot be opened"):
                inspect_pre_migration_backup(backup)

    def test_inspection_rejects_database_version_and_logical_digest_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backup = self.create_backup(root)
            manifest_path, original = self.load_manifest(backup)
            changed = dict(
                original,
                source_schema_version=2,
                pending_migrations=[{"version": 3, "migration_id": "003"}],
            )
            manifest_path.write_text(json.dumps(changed), encoding="utf-8")
            with self.assertRaisesRegex(InvalidMigrationBackup, "schema version does not match"):
                inspect_pre_migration_backup(backup)

            manifest_path.write_text(
                json.dumps(dict(original, logical_sha256="0" * 64)), encoding="utf-8"
            )
            with self.assertRaisesRegex(InvalidMigrationBackup, "logical SHA-256"):
                inspect_pre_migration_backup(backup)

    def test_restore_argument_and_intermediate_verification_failures_clean_up(self):
        for invalid in (None, ""):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                restore_pre_migration_backup("ignored", invalid)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backup = self.create_backup(root)
            destination = root / "restore-failed.sqlite3"
            with patch.object(backup_module, "_fsync_file", side_effect=OSError("disk")):
                with self.assertRaisesRegex(OSError, "disk"):
                    restore_pre_migration_backup(backup, destination)
            self.assertFalse(destination.exists())
            self.assertEqual(list(root.glob("*.restore.tmp")), [])

    def test_restore_rejects_changed_copied_schema_version_and_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backup = self.create_backup(root)
            real_open = backup_module._read_only_connection

            with patch.object(
                backup_module,
                "_read_only_connection",
                side_effect=[real_open(backup), _CopySource(2)],
            ):
                with self.assertRaisesRegex(InvalidMigrationBackup, "schema version changed"):
                    restore_pre_migration_backup(backup, root / "version-restore.sqlite3")

            with patch.object(
                backup_module,
                "_read_only_connection",
                side_effect=[real_open(backup), _CopySource(1)],
            ):
                with self.assertRaisesRegex(InvalidMigrationBackup, "digest differs"):
                    restore_pre_migration_backup(backup, root / "digest-restore.sqlite3")

    def test_restore_removes_published_destination_if_final_verification_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backup = self.create_backup(root)
            real_open = backup_module._read_only_connection
            calls = 0

            def fail_final_read(path):
                nonlocal calls
                calls += 1
                if calls == 3:
                    return _FinalReadOnlyConnection()
                return real_open(path)

            destination = root / "final-failure.sqlite3"
            with patch.object(backup_module, "_read_only_connection", side_effect=fail_final_read):
                with self.assertRaisesRegex(InvalidMigrationBackup, "final verification"):
                    restore_pre_migration_backup(backup, destination)
            self.assertFalse(destination.exists())


if __name__ == "__main__":
    unittest.main()
