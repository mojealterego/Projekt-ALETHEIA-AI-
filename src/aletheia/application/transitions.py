from __future__ import annotations

from threading import RLock
from typing import Sequence

from aletheia.application.ledger import EvidenceLedger
from aletheia.application.ports import AppendResult, ClaimConcurrencyConflict
from aletheia.domain.attestation import VerificationAttestation
from aletheia.domain.evidence import EvidenceRecord, VerificationStatus


class ClaimAlreadyExists(RuntimeError):
    """Raised when a new claim uses an identifier that is already present."""


class ClaimNotFound(LookupError):
    """Raised when a transition targets an unknown claim identifier."""


class ClaimIdentityChanged(RuntimeError):
    """Raised when a transition attempts to change the proposition itself."""


class InvalidClaimTransition(RuntimeError):
    """Raised when a requested status transition is not permitted."""


class ConcurrentClaimUpdate(ClaimConcurrencyConflict):
    """Raised when another process changed the claim before this transition."""


_INITIAL_STATUSES = {
    VerificationStatus.OPEN,
    VerificationStatus.BLOCKED,
    VerificationStatus.CONDITIONAL,
}
_ALLOWED_TRANSITIONS = {
    VerificationStatus.OPEN: {
        VerificationStatus.BLOCKED,
        VerificationStatus.CONDITIONAL,
        VerificationStatus.FORMALLY_CHECKED,
        VerificationStatus.INDEPENDENTLY_CHECKED,
        VerificationStatus.REFUTED,
    },
    VerificationStatus.BLOCKED: {
        VerificationStatus.OPEN,
        VerificationStatus.CONDITIONAL,
    },
    VerificationStatus.CONDITIONAL: {
        VerificationStatus.OPEN,
        VerificationStatus.BLOCKED,
        VerificationStatus.FORMALLY_CHECKED,
        VerificationStatus.INDEPENDENTLY_CHECKED,
        VerificationStatus.REFUTED,
    },
    VerificationStatus.FORMALLY_CHECKED: {
        VerificationStatus.INDEPENDENTLY_CHECKED,
        VerificationStatus.REFUTED,
    },
    VerificationStatus.INDEPENDENTLY_CHECKED: {
        VerificationStatus.REFUTED,
    },
    VerificationStatus.REFUTED: set(),
}


class ClaimLifecycle:
    """Applies claim state transitions with repository-level atomic compare-and-append."""

    def __init__(self, ledger: EvidenceLedger) -> None:
        if not isinstance(ledger, EvidenceLedger):
            raise TypeError("ledger must be an EvidenceLedger")
        self._ledger = ledger
        self._lock = RLock()

    def create(
        self,
        record: EvidenceRecord,
        idempotency_key: str,
    ) -> AppendResult:
        if not isinstance(record, EvidenceRecord):
            raise TypeError("record must be an EvidenceRecord")
        key = self._validate_key(idempotency_key)
        with self._lock:
            if self._ledger.get_by_idempotency_key(key) is not None:
                return self._ledger.append(record, key)
            if record.status not in _INITIAL_STATUSES:
                raise InvalidClaimTransition(
                    "a claim must start in OPEN, BLOCKED, or CONDITIONAL status"
                )
            if any(event.record.claim_id == record.claim_id for event in self._ledger.events()):
                raise ClaimAlreadyExists(f"claim_id already exists: {record.claim_id}")
            try:
                return self._ledger.append_if_current(record, key, None)
            except ClaimConcurrencyConflict as exc:
                raise ClaimAlreadyExists(f"claim_id already exists: {record.claim_id}") from exc

    def transition(
        self,
        record: EvidenceRecord,
        idempotency_key: str,
        attestations: Sequence[VerificationAttestation] = (),
    ) -> AppendResult:
        if not isinstance(record, EvidenceRecord):
            raise TypeError("record must be an EvidenceRecord")
        key = self._validate_key(idempotency_key)
        with self._lock:
            if self._ledger.get_by_idempotency_key(key) is not None:
                return self._ledger.append(record, key, attestations)
            previous_event = next(
                (event for event in reversed(self._ledger.events())
                 if event.record.claim_id == record.claim_id),
                None,
            )
            if previous_event is None:
                raise ClaimNotFound(f"claim_id does not exist: {record.claim_id}")
            previous = previous_event.record
            if record.claim_hash != previous.claim_hash:
                raise ClaimIdentityChanged(
                    "claim identity changed; create a new claim identifier for a different proposition"
                )
            allowed = _ALLOWED_TRANSITIONS[previous.status]
            if record.status not in allowed:
                raise InvalidClaimTransition(
                    f"transition {previous.status.value} -> {record.status.value} is not permitted"
                )
            try:
                return self._ledger.append_if_current(
                    record, key, previous_event.event_hash, attestations
                )
            except ClaimConcurrencyConflict as exc:
                raise ConcurrentClaimUpdate(
                    f"claim {record.claim_id} changed before this transition was committed"
                ) from exc

    @staticmethod
    def _validate_key(value: str) -> str:
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            raise ValueError("idempotency_key must be non-empty text without NUL")
        return value.strip()
