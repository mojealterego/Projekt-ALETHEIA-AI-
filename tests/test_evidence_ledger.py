from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import unittest

from aletheia.application.ledger import EvidenceLedger
from aletheia.application.ports import AppendDisposition, IdempotencyConflict
from aletheia.domain.evidence import ClaimKind, EvidenceRecord, VerificationStatus
from aletheia.infrastructure.memory import InMemoryEvidenceRepository


class EvidenceLedgerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repository = InMemoryEvidenceRepository()
        self.ledger = EvidenceLedger(self.repository)
        self.record = self.make_record()

    @staticmethod
    def make_record(statement: str = "2 + 2 = 4", metadata: str = '{"b":2,"a":1}') -> EvidenceRecord:
        return EvidenceRecord(
            claim_id="arith.add.2plus2",
            statement=statement,
            kind=ClaimKind.THEOREM,
            status=VerificationStatus.OPEN,
            producer="unit-test",
            occurred_at=datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc),
            assumptions=("standard integer arithmetic", "standard integer arithmetic"),
            source_refs=("urn:test:arithmetic",),
            evidence_refs=(),
            metadata_json=metadata,
        )

    def test_metadata_is_canonical_and_lists_are_deduplicated(self) -> None:
        self.assertEqual(self.record.metadata_json, '{"a":1,"b":2}')
        self.assertEqual(self.record.assumptions, ("standard integer arithmetic",))
        self.assertEqual(self.record.content_hash, self.make_record(metadata='{"a":1,"b":2}').content_hash)

    def test_naive_datetime_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            EvidenceRecord(
                claim_id="c1", statement="claim", kind=ClaimKind.CONJECTURE,
                status=VerificationStatus.OPEN, producer="test",
                occurred_at=datetime(2026, 12, 11),
            )

    def test_invalid_metadata_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "valid JSON"):
            self.make_record(metadata="not-json")
        with self.assertRaisesRegex(ValueError, "JSON object"):
            self.make_record(metadata="[]")

    def test_append_creates_single_immutable_event(self) -> None:
        result = self.ledger.append(self.record, "request-1")
        self.assertEqual(result.disposition, AppendDisposition.CREATED)
        self.assertEqual(result.sequence, 1)
        self.assertEqual(result.record_hash, self.record.content_hash)
        self.assertEqual(self.ledger.records(), (self.record,))

    def test_replay_is_idempotent(self) -> None:
        first = self.ledger.append(self.record, "request-1")
        second = self.ledger.append(self.record, "request-1")
        self.assertEqual(first.sequence, second.sequence)
        self.assertEqual(second.disposition, AppendDisposition.REPLAYED)
        self.assertEqual(len(self.ledger.records()), 1)

    def test_key_reuse_with_different_payload_is_rejected(self) -> None:
        self.ledger.append(self.record, "request-1")
        with self.assertRaises(IdempotencyConflict):
            self.ledger.append(self.make_record(statement="different claim"), "request-1")
        self.assertEqual(len(self.ledger.records()), 1)

    def test_sequence_is_monotonic_and_snapshot_is_a_tuple(self) -> None:
        first = self.ledger.append(self.record, "request-1")
        second = self.ledger.append(self.make_record(statement="3 + 3 = 6"), "request-2")
        self.assertEqual((first.sequence, second.sequence), (1, 2))
        snapshot = self.ledger.records()
        self.assertIsInstance(snapshot, tuple)
        self.assertEqual(len(snapshot), 2)

    def test_concurrent_retries_create_exactly_one_event(self) -> None:
        with ThreadPoolExecutor(max_workers=12) as executor:
            results = list(executor.map(lambda _: self.ledger.append(self.record, "same-key"), range(48)))
        self.assertEqual(len(self.ledger.records()), 1)
        self.assertEqual(sum(r.disposition == AppendDisposition.CREATED for r in results), 1)
        self.assertEqual(sum(r.disposition == AppendDisposition.REPLAYED for r in results), 47)
        self.assertEqual({r.sequence for r in results}, {1})

    def test_empty_idempotency_key_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "non-empty"):
            self.ledger.append(self.record, "   ")


if __name__ == "__main__":
    unittest.main()
