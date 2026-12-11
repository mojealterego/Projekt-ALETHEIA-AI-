from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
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

    def test_invalid_claim_fields_and_enums_are_rejected(self) -> None:
        base = {
            "claim_id": "c1", "statement": "claim", "kind": ClaimKind.CONJECTURE,
            "status": VerificationStatus.OPEN, "producer": "test",
            "occurred_at": datetime(2026, 12, 11, tzinfo=timezone.utc),
        }
        for field, value in (("claim_id", " "), ("statement", "bad\x00text"), ("producer", None)):
            candidate = dict(base)
            candidate[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                EvidenceRecord(**candidate)
        for field, value in (("kind", "UNKNOWN_KIND"), ("status", "UNKNOWN_STATUS")):
            candidate = dict(base)
            candidate[field] = value
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "supported enum"):
                EvidenceRecord(**candidate)

    def test_invalid_datetime_sequence_and_metadata_types_are_rejected(self) -> None:
        base = {
            "claim_id": "c1", "statement": "claim", "kind": ClaimKind.CONJECTURE,
            "status": VerificationStatus.OPEN, "producer": "test",
            "occurred_at": datetime(2026, 12, 11, tzinfo=timezone.utc),
        }
        candidate = dict(base, occurred_at="not-a-datetime")
        with self.assertRaisesRegex(ValueError, "must be a datetime"):
            EvidenceRecord(**candidate)
        candidate = dict(base, assumptions="not-a-sequence")
        with self.assertRaisesRegex(ValueError, "tuple or list"):
            EvidenceRecord(**candidate)
        candidate = dict(base, source_refs=(None,))
        with self.assertRaisesRegex(ValueError, "non-empty string"):
            EvidenceRecord(**candidate)
        candidate = dict(base, metadata_json=None)
        with self.assertRaisesRegex(ValueError, "JSON string"):
            EvidenceRecord(**candidate)

    def test_invalid_metadata_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "valid JSON"):
            self.make_record(metadata="not-json")
        with self.assertRaisesRegex(ValueError, "JSON object"):
            self.make_record(metadata="[]")
        with self.assertRaisesRegex(ValueError, "duplicate object keys"):
            self.make_record(metadata='{"proof":1,"proof":2}')
        with self.assertRaisesRegex(ValueError, "non-finite"):
            self.make_record(metadata='{"score":NaN}')
        with self.assertRaisesRegex(ValueError, "maximum nesting depth"):
            self.make_record(metadata="{\"nested\":" + "[" * 65 + "0" + "]" * 65 + "}")
        with self.assertRaisesRegex(ValueError, "finite JSON numbers"):
            self.make_record(metadata='{"score":1e10000}')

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

    def test_claim_hash_is_stable_across_status_and_metadata(self) -> None:
        original = self.record
        changed_status = EvidenceRecord(
            claim_id=original.claim_id,
            statement=original.statement,
            kind=original.kind,
            status=VerificationStatus.CONDITIONAL,
            producer=original.producer,
            occurred_at=original.occurred_at,
            assumptions=original.assumptions,
            source_refs=original.source_refs,
            evidence_refs=original.evidence_refs,
            metadata_json='{"context":"changed"}',
        )
        self.assertEqual(original.claim_hash, changed_status.claim_hash)
        self.assertNotEqual(original.content_hash, changed_status.content_hash)

    def test_timezone_is_normalized_to_utc(self) -> None:
        local_time = datetime(2026, 12, 11, 13, 0, tzinfo=timezone(timedelta(hours=1)))
        normalized = EvidenceRecord(
            claim_id="timezone.test", statement="time", kind=ClaimKind.DEFINITION,
            status=VerificationStatus.OPEN, producer="test", occurred_at=local_time,
        )
        self.assertEqual(normalized.occurred_at, datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc))

    def test_record_is_frozen(self) -> None:
        with self.assertRaises((AttributeError, TypeError)):
            self.record.statement = "mutated"  # type: ignore[misc]

    def test_repository_rejects_non_evidence_record(self) -> None:
        with self.assertRaisesRegex(TypeError, "EvidenceRecord"):
            self.repository.append(object(), "request-1")  # type: ignore[arg-type]

    def test_application_boundary_rejects_invalid_arguments(self) -> None:
        with self.assertRaisesRegex(TypeError, "EvidenceRecord"):
            self.ledger.append(object(), "key")  # type: ignore[arg-type]
        for key in (None, "   "):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "non-empty"):
                self.ledger.append(self.record, key)  # type: ignore[arg-type]
        with self.assertRaisesRegex(ValueError, "NUL"):
            self.ledger.append(self.record, "bad\x00key")
        with self.assertRaisesRegex(ValueError, "non-empty"):
            self.ledger.get_by_idempotency_key(" ")

    def test_idempotency_lookup_returns_existing_and_missing_values(self) -> None:
        self.assertIsNone(self.ledger.get_by_idempotency_key("missing"))
        appended = self.ledger.append(self.record, " request-1 ")
        self.assertEqual(self.ledger.get_by_idempotency_key("request-1"), appended)

    def test_repository_validates_lookup_key(self) -> None:
        for key in (None, " "):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "non-empty"):
                self.repository.get_by_idempotency_key(key)  # type: ignore[arg-type]

    def test_repository_validates_append_key(self) -> None:
        for key in (None, " "):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "non-empty"):
                self.repository.append(self.record, key)  # type: ignore[arg-type]

    def test_empty_idempotency_key_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "non-empty"):
            self.ledger.append(self.record, "   ")


if __name__ == "__main__":
    unittest.main()
