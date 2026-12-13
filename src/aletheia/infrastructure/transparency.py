from __future__ import annotations

from threading import RLock

from aletheia.application.transparency import AnchorAppendDisposition
from aletheia.domain.transparency import (
    AnchorKeyring,
    GENESIS_ANCHOR_HASH,
    RootCheckpoint,
    verify_root_chain,
)


class InvalidRootCheckpointSignature(RuntimeError):
    """A root checkpoint failed cryptographic signature verification."""


class AnchorReplayConflict(RuntimeError):
    """An existing anchor sequence was replayed with different signed content."""


class AnchorSequenceGap(RuntimeError):
    """A checkpoint skipped one or more expected anchor sequence values."""


class AnchorChainConflict(RuntimeError):
    """A checkpoint does not extend the latest trusted anchor chain."""


class AnchorLedgerRegression(RuntimeError):
    """A checkpoint points to an earlier evidence-ledger sequence."""


class InMemoryAnchorRepository:
    """Deterministic local transparency-log simulator for offline tests and development."""

    def __init__(self, keyring: AnchorKeyring) -> None:
        if not isinstance(keyring, AnchorKeyring):
            raise TypeError("keyring must be an AnchorKeyring")
        self._keyring = keyring
        self._checkpoints: list[RootCheckpoint] = []
        self._lock = RLock()

    def latest(self) -> RootCheckpoint | None:
        with self._lock:
            return self._checkpoints[-1] if self._checkpoints else None

    def get(self, anchor_sequence: int) -> RootCheckpoint | None:
        if not isinstance(anchor_sequence, int) or isinstance(anchor_sequence, bool) or anchor_sequence < 1:
            raise ValueError("anchor_sequence must be a positive integer")
        with self._lock:
            if anchor_sequence > len(self._checkpoints):
                return None
            return self._checkpoints[anchor_sequence - 1]

    def list_checkpoints(self) -> tuple[RootCheckpoint, ...]:
        with self._lock:
            return tuple(self._checkpoints)

    def append(self, checkpoint: RootCheckpoint) -> AnchorAppendDisposition:
        if not isinstance(checkpoint, RootCheckpoint):
            raise TypeError("checkpoint must be a RootCheckpoint")
        with self._lock:
            if not checkpoint.verify(self._keyring):
                raise InvalidRootCheckpointSignature("root checkpoint signature is invalid")
            if checkpoint.anchor_sequence <= len(self._checkpoints):
                existing = self._checkpoints[checkpoint.anchor_sequence - 1]
                if existing.checkpoint_hash == checkpoint.checkpoint_hash:
                    return AnchorAppendDisposition.REPLAYED
                raise AnchorReplayConflict("anchor sequence was already used by different content")
            expected_sequence = len(self._checkpoints) + 1
            if checkpoint.anchor_sequence != expected_sequence:
                raise AnchorSequenceGap(
                    f"expected anchor sequence {expected_sequence}, got {checkpoint.anchor_sequence}"
                )
            latest = self._checkpoints[-1] if self._checkpoints else None
            expected_previous = GENESIS_ANCHOR_HASH if latest is None else latest.checkpoint_hash
            if checkpoint.previous_anchor_hash != expected_previous:
                raise AnchorChainConflict("checkpoint does not extend the latest anchor hash")
            if latest is not None:
                if checkpoint.ledger_sequence < latest.ledger_sequence:
                    raise AnchorLedgerRegression("checkpoint ledger sequence moved backwards")
                if checkpoint.issued_at <= latest.issued_at:
                    raise AnchorChainConflict("checkpoint timestamp must increase strictly")
            self._checkpoints.append(checkpoint)
            return AnchorAppendDisposition.CREATED

    def verify_all(self) -> str:
        with self._lock:
            return verify_root_chain(tuple(self._checkpoints), self._keyring)
