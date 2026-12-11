from __future__ import annotations

from aletheia.application.ports import AppendResult, EvidenceRepository
from aletheia.domain.evidence import EvidenceRecord


class EvidenceLedger:
    """Application boundary for append-only evidence persistence."""

    def __init__(self, repository: EvidenceRepository) -> None:
        self._repository = repository

    def append(self, record: EvidenceRecord, idempotency_key: str) -> AppendResult:
        if not isinstance(record, EvidenceRecord):
            raise TypeError("record must be an EvidenceRecord")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key must be a non-empty string")
        if "\x00" in idempotency_key:
            raise ValueError("idempotency_key must not contain NUL characters")
        return self._repository.append(record, idempotency_key.strip())

    def get_by_idempotency_key(self, idempotency_key: str) -> AppendResult | None:
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key must be a non-empty string")
        return self._repository.get_by_idempotency_key(idempotency_key.strip())

    def records(self) -> tuple[EvidenceRecord, ...]:
        return self._repository.list_records()
