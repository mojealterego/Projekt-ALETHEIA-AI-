from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from aletheia.domain.evidence import EvidenceRecord


class AppendDisposition(StrEnum):
    CREATED = "CREATED"
    REPLAYED = "REPLAYED"


@dataclass(frozen=True, slots=True)
class AppendResult:
    record_hash: str
    disposition: AppendDisposition
    sequence: int


class IdempotencyConflict(RuntimeError):
    """An idempotency key was reused for a different immutable event."""


class EvidenceRepository(Protocol):
    def append(self, record: EvidenceRecord, idempotency_key: str) -> AppendResult:
        ...

    def get_by_idempotency_key(self, idempotency_key: str) -> AppendResult | None:
        ...

    def list_records(self) -> tuple[EvidenceRecord, ...]:
        ...
