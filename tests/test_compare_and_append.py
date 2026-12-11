from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import threading
import unittest

from aletheia.application.ledger import EvidenceLedger
from aletheia.application.ports import AppendDisposition, ClaimConcurrencyConflict, IdempotencyConflict
from aletheia.domain.evidence import ClaimKind, EvidenceRecord, VerificationStatus
from aletheia.infrastructure.memory import InMemoryEvidenceRepository
from aletheia.infrastructure.sqlite import SQLiteEvidenceRepository


class CompareAndAppendTests(unittest.TestCase):
    @staticmethod
    def record(statement: str = "same proposition", status: VerificationStatus = VerificationStatus.OPEN) -> EvidenceRecord:
        return EvidenceRecord(
            claim_id="cas.claim",
            statement=statement,
            kind=ClaimKind.CONJECTURE,
            status=status,
            producer="cas-test",
            occurred_at=datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc),
            assumptions=("explicit assumptions",),
        )

    def test_memory_append_rejects_nul_in_idempotency_key(self) -> None:
        repository = InMemoryEvidenceRepository()
        with self.assertRaisesRegex(ValueError, "NUL"):
            repository.append(self.record(), "bad\x00key")

    def test_memory_compare_and_append_creates_claim_when_absent(self) -> None:
        repository = InMemoryEvidenceRepository()
        result = repository.compare_and_append(self.record(), "create-key", "cas.claim", None)
        self.assertEqual(result.disposition, AppendDisposition.CREATED)
        self.assertEqual(len(repository.list_events()), 1)

    def test_memory_compare_and_append_rejects_stale_head(self) -> None:
        repository = InMemoryEvidenceRepository()
        repository.append(self.record(), "initial")
        with self.assertRaises(ClaimConcurrencyConflict):
            repository.compare_and_append(
                self.record(status=VerificationStatus.CONDITIONAL), "stale", "cas.claim", None
            )

    def test_memory_compare_and_append_accepts_current_head_and_replays(self) -> None:
        repository = InMemoryEvidenceRepository()
        first = repository.append(self.record(), "initial")
        changed = self.record(status=VerificationStatus.CONDITIONAL)
        result = repository.compare_and_append(
            changed, "transition", "cas.claim", first.event_hash
        )
        self.assertEqual(result.disposition, AppendDisposition.CREATED)
        replay = repository.compare_and_append(changed, "transition", "cas.claim", first.event_hash)
        self.assertEqual(replay.disposition, AppendDisposition.REPLAYED)
        self.assertEqual(replay.sequence, result.sequence)

    def test_memory_compare_and_append_rejects_idempotency_payload_conflict(self) -> None:
        repository = InMemoryEvidenceRepository()
        repository.compare_and_append(self.record(), "key", "cas.claim", None)
        with self.assertRaises(IdempotencyConflict):
            repository.compare_and_append(self.record("different"), "key", "cas.claim", None)

    def test_memory_compare_and_append_validates_every_argument(self) -> None:
        repository = InMemoryEvidenceRepository()
        record = self.record()
        invalid_calls = (
            (object(), "key", "cas.claim", None, TypeError),
            (record, " ", "cas.claim", None, ValueError),
            (record, "bad\x00key", "cas.claim", None, ValueError),
            (record, "key", " ", None, ValueError),
            (record, "key", "different-claim", None, ValueError),
            (record, "key", "cas.claim", "bad-hash", ValueError),
        )
        for candidate, key, claim_id, expected, error in invalid_calls:
            with self.subTest(key=key, claim_id=claim_id), self.assertRaises(error):
                repository.compare_and_append(candidate, key, claim_id, expected)

    def test_sqlite_compare_and_append_creates_claim_and_replays(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with SQLiteEvidenceRepository(Path(directory) / "cas.sqlite3") as repository:
                created = repository.compare_and_append(self.record(), "create-key", "cas.claim", None)
                self.assertEqual(created.disposition, AppendDisposition.CREATED)
                replay = repository.compare_and_append(self.record(), "create-key", "cas.claim", None)
                self.assertEqual(replay.disposition, AppendDisposition.REPLAYED)
                self.assertEqual(replay.sequence, created.sequence)

    def test_sqlite_compare_and_append_rejects_stale_head_and_keeps_database_usable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with SQLiteEvidenceRepository(Path(directory) / "stale.sqlite3") as repository:
                first = repository.append(self.record(), "initial")
                with self.assertRaises(ClaimConcurrencyConflict):
                    repository.compare_and_append(
                        self.record(status=VerificationStatus.CONDITIONAL),
                        "stale", "cas.claim", "0" * 64,
                    )
                result = repository.compare_and_append(
                    self.record(status=VerificationStatus.CONDITIONAL),
                    "valid", "cas.claim", first.event_hash,
                )
                self.assertEqual(result.sequence, 2)
                self.assertEqual(len(repository.list_events()), 2)

    def test_sqlite_compare_and_append_rejects_duplicate_claim_creation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with SQLiteEvidenceRepository(Path(directory) / "duplicate.sqlite3") as repository:
                repository.append(self.record(), "initial")
                with self.assertRaises(ClaimConcurrencyConflict):
                    repository.compare_and_append(self.record("changed"), "new", "cas.claim", None)

    def test_sqlite_compare_and_append_rejects_idempotency_payload_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with SQLiteEvidenceRepository(Path(directory) / "conflict.sqlite3") as repository:
                repository.compare_and_append(self.record(), "key", "cas.claim", None)
                with self.assertRaises(IdempotencyConflict):
                    repository.compare_and_append(self.record("different"), "key", "cas.claim", None)

    def test_sqlite_compare_and_append_validates_every_argument(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with SQLiteEvidenceRepository(Path(directory) / "invalid.sqlite3") as repository:
                record = self.record()
                invalid_calls = (
                    (object(), "key", "cas.claim", None, TypeError),
                    (record, " ", "cas.claim", None, ValueError),
                    (record, "bad\x00key", "cas.claim", None, ValueError),
                    (record, "key", " ", None, ValueError),
                    (record, "key", "different-claim", None, ValueError),
                    (record, "key", "cas.claim", "bad-hash", ValueError),
                )
                for candidate, key, claim_id, expected, error in invalid_calls:
                    with self.subTest(key=key, claim_id=claim_id), self.assertRaises(error):
                        repository.compare_and_append(candidate, key, claim_id, expected)

    def test_two_sqlite_connections_cannot_commit_from_same_claim_head(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "two-writers.sqlite3"
            first_repository = SQLiteEvidenceRepository(database)
            second_repository = SQLiteEvidenceRepository(database)
            try:
                first_ledger = EvidenceLedger(first_repository)
                second_ledger = EvidenceLedger(second_repository)
                first_ledger.append(self.record(), "initial")
                expected_head = first_ledger.events()[-1].event_hash
                barrier = threading.Barrier(2)

                def submit(ledger: EvidenceLedger, status: VerificationStatus, key: str) -> str:
                    barrier.wait(timeout=5)
                    try:
                        ledger.append_if_current(self.record(status=status), key, expected_head)
                        return "created"
                    except ClaimConcurrencyConflict:
                        return "conflict"

                with ThreadPoolExecutor(max_workers=2) as executor:
                    outcomes = list(executor.map(
                        lambda args: submit(*args),
                        (
                            (first_ledger, VerificationStatus.CONDITIONAL, "writer-one"),
                            (second_ledger, VerificationStatus.BLOCKED, "writer-two"),
                        ),
                    ))
                self.assertCountEqual(outcomes, ["created", "conflict"])
                self.assertEqual(len(first_ledger.events()), 2)
            finally:
                first_repository.close()
                second_repository.close()

    def test_ledger_compare_and_append_validates_inputs_and_policy(self) -> None:
        ledger = EvidenceLedger(InMemoryEvidenceRepository())
        record = self.record()
        for candidate, key, expected, error in (
            (object(), "key", None, TypeError),
            (record, " ", None, ValueError),
            (record, "bad\x00key", None, ValueError),
        ):
            with self.subTest(key=key), self.assertRaises(error):
                ledger.append_if_current(candidate, key, expected)
        with self.assertRaises(ClaimConcurrencyConflict):
            ledger.append_if_current(record, "not-absent", "1" * 64)


if __name__ == "__main__":
    unittest.main()
