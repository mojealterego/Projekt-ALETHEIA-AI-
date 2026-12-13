from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from aletheia.domain.transparency import RootCheckpoint


class AnchorAppendDisposition(StrEnum):
    CREATED = "CREATED"
    REPLAYED = "REPLAYED"


class AnchorRepository(Protocol):
    def latest(self) -> RootCheckpoint | None:
        raise NotImplementedError  # pragma: no cover - structural Protocol method

    def append(self, checkpoint: RootCheckpoint) -> AnchorAppendDisposition:
        raise NotImplementedError  # pragma: no cover - structural Protocol method

    def get(self, anchor_sequence: int) -> RootCheckpoint | None:
        raise NotImplementedError  # pragma: no cover - structural Protocol method

    def list_checkpoints(self) -> tuple[RootCheckpoint, ...]:
        raise NotImplementedError  # pragma: no cover - structural Protocol method


@dataclass(frozen=True, slots=True)
class AnchorPublication:
    checkpoint: RootCheckpoint
    disposition: AnchorAppendDisposition


class TransparencyAnchoringService:
    """Build and append a signed root checkpoint without owning key material or transport."""

    def __init__(self, repository: AnchorRepository) -> None:
        required = ("latest", "append", "get", "list_checkpoints")
        if any(not callable(getattr(repository, name, None)) for name in required):
            raise TypeError("repository does not implement the anchor repository contract")
        self._repository = repository

    def publish(
        self,
        *,
        ledger_sequence: int,
        ledger_root_hash: str,
        ledger_head_hash: str,
        key_id: str,
        issued_at: datetime,
        signing_private_key: bytes,
    ) -> AnchorPublication:
        latest = self._repository.latest()
        sequence = 1 if latest is None else latest.anchor_sequence + 1
        previous_hash = "0" * 64 if latest is None else latest.checkpoint_hash
        checkpoint = RootCheckpoint.issue(
            anchor_sequence=sequence,
            ledger_sequence=ledger_sequence,
            ledger_root_hash=ledger_root_hash,
            ledger_head_hash=ledger_head_hash,
            previous_anchor_hash=previous_hash,
            key_id=key_id,
            issued_at=issued_at,
            signing_private_key=signing_private_key,
        )
        disposition = self._repository.append(checkpoint)
        return AnchorPublication(checkpoint=checkpoint, disposition=disposition)

    def append_existing(self, checkpoint: RootCheckpoint) -> AnchorPublication:
        """Retry one exact checkpoint after an ambiguous transport result."""
        if not isinstance(checkpoint, RootCheckpoint):
            raise TypeError("checkpoint must be a RootCheckpoint")
        disposition = self._repository.append(checkpoint)
        return AnchorPublication(checkpoint=checkpoint, disposition=disposition)
