from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
from typing import Any

from aletheia.domain.evidence import ClaimKind, EvidenceRecord, VerificationStatus

GENESIS_EVENT_HASH = "0" * 64
AUDIT_FORMAT = "aletheia-evidence-ledger"
AUDIT_VERSION = 1


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def compute_event_hash(
    sequence: int,
    idempotency_key: str,
    record_hash: str,
    previous_event_hash: str,
) -> str:
    if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 1:
        raise ValueError("sequence must be a positive integer")
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or "\x00" in idempotency_key:
        raise ValueError("idempotency_key must be non-empty text without NUL")
    for value, name in ((record_hash, "record_hash"), (previous_event_hash, "previous_event_hash")):
        if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            raise ValueError(f"{name} must be a lowercase SHA-256 digest")
    payload = {
        "domain": "ALETHEIA_EVIDENCE_EVENT_V1",
        "sequence": sequence,
        "idempotency_key": idempotency_key.strip(),
        "record_hash": record_hash,
        "previous_event_hash": previous_event_hash,
    }
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def _record_from_dict(data: dict[str, Any]) -> EvidenceRecord:
    expected = {
        "claim_id", "statement", "kind", "status", "producer", "occurred_at",
        "assumptions", "source_refs", "evidence_refs", "metadata",
    }
    if not isinstance(data, dict) or set(data) != expected:
        raise ValueError("audit record has an unexpected schema")
    if not isinstance(data["metadata"], dict) or not isinstance(data["occurred_at"], str):
        raise ValueError("audit record metadata or timestamp has an invalid shape")
    metadata_json = _canonical(data["metadata"])
    occurred_at = datetime.fromisoformat(data["occurred_at"].replace("Z", "+00:00"))
    return EvidenceRecord(
        claim_id=data["claim_id"],
        statement=data["statement"],
        kind=ClaimKind(data["kind"]),
        status=VerificationStatus(data["status"]),
        producer=data["producer"],
        occurred_at=occurred_at,
        assumptions=tuple(data["assumptions"]),
        source_refs=tuple(data["source_refs"]),
        evidence_refs=tuple(data["evidence_refs"]),
        metadata_json=metadata_json,
    )


@dataclass(frozen=True, slots=True)
class EvidenceEvent:
    sequence: int
    idempotency_key: str
    record: EvidenceRecord
    previous_event_hash: str
    event_hash: str

    def __post_init__(self) -> None:
        if not isinstance(self.record, EvidenceRecord):
            raise TypeError("record must be an EvidenceRecord")
        expected = compute_event_hash(
            self.sequence, self.idempotency_key, self.record.content_hash, self.previous_event_hash
        )
        if self.event_hash != expected:
            raise ValueError("event_hash does not match canonical event payload")

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequence": self.sequence,
            "idempotency_key": self.idempotency_key,
            "record": self.record.to_dict(),
            "record_hash": self.record.content_hash,
            "previous_event_hash": self.previous_event_hash,
            "event_hash": self.event_hash,
        }

    @classmethod
    def create(
        cls,
        sequence: int,
        idempotency_key: str,
        record: EvidenceRecord,
        previous_event_hash: str,
    ) -> EvidenceEvent:
        if not isinstance(record, EvidenceRecord):
            raise TypeError("record must be an EvidenceRecord")
        event_hash = compute_event_hash(
            sequence, idempotency_key, record.content_hash, previous_event_hash
        )
        return cls(sequence, idempotency_key.strip(), record, previous_event_hash, event_hash)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EvidenceEvent:
        expected = {
            "sequence", "idempotency_key", "record", "record_hash", "previous_event_hash", "event_hash"
        }
        if not isinstance(data, dict) or set(data) != expected:
            raise ValueError("audit event has an unexpected schema")
        record = _record_from_dict(data["record"])
        if data["record_hash"] != record.content_hash:
            raise ValueError("audit event record hash mismatch")
        return cls(
            sequence=data["sequence"],
            idempotency_key=data["idempotency_key"],
            record=record,
            previous_event_hash=data["previous_event_hash"],
            event_hash=data["event_hash"],
        )


def verify_event_chain(events: tuple[EvidenceEvent, ...] | list[EvidenceEvent]) -> str:
    previous_hash = GENESIS_EVENT_HASH
    for expected_sequence, event in enumerate(events, start=1):
        if not isinstance(event, EvidenceEvent):
            raise TypeError("events must contain EvidenceEvent values")
        if event.sequence != expected_sequence:
            raise ValueError("event sequence is not contiguous")
        if event.previous_event_hash != previous_hash:
            raise ValueError("event chain previous hash mismatch")
        expected_hash = compute_event_hash(
            event.sequence, event.idempotency_key, event.record.content_hash, previous_hash
        )
        if event.event_hash != expected_hash:
            raise ValueError("event chain hash mismatch")
        previous_hash = event.event_hash
    return previous_hash


def encode_audit_export(events: tuple[EvidenceEvent, ...] | list[EvidenceEvent]) -> str:
    root_hash = verify_event_chain(events)
    envelope = {
        "format": AUDIT_FORMAT,
        "version": AUDIT_VERSION,
        "hash_algorithm": "SHA-256",
        "genesis_hash": GENESIS_EVENT_HASH,
        "event_count": len(events),
        "root_hash": root_hash,
        "events": [event.to_dict() for event in events],
    }
    return _canonical(envelope)


def decode_audit_export(payload: str) -> tuple[EvidenceEvent, ...]:
    if not isinstance(payload, str):
        raise ValueError("audit export must be text")

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("audit export contains duplicate object keys")
            result[key] = value
        return result

    def reject_constant(value: str) -> None:
        raise ValueError(f"audit export contains invalid numeric constant: {value}")

    try:
        envelope = json.loads(payload, object_pairs_hook=unique_object, parse_constant=reject_constant)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("audit export is not valid JSON") from exc
    expected = {
        "format", "version", "hash_algorithm", "genesis_hash", "event_count", "root_hash", "events"
    }
    if not isinstance(envelope, dict) or set(envelope) != expected:
        raise ValueError("audit export envelope has an unexpected schema")
    if envelope["format"] != AUDIT_FORMAT or envelope["version"] != AUDIT_VERSION:
        raise ValueError("audit export format or version is unsupported")
    if envelope["hash_algorithm"] != "SHA-256" or envelope["genesis_hash"] != GENESIS_EVENT_HASH:
        raise ValueError("audit export hash algorithm or genesis is unsupported")
    if not isinstance(envelope["events"], list) or envelope["event_count"] != len(envelope["events"]):
        raise ValueError("audit export event count does not match payload")
    events = tuple(EvidenceEvent.from_dict(item) for item in envelope["events"])
    root_hash = verify_event_chain(events)
    if envelope["root_hash"] != root_hash:
        raise ValueError("audit export root hash mismatch")
    if _canonical(envelope) != payload:
        raise ValueError("audit export is not in canonical JSON form")
    return events
