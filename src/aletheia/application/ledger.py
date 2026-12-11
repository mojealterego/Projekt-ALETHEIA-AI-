from __future__ import annotations

from typing import Sequence

from aletheia.application.ports import AppendResult, EvidenceRepository
from aletheia.application.verification_policy import VerificationPolicy
from aletheia.domain.attestation import VerificationAttestation
from aletheia.domain.evidence import EvidenceRecord
from aletheia.domain.event import EvidenceEvent, decode_audit_export, encode_audit_export


class EvidenceLedger:
    """Application boundary for append-only evidence persistence."""

    def __init__(
        self, repository: EvidenceRepository, verification_policy: VerificationPolicy | None = None
    ) -> None:
        self._repository = repository
        self._verification_policy = verification_policy or VerificationPolicy()

    def append(
        self,
        record: EvidenceRecord,
        idempotency_key: str,
        attestations: Sequence[VerificationAttestation] = (),
    ) -> AppendResult:
        if not isinstance(record, EvidenceRecord):
            raise TypeError("record must be an EvidenceRecord")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key must be a non-empty string")
        if "\x00" in idempotency_key:
            raise ValueError("idempotency_key must not contain NUL characters")
        authorized_record = self._verification_policy.authorize_for_append(record, attestations)
        return self._repository.append(authorized_record, idempotency_key.strip())

    def append_if_current(
        self,
        record: EvidenceRecord,
        idempotency_key: str,
        expected_previous_event_hash: str | None,
        attestations: Sequence[VerificationAttestation] = (),
    ) -> AppendResult:
        if not isinstance(record, EvidenceRecord):
            raise TypeError("record must be an EvidenceRecord")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key must be a non-empty string")
        if "\x00" in idempotency_key:
            raise ValueError("idempotency_key must not contain NUL characters")
        authorized_record = self._verification_policy.authorize_for_append(record, attestations)
        return self._repository.compare_and_append(
            authorized_record,
            idempotency_key.strip(),
            record.claim_id,
            expected_previous_event_hash,
        )

    def get_by_idempotency_key(self, idempotency_key: str) -> AppendResult | None:
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key must be a non-empty string")
        return self._repository.get_by_idempotency_key(idempotency_key.strip())

    def records(self) -> tuple[EvidenceRecord, ...]:
        records = self._repository.list_records()
        for record in records:
            self._verification_policy.verify_persisted_record(record)
        return records

    def events(self) -> tuple[EvidenceEvent, ...]:
        events = self._repository.list_events()
        for event in events:
            self._verification_policy.verify_persisted_record(event.record)
        return events

    def export_audit(self) -> str:
        return encode_audit_export(self.events())

    @staticmethod
    def verify_audit_export(payload: str) -> tuple[EvidenceEvent, ...]:
        return decode_audit_export(payload)
