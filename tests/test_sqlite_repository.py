from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import json
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from aletheia.application.ports import AppendDisposition, IdempotencyConflict
from aletheia.domain.evidence import ClaimKind, EvidenceRecord, VerificationStatus
from aletheia.infrastructure.sqlite import (
    CorruptLedgerError,
    RepositoryClosed,
    SQLiteEvidenceRepository,
    SchemaVersionError,
)


class SQLiteEvidenceRepositoryTests(unittest.TestCase):
    @staticmethod
    def make_record(statement: str = "persisted claim") -> EvidenceRecord:
        return EvidenceRecord(
            claim_id="sqlite.claim",
            statement=statement,
            kind=ClaimKind.CONJECTURE,
            status=VerificationStatus.OPEN,
            producer="sqlite-test",
            occurred_at=datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc),
            assumptions=("explicit scope",),
        )

    def test_persistent_round_trip_and_idempotent_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "ledger.sqlite3"
            record = self.make_record()
            with SQLiteEvidenceRepository(database) as repository:
                created = repository.append(record, "durable-request")
                self.assertEqual(created.disposition, AppendDisposition.CREATED)
                self.assertEqual(repository.get_by_idempotency_key("durable-request"), created)
            with SQLiteEvidenceRepository(database) as reopened:
                replay = reopened.append(record, "durable-request")
                self.assertEqual(replay.disposition, AppendDisposition.REPLAYED)
                self.assertEqual(replay.sequence, created.sequence)
                self.assertEqual(reopened.list_records(), (record,))

    def test_append_error_after_automatic_rollback_preserves_original_error(self) -> None:
        repository = SQLiteEvidenceRepository(":memory:")
        original_connection = repository._connection

        class AutoRollbackConnection:
            @property
            def in_transaction(self) -> bool:
                return original_connection.in_transaction

            def execute(self, statement: str, parameters: tuple[object, ...] = ()):
                if statement.startswith("SELECT e.sequence, e.record_hash"):
                    original_connection.execute("ROLLBACK")
                    raise RuntimeError("simulated storage read failure")
                return original_connection.execute(statement, parameters)

        repository._connection = AutoRollbackConnection()  # type: ignore[assignment]
        with self.assertRaisesRegex(RuntimeError, "simulated storage read failure"):
            repository.append(self.make_record(), "auto-rollback")
        repository._connection = original_connection
        repository.close()

    def test_payload_conflict_rolls_back_and_repository_remains_usable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with SQLiteEvidenceRepository(Path(directory) / "ledger.sqlite3") as repository:
                repository.append(self.make_record(), "same-key")
                with self.assertRaises(IdempotencyConflict):
                    repository.append(self.make_record("changed"), "same-key")
                next_result = repository.append(self.make_record("next"), "next-key")
                self.assertEqual(next_result.sequence, 2)
                self.assertEqual(len(repository.list_records()), 2)

    def test_database_enforces_append_only_updates_and_deletes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "ledger.sqlite3"
            with SQLiteEvidenceRepository(database) as repository:
                repository.append(self.make_record(), "immutable-key")
            connection = sqlite3.connect(database)
            try:
                with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                    connection.execute("UPDATE evidence_events SET canonical_json = '{}' WHERE sequence = 1")
                with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                    connection.execute("DELETE FROM evidence_events WHERE sequence = 1")
            finally:
                connection.close()

    def test_corrupted_payload_is_detected_on_read(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "ledger.sqlite3"
            repository = SQLiteEvidenceRepository(database)
            repository.append(self.make_record(), "corrupt-me")
            repository.close()
            connection = sqlite3.connect(database)
            try:
                connection.execute("DROP TRIGGER evidence_events_no_update")
                connection.execute("UPDATE evidence_events SET canonical_json = '{}' WHERE sequence = 1")
                connection.commit()
            finally:
                connection.close()
            with SQLiteEvidenceRepository(database) as reopened:
                with self.assertRaises(CorruptLedgerError):
                    reopened.list_records()

    def test_schema_version_mismatch_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "future.sqlite3"
            connection = sqlite3.connect(database)
            connection.execute("PRAGMA user_version = 4")
            connection.close()
            with self.assertRaises(SchemaVersionError):
                SQLiteEvidenceRepository(database)

    def test_schema_initialization_rolls_back_on_invalid_existing_object(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "invalid-schema.sqlite3"
            connection = sqlite3.connect(database)
            connection.execute("CREATE VIEW evidence_events AS SELECT 1 AS sequence")
            connection.close()
            with self.assertRaises(sqlite3.OperationalError):
                SQLiteEvidenceRepository(database)

    def test_decoder_rejects_invalid_shapes_and_hashes(self) -> None:
        record = self.make_record()
        with self.assertRaises(CorruptLedgerError):
            SQLiteEvidenceRepository._decode_record("[]", record.content_hash)
        data = record.to_dict()
        bad_metadata = dict(data, metadata=[])
        with self.assertRaises(CorruptLedgerError):
            SQLiteEvidenceRepository._decode_record(json.dumps(bad_metadata), record.content_hash)
        bad_timestamp = dict(data, occurred_at=123)
        with self.assertRaises(CorruptLedgerError):
            SQLiteEvidenceRepository._decode_record(json.dumps(bad_timestamp), record.content_hash)
        with self.assertRaises(CorruptLedgerError):
            SQLiteEvidenceRepository._decode_record(record.canonical_json(), "0" * 64)

    def test_lookup_of_missing_sqlite_event_returns_none(self) -> None:
        with SQLiteEvidenceRepository(":memory:") as repository:
            self.assertIsNone(repository.get_by_idempotency_key("missing"))

    def test_closed_repository_rejects_all_reads_and_writes(self) -> None:
        repository = SQLiteEvidenceRepository(":memory:")
        repository.close()
        repository.close()
        with self.assertRaises(RepositoryClosed):
            repository.append(self.make_record(), "closed")
        with self.assertRaises(RepositoryClosed):
            repository.get_by_idempotency_key("closed")
        with self.assertRaises(RepositoryClosed):
            repository.list_records()
        with self.assertRaises(RepositoryClosed):
            repository.__enter__()

    def test_sqlite_repository_concurrent_retries_are_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with SQLiteEvidenceRepository(Path(directory) / "parallel.sqlite3") as repository:
                record = self.make_record()
                with ThreadPoolExecutor(max_workers=12) as executor:
                    results = list(executor.map(lambda _: repository.append(record, "parallel-key"), range(48)))
                self.assertEqual(sum(r.disposition == AppendDisposition.CREATED for r in results), 1)
                self.assertEqual(sum(r.disposition == AppendDisposition.REPLAYED for r in results), 47)
                self.assertEqual(repository.list_records(), (record,))

    def test_backup_and_restore_preserve_records_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.sqlite3"
            backup = root / "backup.sqlite3"
            restored = root / "restored.sqlite3"
            record = self.make_record()
            with SQLiteEvidenceRepository(source) as repository:
                repository.append(record, "backup-key")
                self.assertEqual(repository.backup_to(backup), backup)
            with SQLiteEvidenceRepository(backup) as backup_repository:
                self.assertEqual(backup_repository.list_records(), (record,))
            self.assertEqual(SQLiteEvidenceRepository.restore_from_backup(backup, restored), restored)
            with SQLiteEvidenceRepository(restored) as restored_repository:
                self.assertEqual(restored_repository.list_records(), (record,))
                replay = restored_repository.append(record, "backup-key")
                self.assertEqual(replay.disposition, AppendDisposition.REPLAYED)

    def test_backup_refuses_overwrite_self_copy_and_invalid_destination(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.sqlite3"
            existing = root / "existing.sqlite3"
            existing.write_bytes(b"keep")
            with SQLiteEvidenceRepository(source) as repository:
                for invalid in ("", " ", ":memory:"):
                    with self.subTest(destination=invalid), self.assertRaises(ValueError):
                        repository.backup_to(invalid)
                with self.assertRaises(ValueError):
                    repository.backup_to(source)
                with self.assertRaises(FileExistsError):
                    repository.backup_to(existing)
            self.assertEqual(existing.read_bytes(), b"keep")

    def test_restore_refuses_existing_destination_and_invalid_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backup = root / "backup.sqlite3"
            existing = root / "existing.sqlite3"
            existing.write_bytes(b"preserve")
            with SQLiteEvidenceRepository(backup):
                pass
            with self.assertRaises(FileExistsError):
                SQLiteEvidenceRepository.restore_from_backup(backup, existing)
            with self.assertRaises(ValueError):
                SQLiteEvidenceRepository.restore_from_backup(backup, " ")
            self.assertEqual(existing.read_bytes(), b"preserve")

    def test_memory_database_can_be_backed_up(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            backup = Path(directory) / "memory-backup.sqlite3"
            with SQLiteEvidenceRepository(":memory:") as repository:
                repository.append(self.make_record(), "memory-key")
                repository.backup_to(backup)
            with SQLiteEvidenceRepository(backup) as reopened:
                self.assertEqual(len(reopened.list_records()), 1)

    def test_backup_integrity_check_failure_cleans_temporary_file(self) -> None:
        class FailedIntegrityCursor:
            @staticmethod
            def fetchone():
                return ("corrupt",)

        class FailedIntegrityConnection(sqlite3.Connection):
            def execute(self, statement, parameters=(), /):
                if statement == "PRAGMA integrity_check":
                    return FailedIntegrityCursor()
                return super().execute(statement, parameters)

        original_connect = sqlite3.connect

        def connect_with_failed_integrity(path, **kwargs):
            return original_connect(path, factory=FailedIntegrityConnection, **kwargs)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backup = root / "bad-backup.sqlite3"
            with SQLiteEvidenceRepository(":memory:") as repository:
                with patch("aletheia.infrastructure.sqlite.sqlite3.connect", side_effect=connect_with_failed_integrity):
                    with self.assertRaisesRegex(CorruptLedgerError, "integrity_check"):
                        repository.backup_to(backup)
            self.assertFalse(backup.exists())
            self.assertEqual(list(root.iterdir()), [])

    def test_backup_detects_record_mismatch_and_cleans_temporary_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backup = root / "mismatch.sqlite3"
            with SQLiteEvidenceRepository(":memory:") as repository:
                repository.append(self.make_record(), "mismatch-source")
                altered = (self.make_record("altered snapshot"),)
                with patch.object(repository, "list_records", side_effect=[(self.make_record(),), altered]):
                    with self.assertRaisesRegex(CorruptLedgerError, "record mismatch"):
                        repository.backup_to(backup)
            self.assertFalse(backup.exists())
            self.assertEqual(list(root.iterdir()), [])

    def test_restore_detects_record_mismatch_and_removes_destination(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backup = root / "source-backup.sqlite3"
            destination = root / "restored.sqlite3"
            with SQLiteEvidenceRepository(backup) as repository:
                repository.append(self.make_record("expected"), "expected")

            def write_wrong_snapshot(source, target):
                with SQLiteEvidenceRepository(target) as wrong_repository:
                    wrong_repository.append(self.make_record("different"), "different")
                return Path(target)

            with patch.object(
                SQLiteEvidenceRepository,
                "restore_snapshot_from_backup",
                new=staticmethod(write_wrong_snapshot),
            ):
                with self.assertRaisesRegex(CorruptLedgerError, "do not match the source backup"):
                    SQLiteEvidenceRepository.restore_from_backup(backup, destination)
            self.assertFalse(destination.exists())

    def test_backup_detects_corrupt_source_before_writing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.sqlite3"
            backup = root / "backup.sqlite3"
            repository = SQLiteEvidenceRepository(source)
            repository.append(self.make_record(), "corrupt-source")
            repository.close()
            connection = sqlite3.connect(source)
            try:
                connection.execute("DROP TRIGGER evidence_events_no_update")
                connection.execute("UPDATE evidence_events SET canonical_json = '{}' WHERE sequence = 1")
                connection.commit()
            finally:
                connection.close()
            with SQLiteEvidenceRepository(source) as corrupted:
                with self.assertRaises(CorruptLedgerError):
                    corrupted.backup_to(backup)
            self.assertFalse(backup.exists())

    def test_sqlite_repository_rejects_invalid_inputs_and_path(self) -> None:
        with self.assertRaisesRegex(ValueError, "database_path"):
            SQLiteEvidenceRepository(" ")
        with SQLiteEvidenceRepository(":memory:") as repository:
            with self.assertRaisesRegex(TypeError, "EvidenceRecord"):
                repository.append(object(), "key")  # type: ignore[arg-type]
            for key in (None, " "):
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, "non-empty"):
                    repository.append(self.make_record(), key)  # type: ignore[arg-type]
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, "non-empty"):
                    repository.get_by_idempotency_key(key)  # type: ignore[arg-type]
            with self.assertRaisesRegex(ValueError, "NUL"):
                repository.append(self.make_record(), "bad\x00key")


if __name__ == "__main__":
    unittest.main()
