from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from aletheia.infrastructure.migration_backup import (
    InvalidMigrationBackup,
    MigrationBackupError,
    create_pre_migration_backup,
    inspect_pre_migration_backup,
    restore_pre_migration_backup,
)


class MigrationBackupTests(unittest.TestCase):
    @staticmethod
    def create_legacy_database(path: Path) -> None:
        connection = sqlite3.connect(path, isolation_level=None)
        try:
            connection.execute(
                """CREATE TABLE evidence_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    record_hash TEXT NOT NULL,
                    canonical_json TEXT NOT NULL
                )"""
            )
            connection.execute(
                "INSERT INTO evidence_events(idempotency_key, record_hash, canonical_json) "
                "VALUES ('key-1', ?, ?)",
                ("a" * 64, '{"claim_id":"backup-test"}'),
            )
            connection.execute("PRAGMA user_version = 1")
        finally:
            connection.close()

    def create_backup(self, root: Path) -> tuple[Path, Path]:
        source_path = root / "legacy.sqlite3"
        self.create_legacy_database(source_path)
        backup_directory = root / "backups"
        connection = sqlite3.connect(source_path, isolation_level=None)
        try:
            connection.execute("BEGIN IMMEDIATE")
            backup = create_pre_migration_backup(
                connection,
                target_schema_version=3,
                backup_directory=backup_directory,
                pending_migrations=(
                    {"version": 2, "migration_id": "002"},
                    {"version": 3, "migration_id": "003"},
                ),
            )
            connection.execute("ROLLBACK")
        finally:
            connection.close()
        self.assertIsNotNone(backup)
        return source_path, backup  # type: ignore[return-value]

    def test_memory_database_and_empty_disk_database_need_no_backup(self) -> None:
        memory = sqlite3.connect(":memory:")
        try:
            self.assertIsNone(create_pre_migration_backup(memory, 3))
        finally:
            memory.close()

        with tempfile.TemporaryDirectory() as directory:
            empty_path = Path(directory) / "empty.sqlite3"
            empty = sqlite3.connect(empty_path, isolation_level=None)
            try:
                empty.execute("BEGIN IMMEDIATE")
                self.assertIsNone(create_pre_migration_backup(empty, 3))
                empty.execute("ROLLBACK")
            finally:
                empty.close()
            self.assertFalse((Path(directory) / ".aletheia-backups").exists())

    def test_backup_argument_validation_is_strict(self) -> None:
        connection = sqlite3.connect(":memory:")
        try:
            for candidate in (None, object()):
                with self.subTest(candidate=type(candidate).__name__), self.assertRaises(TypeError):
                    create_pre_migration_backup(candidate, 3)  # type: ignore[arg-type]
            for version in (True, 0, -1, "3"):
                with self.subTest(version=version), self.assertRaises(ValueError):
                    create_pre_migration_backup(connection, version)  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                create_pre_migration_backup(connection, 3, pending_migrations="invalid")  # type: ignore[arg-type]
        finally:
            connection.close()

    def test_default_backup_directory_is_adjacent_to_source_database(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_path = root / "legacy.sqlite3"
            self.create_legacy_database(source_path)
            connection = sqlite3.connect(source_path, isolation_level=None)
            try:
                connection.execute("BEGIN IMMEDIATE")
                backup = create_pre_migration_backup(
                    connection,
                    target_schema_version=3,
                    pending_migrations=(
                        {"version": 2, "migration_id": "002"},
                        {"version": 3, "migration_id": "003"},
                    ),
                )
                connection.execute("ROLLBACK")
            finally:
                connection.close()
            self.assertIsNotNone(backup)
            self.assertEqual(backup.parent, root / ".aletheia-backups")
            self.assertEqual(inspect_pre_migration_backup(backup)["source_schema_version"], 1)

    def test_backup_manifest_records_source_target_and_pending_migrations(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            _, backup = self.create_backup(Path(directory))
            manifest = inspect_pre_migration_backup(backup)
            self.assertEqual(manifest["source_schema_version"], 1)
            self.assertEqual(manifest["target_schema_version"], 3)
            self.assertEqual(
                [item["version"] for item in manifest["pending_migrations"]], [2, 3]
            )
            self.assertEqual(manifest["sqlite_integrity_check"], "ok")
            self.assertEqual(Path(f"{backup}.manifest.json").is_file(), True)

    def test_backup_file_corruption_is_detected_before_restore(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            _, backup = self.create_backup(Path(directory))
            with backup.open("ab") as target:
                target.write(b"tamper")
            with self.assertRaisesRegex(InvalidMigrationBackup, "file SHA-256"):
                inspect_pre_migration_backup(backup)

    def test_manifest_corruption_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            _, backup = self.create_backup(Path(directory))
            manifest_path = Path(f"{backup}.manifest.json")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["logical_sha256"] = "0" * 64
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(InvalidMigrationBackup, "logical SHA-256"):
                inspect_pre_migration_backup(backup)

    def test_missing_and_malformed_manifests_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            _, backup = self.create_backup(Path(directory))
            manifest_path = Path(f"{backup}.manifest.json")
            manifest_path.unlink()
            with self.assertRaisesRegex(InvalidMigrationBackup, "manifest is missing"):
                inspect_pre_migration_backup(backup)
            manifest_path.write_text("{", encoding="utf-8")
            with self.assertRaisesRegex(InvalidMigrationBackup, "cannot be read"):
                inspect_pre_migration_backup(backup)

    def test_manifest_rejects_unexpected_schema_and_hash_shape(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            _, backup = self.create_backup(Path(directory))
            manifest_path = Path(f"{backup}.manifest.json")
            original = json.loads(manifest_path.read_text(encoding="utf-8"))
            changed = dict(original, unexpected="field")
            manifest_path.write_text(json.dumps(changed), encoding="utf-8")
            with self.assertRaisesRegex(InvalidMigrationBackup, "unexpected schema"):
                inspect_pre_migration_backup(backup)
            changed = dict(original, backup_file_sha256="bad")
            manifest_path.write_text(json.dumps(changed), encoding="utf-8")
            with self.assertRaisesRegex(InvalidMigrationBackup, "backup_file_sha256 is invalid"):
                inspect_pre_migration_backup(backup)

    def test_manifest_rejects_invalid_metadata_fields(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            _, backup = self.create_backup(Path(directory))
            manifest_path = Path(f"{backup}.manifest.json")
            original = json.loads(manifest_path.read_text(encoding="utf-8"))
            invalid_manifests = (
                ("boolean source version", dict(original, source_schema_version=True)),
                ("target not newer", dict(original, target_schema_version=1)),
                ("source path traversal", dict(original, source_database="../legacy.sqlite3")),
                ("invalid timestamp", dict(original, created_at="yesterday")),
                ("invalid integrity state", dict(original, sqlite_integrity_check="failed")),
            )
            for case, invalid in invalid_manifests:
                with self.subTest(case=case):
                    manifest_path.write_text(json.dumps(invalid), encoding="utf-8")
                    with self.assertRaises(InvalidMigrationBackup):
                        inspect_pre_migration_backup(backup)

    def test_manifest_rejects_incomplete_migrations_and_bad_checksums(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            _, backup = self.create_backup(Path(directory))
            manifest_path = Path(f"{backup}.manifest.json")
            original = json.loads(manifest_path.read_text(encoding="utf-8"))
            invalid_pending = (
                [],
                [{"version": 3, "migration_id": "003"}],
                [
                    {"version": 2, "migration_id": "002", "checksum": "bad"},
                    {"version": 3, "migration_id": "003"},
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

    def test_manifest_rejects_backup_file_name_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            _, backup = self.create_backup(Path(directory))
            manifest_path = Path(f"{backup}.manifest.json")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["backup_file"] = "another.sqlite3"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(InvalidMigrationBackup, "different file"):
                inspect_pre_migration_backup(backup)

    def test_restore_preserves_exact_schema_version_and_data(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            _, backup = self.create_backup(Path(directory))
            restored = Path(directory) / "restored.sqlite3"
            self.assertEqual(restore_pre_migration_backup(backup, restored), restored)
            connection = sqlite3.connect(restored)
            try:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
                row = connection.execute(
                    "SELECT idempotency_key, record_hash, canonical_json FROM evidence_events"
                ).fetchone()
                self.assertEqual(row, ("key-1", "a" * 64, '{"claim_id":"backup-test"}'))
            finally:
                connection.close()

    def test_restore_refuses_existing_destination_and_same_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            _, backup = self.create_backup(Path(directory))
            existing = Path(directory) / "existing.sqlite3"
            existing.write_bytes(b"keep")
            with self.assertRaises(FileExistsError):
                restore_pre_migration_backup(backup, existing)
            with self.assertRaises(ValueError):
                restore_pre_migration_backup(backup, backup)
            self.assertEqual(existing.read_bytes(), b"keep")

    def test_restore_refuses_missing_and_invalid_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing.sqlite3"
            with self.assertRaises(FileNotFoundError):
                restore_pre_migration_backup(missing, Path(directory) / "restore.sqlite3")
            _, backup = self.create_backup(Path(directory))
            Path(f"{backup}.manifest.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(InvalidMigrationBackup):
                restore_pre_migration_backup(backup, Path(directory) / "invalid-restore.sqlite3")

    def test_backup_creation_failure_does_not_leave_partial_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / "legacy.sqlite3"
            self.create_legacy_database(source_path)
            invalid_directory = Path(directory) / "not-a-directory"
            invalid_directory.write_text("block", encoding="utf-8")
            connection = sqlite3.connect(source_path, isolation_level=None)
            try:
                connection.execute("BEGIN IMMEDIATE")
                with self.assertRaises((FileExistsError, NotADirectoryError)):
                    create_pre_migration_backup(
                        connection, 3, backup_directory=invalid_directory
                    )
                connection.execute("ROLLBACK")
            finally:
                connection.close()
            self.assertEqual(list(Path(directory).glob("*.sqlite3")), [source_path])


if __name__ == "__main__":
    unittest.main()
