from __future__ import annotations

from threading import RLock

from aletheia.application.ports import (
    AppendDisposition,
    AppendResult,
    ClaimConcurrencyConflict,
    IdempotencyConflict,
)
from aletheia.domain.evidence import EvidenceRecord
from aletheia.domain.event import EvidenceEvent, GENESIS_EVENT_HASH, verify_event_chain


class InMemoryEvidenceRepository:
    """Thread-safe append-only repository for tests and offline simulations."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._by_key: dict[str, AppendResult] = {}
        self._records: list[EvidenceRecord] = []
        self._events: list[EvidenceEvent] = []

    def _append_locked(self, record: EvidenceRecord, key: str) -> AppendResult:
        previous = self._by_key.get(key)
        if previous is not None:
            if previous.record_hash != record.content_hash:
                raise IdempotencyConflict(
                    "idempotency key already belongs to a different evidence record"
                )
            return AppendResult(
                record_hash=previous.record_hash,
                disposition=AppendDisposition.REPLAYED,
                sequence=previous.sequence,
                previous_event_hash=previous.previous_event_hash,
                event_hash=previous.event_hash,
            )
        sequence = len(self._records) + 1
        previous_hash = self._events[-1].event_hash if self._events else GENESIS_EVENT_HASH
        event = EvidenceEvent.create(sequence, key, record, previous_hash)
        result = AppendResult(
            record_hash=record.content_hash,
            disposition=AppendDisposition.CREATED,
            sequence=sequence,
            previous_event_hash=previous_hash,
            event_hash=event.event_hash,
        )
        self._records.append(record)
        self._events.append(event)
        self._by_key[key] = result
        return result

    def append(self, record: EvidenceRecord, idempotency_key: str) -> AppendResult:
        if not isinstance(record, EvidenceRecord):
            raise TypeError("record must be an EvidenceRecord")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key must be a non-empty string")
        key = idempotency_key.strip()
        if "\x00" in key:
            raise ValueError("idempotency_key must not contain NUL characters")
        with self._lock:
            return self._append_locked(record, key)

    def compare_and_append(
        self,
        record: EvidenceRecord,
        idempotency_key: str,
        claim_id: str,
        expected_previous_event_hash: str | None,
    ) -> AppendResult:
        if not isinstance(record, EvidenceRecord):
            raise TypeError("record must be an EvidenceRecord")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key must be a non-empty string")
        if "\x00" in idempotency_key:
            raise ValueError("idempotency_key must not contain NUL characters")
        if not isinstance(claim_id, str) or not claim_id.strip():
            raise ValueError("claim_id must be a non-empty string")
        normalized_claim_id = claim_id.strip()
        if record.claim_id != normalized_claim_id:
            raise ValueError("claim_id must match record.claim_id")
        if expected_previous_event_hash is not None and (
            not isinstance(expected_previous_event_hash, str)
            or len(expected_previous_event_hash) != 64
            or any(c not in "0123456789abcdef" for c in expected_previous_event_hash)
        ):
            raise ValueError("expected_previous_event_hash must be a SHA-256 digest or None")
        key = idempotency_key.strip()
        with self._lock:
            previous = self._by_key.get(key)
            if previous is not None:
                return self._append_locked(record, key)
            events = tuple(self._events)
            verify_event_chain(events)
            current = next(
                (event for event in reversed(events) if event.record.claim_id == normalized_claim_id),
                None,
            )
            actual_hash = current.event_hash if current is not None else None
            if actual_hash != expected_previous_event_hash:
                raise ClaimConcurrencyConflict("claim head changed before compare-and-append")
            return self._append_locked(record, key)

    def get_by_idempotency_key(self, idempotency_key: str) -> AppendResult | None:
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key must be a non-empty string")
        with self._lock:
            return self._by_key.get(idempotency_key.strip())

    def list_records(self) -> tuple[EvidenceRecord, ...]:
        with self._lock:
            verify_event_chain(tuple(self._events))
            return tuple(self._records)

    def list_events(self) -> tuple[EvidenceEvent, ...]:
        with self._lock:
            snapshot = tuple(self._events)
            verify_event_chain(snapshot)
            return snapshot
