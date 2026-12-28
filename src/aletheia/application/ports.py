from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from aletheia.domain.evidence import EvidenceRecord
from aletheia.domain.git_snapshot import GitRepositorySnapshot


class AppendDisposition(StrEnum):
    CREATED = "CREATED"
    REPLAYED = "REPLAYED"


@dataclass(frozen=True, slots=True)
class AppendResult:
    record_hash: str
    disposition: AppendDisposition
    sequence: int
    previous_event_hash: str
    event_hash: str


class IdempotencyConflict(RuntimeError):
    """An idempotency key was reused for a different immutable event."""


class ClaimConcurrencyConflict(RuntimeError):
    """The claim head changed before an atomic compare-and-append."""


class ArtifactStore(Protocol):
    """Content-addressed durable store for verified external source artifacts."""

    def put_if_absent(self, sha256_digest: str, content: bytes) -> None:
        raise NotImplementedError  # pragma: no cover - structural Protocol method

    def get(self, sha256_digest: str) -> bytes | None:
        raise NotImplementedError  # pragma: no cover - structural Protocol method


class RepositorySnapshotSource(Protocol):
    """Authenticated adapter that returns a complete pinned Git tree and selected raw blobs."""

    def fetch_snapshot(
        self,
        owner: str,
        repository: str,
        commit_sha: str,
        include_paths: tuple[str, ...],
    ) -> GitRepositorySnapshot:
        raise NotImplementedError  # pragma: no cover - structural Protocol method


class EvidenceRepository(Protocol):
    def append(self, record: EvidenceRecord, idempotency_key: str) -> AppendResult:
        raise NotImplementedError  # pragma: no cover - structural Protocol method

    def compare_and_append(
        self,
        record: EvidenceRecord,
        idempotency_key: str,
        claim_id: str,
        expected_previous_event_hash: str | None,
    ) -> AppendResult:
        raise NotImplementedError  # pragma: no cover - structural Protocol method

    def get_by_idempotency_key(self, idempotency_key: str) -> AppendResult | None:
        raise NotImplementedError  # pragma: no cover - structural Protocol method

    def list_records(self) -> tuple[EvidenceRecord, ...]:
        raise NotImplementedError  # pragma: no cover - structural Protocol method

    def list_events(self):
        raise NotImplementedError  # pragma: no cover - structural Protocol method
