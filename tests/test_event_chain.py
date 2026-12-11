from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

from aletheia.application.ledger import EvidenceLedger
from aletheia.domain.evidence import ClaimKind, EvidenceRecord, VerificationStatus
from aletheia.domain.event import (
    AUDIT_FORMAT,
    GENESIS_EVENT_HASH,
    EvidenceEvent,
    compute_event_hash,
    decode_audit_export,
    encode_audit_export,
    verify_event_chain,
)
from aletheia.infrastructure.memory import InMemoryEvidenceRepository
from aletheia.infrastructure.sqlite import SQLiteEvidenceRepository


class EventChainTests(unittest.TestCase):
    @staticmethod
    def record(statement: str = "chain claim") -> EvidenceRecord:
        return EvidenceRecord(
            claim_id="chain.claim",
            statement=statement,
            kind=ClaimKind.CONJECTURE,
            status=VerificationStatus.OPEN,
            producer="event-chain-tests",
            occurred_at=datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc),
        )

    def test_hash_is_deterministic_and_domain_separated(self) -> None:
        record = self.record()
        first = compute_event_hash(1, "key-1", record.content_hash, GENESIS_EVENT_HASH)
        second = compute_event_hash(1, "key-1", record.content_hash, GENESIS_EVENT_HASH)
        changed_key = compute_event_hash(1, "key-2", record.content_hash, GENESIS_EVENT_HASH)
        self.assertEqual(first, second)
        self.assertNotEqual(first, changed_key)

    def test_hash_rejects_invalid_sequence_key_and_hashes(self) -> None:
        record_hash = self.record().content_hash
        for sequence in (0, -1, True, 1.5):
            with self.subTest(sequence=sequence), self.assertRaises(ValueError):
                compute_event_hash(sequence, "key", record_hash, GENESIS_EVENT_HASH)
        for key in ("", " ", "bad\x00key"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                compute_event_hash(1, key, record_hash, GENESIS_EVENT_HASH)
        for value in ("bad", "A" * 64, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                compute_event_hash(1, "key", value, GENESIS_EVENT_HASH)  # type: ignore[arg-type]
            with self.subTest(previous=value), self.assertRaises(ValueError):
                compute_event_hash(1, "key", record_hash, value)  # type: ignore[arg-type]

    def test_event_factory_creates_valid_first_event(self) -> None:
        event = EvidenceEvent.create(1, " first-key ", self.record(), GENESIS_EVENT_HASH)
        self.assertEqual(event.sequence, 1)
        self.assertEqual(event.idempotency_key, "first-key")
        self.assertEqual(event.previous_event_hash, GENESIS_EVENT_HASH)
        self.assertEqual(event.event_hash, compute_event_hash(1, "first-key", event.record.content_hash, GENESIS_EVENT_HASH))

    def test_event_rejects_wrong_record_and_hash(self) -> None:
        record = self.record()
        with self.assertRaisesRegex(TypeError, "EvidenceRecord"):
            EvidenceEvent.create(1, "key", object(), GENESIS_EVENT_HASH)  # type: ignore[arg-type]
        with self.assertRaisesRegex(ValueError, "does not match"):
            EvidenceEvent(1, "key", record, GENESIS_EVENT_HASH, "0" * 64)
        with self.assertRaisesRegex(TypeError, "EvidenceRecord"):
            EvidenceEvent(1, "key", object(), GENESIS_EVENT_HASH, "0" * 64)  # type: ignore[arg-type]

    def test_event_factory_rejects_invalid_sequence_and_previous_hash(self) -> None:
        with self.assertRaises(ValueError):
            EvidenceEvent.create(0, "key", self.record(), GENESIS_EVENT_HASH)
        with self.assertRaises(ValueError):
            EvidenceEvent.create(1, "key", self.record(), "not-a-hash")

    def test_chain_verifies_empty_and_multiple_events(self) -> None:
        first = EvidenceEvent.create(1, "one", self.record(), GENESIS_EVENT_HASH)
        second = EvidenceEvent.create(2, "two", self.record("second claim"), first.event_hash)
        self.assertEqual(verify_event_chain(()), GENESIS_EVENT_HASH)
        self.assertEqual(verify_event_chain((first, second)), second.event_hash)

    def test_chain_rejects_wrong_event_type_and_non_contiguous_sequence(self) -> None:
        with self.assertRaisesRegex(TypeError, "EvidenceEvent"):
            verify_event_chain((object(),))  # type: ignore[arg-type]
        first = EvidenceEvent.create(1, "one", self.record(), GENESIS_EVENT_HASH)
        second = EvidenceEvent.create(2, "two", self.record("second"), first.event_hash)
        with self.assertRaisesRegex(ValueError, "not contiguous"):
            verify_event_chain((second,))

    def test_chain_rejects_broken_previous_link(self) -> None:
        first = EvidenceEvent.create(1, "one", self.record(), GENESIS_EVENT_HASH)
        second = EvidenceEvent.create(2, "two", self.record("second"), first.event_hash)
        altered = replace(second, previous_event_hash="0" * 64, event_hash=compute_event_hash(2, "two", second.record.content_hash, "0" * 64))
        with self.assertRaisesRegex(ValueError, "previous hash mismatch"):
            verify_event_chain((first, altered))

    def test_audit_export_round_trip_and_root_hash(self) -> None:
        repository = InMemoryEvidenceRepository()
        ledger = EvidenceLedger(repository)
        ledger.append(self.record(), "audit-one")
        ledger.append(self.record("second"), "audit-two")
        payload = ledger.export_audit()
        restored = EvidenceLedger.verify_audit_export(payload)
        self.assertEqual(restored, ledger.events())
        envelope = json.loads(payload)
        self.assertEqual(envelope["format"], AUDIT_FORMAT)
        self.assertEqual(envelope["event_count"], 2)
        self.assertEqual(envelope["root_hash"], restored[-1].event_hash)

    def test_empty_audit_export_round_trip(self) -> None:
        payload = encode_audit_export(())
        self.assertEqual(decode_audit_export(payload), ())
        self.assertEqual(json.loads(payload)["root_hash"], GENESIS_EVENT_HASH)

    def test_audit_export_rejects_invalid_json_and_non_text(self) -> None:
        for payload in ("not-json", "", None):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                decode_audit_export(payload)  # type: ignore[arg-type]

    def test_audit_export_rejects_duplicate_keys_and_non_finite_numbers(self) -> None:
        with self.assertRaisesRegex(ValueError, "duplicate object keys"):
            decode_audit_export('{"format":"x","format":"y"}')
        with self.assertRaisesRegex(ValueError, "invalid numeric constant"):
            decode_audit_export('{"value":NaN}')

    def test_audit_export_rejects_wrong_envelope_and_hash_metadata(self) -> None:
        envelope = json.loads(encode_audit_export(()))
        mutations = (
            (dict(envelope, extra="field"), "unexpected schema"),
            (dict(envelope, format="other"), "unsupported"),
            (dict(envelope, hash_algorithm="SHA-512"), "unsupported"),
            (dict(envelope, genesis_hash="1" * 64), "unsupported"),
            (dict(envelope, event_count=1), "event count"),
            (dict(envelope, root_hash="1" * 64), "root hash"),
        )
        for changed, message in mutations:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                decode_audit_export(json.dumps(changed, sort_keys=True, separators=(",", ":")))

    def test_audit_export_rejects_invalid_record_shapes_and_timestamps(self) -> None:
        repository = InMemoryEvidenceRepository()
        ledger = EvidenceLedger(repository)
        ledger.append(self.record(), "invalid-record-shape")
        original = json.loads(ledger.export_audit())
        wrong_schema = json.loads(json.dumps(original))
        wrong_schema["events"][0]["record"]["extra"] = "field"
        invalid_metadata = json.loads(json.dumps(original))
        invalid_metadata["events"][0]["record"]["metadata"] = []
        invalid_timestamp = json.loads(json.dumps(original))
        invalid_timestamp["events"][0]["record"]["occurred_at"] = 123
        for changed in (wrong_schema, invalid_metadata, invalid_timestamp):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                decode_audit_export(json.dumps(changed, sort_keys=True, separators=(",", ":")))

    def test_event_from_dict_rejects_wrong_schema_and_record_hash(self) -> None:
        event = EvidenceEvent.create(1, "from-dict", self.record(), GENESIS_EVENT_HASH)
        with self.assertRaisesRegex(ValueError, "unexpected schema"):
            EvidenceEvent.from_dict({**event.to_dict(), "unexpected": True})
        with self.assertRaisesRegex(ValueError, "record hash mismatch"):
            EvidenceEvent.from_dict({**event.to_dict(), "record_hash": "0" * 64})

    def test_chain_hash_mismatch_is_detected_even_for_forged_instance(self) -> None:
        event = EvidenceEvent.create(1, "forged-instance", self.record(), GENESIS_EVENT_HASH)
        forged = object.__new__(EvidenceEvent)
        object.__setattr__(forged, "sequence", event.sequence)
        object.__setattr__(forged, "idempotency_key", event.idempotency_key)
        object.__setattr__(forged, "record", event.record)
        object.__setattr__(forged, "previous_event_hash", event.previous_event_hash)
        object.__setattr__(forged, "event_hash", "0" * 64)
        with self.assertRaisesRegex(ValueError, "chain hash mismatch"):
            verify_event_chain((forged,))

    def test_audit_export_rejects_tampered_event_hash_and_record(self) -> None:
        repository = InMemoryEvidenceRepository()
        ledger = EvidenceLedger(repository)
        ledger.append(self.record(), "audit-tamper")
        original = json.loads(ledger.export_audit())
        changed_hash = json.loads(json.dumps(original))
        changed_hash["events"][0]["event_hash"] = "0" * 64
        changed_record = json.loads(json.dumps(original))
        changed_record["events"][0]["record"]["statement"] = "tampered"
        for changed in (changed_hash, changed_record):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                decode_audit_export(json.dumps(changed, sort_keys=True, separators=(",", ":")))

    def test_audit_export_requires_canonical_json(self) -> None:
        payload = encode_audit_export(())
        with self.assertRaisesRegex(ValueError, "canonical"):
            decode_audit_export(json.dumps(json.loads(payload), indent=2))

    def test_sqlite_and_memory_event_chains_match_for_same_appends(self) -> None:
        memory = EvidenceLedger(InMemoryEvidenceRepository())
        with tempfile.TemporaryDirectory() as directory:
            with SQLiteEvidenceRepository(Path(directory) / "chain.sqlite3") as repository:
                sqlite_ledger = EvidenceLedger(repository)
                for number in range(4):
                    record = self.record(f"claim-{number}")
                    memory.append(record, f"key-{number}")
                    sqlite_ledger.append(record, f"key-{number}")
                self.assertEqual(memory.events(), sqlite_ledger.events())
                self.assertEqual(memory.export_audit(), sqlite_ledger.export_audit())

    def test_sqlite_event_chain_detects_tampered_chain_row(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "tampered-chain.sqlite3"
            repository = SQLiteEvidenceRepository(database)
            repository.append(self.record(), "tamper-chain")
            repository.close()
            connection = __import__("sqlite3").connect(database)
            try:
                connection.execute("DROP TRIGGER evidence_event_chain_no_update")
                connection.execute("UPDATE evidence_event_chain SET event_hash = ? WHERE sequence = 1", ("f" * 64,))
                connection.execute("CREATE TRIGGER evidence_event_chain_no_update BEFORE UPDATE ON evidence_event_chain BEGIN SELECT RAISE(ABORT, 'evidence event chain is append-only'); END")
                connection.commit()
            finally:
                connection.close()
            with self.assertRaisesRegex(Exception, "hash chain integrity check failed"):
                SQLiteEvidenceRepository(database)

    def test_sqlite_chain_detects_missing_base_event_row(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "orphan-chain.sqlite3"
            repository = SQLiteEvidenceRepository(database)
            repository.append(self.record(), "orphan-chain")
            connection = __import__("sqlite3").connect(database)
            try:
                connection.execute("DROP TRIGGER evidence_events_no_delete")
                connection.execute("DELETE FROM evidence_events WHERE sequence = 1")
                connection.commit()
            finally:
                connection.close()
            repository.close()
            with self.assertRaisesRegex(Exception, "hash chain length"):
                SQLiteEvidenceRepository(database)

    def test_sqlite_chain_rejects_missing_chain_row(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "missing-chain.sqlite3"
            repository = SQLiteEvidenceRepository(database)
            repository.append(self.record(), "missing-chain")
            repository._connection.execute("DROP TRIGGER evidence_event_chain_no_delete")
            repository._connection.execute("DELETE FROM evidence_event_chain WHERE sequence = 1")
            with self.assertRaisesRegex(Exception, "missing one or more"):
                repository.list_events()
            repository.close()


if __name__ == "__main__":
    unittest.main()
