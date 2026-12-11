from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import json
import sqlite3
import tempfile
import unittest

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
                if statement.startswith("SELECT sequence, record_hash"):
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
            connection.execute("PRAGMA user_version = 2")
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
