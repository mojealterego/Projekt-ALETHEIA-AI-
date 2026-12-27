from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum
import hashlib
import re
from typing import Protocol

from aletheia.domain.transparency import (
    AnchorKeyring,
    GENESIS_ANCHOR_HASH,
    RootCheckpoint,
    verify_root_chain,
)
from aletheia.domain.witness import (
    MERKLE_EMPTY_ROOT,
    WitnessReceipt,
    WitnessReceiptError,
    WitnessTrustRegistry,
)


_ERROR_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


class WitnessTransportError(RuntimeError):
    """Sanitized transport failure; raw response bodies and credentials must never be attached."""

    def __init__(self, code: str, *, retryable: bool) -> None:
        if not isinstance(code, str) or _ERROR_CODE.fullmatch(code) is None:
            raise ValueError("transport error code must be a short uppercase identifier")
        self.code = code
        self.retryable = bool(retryable)
        super().__init__(code)


class WitnessCheckpointOrderError(RuntimeError):
    """The queued checkpoint does not directly extend the last witnessed root."""


class WitnessOutboxIntegrityError(RuntimeError):
    """The durable witness outbox is inconsistent or no longer safe to use."""


class WitnessLocalHistoryIntegrityError(WitnessOutboxIntegrityError):
    """A previously persisted witness receipt or tree-head history failed verification."""


class WitnessCheckpointIntegrityError(RuntimeError):
    """A checkpoint is not signed by the configured trusted ledger keyring or chain."""


class WitnessPublicationState(StrEnum):
    IDLE = "IDLE"
    DELIVERED = "DELIVERED"
    RETRY_SCHEDULED = "RETRY_SCHEDULED"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class WitnessTreeHead:
    witness_id: str
    tree_size: int
    root_hash: str
    updated_at: datetime
    checkpoint: RootCheckpoint
    receipt: WitnessReceipt


@dataclass(frozen=True, slots=True)
class WitnessOutboxItem:
    witness_id: str
    idempotency_key: str
    checkpoint: RootCheckpoint
    attempts: int
    lease_token: str


@dataclass(frozen=True, slots=True)
class WitnessPublicationResult:
    state: WitnessPublicationState
    witness_id: str | None = None
    idempotency_key: str | None = None
    attempts: int = 0
    receipt: WitnessReceipt | None = None
    error_code: str | None = None
    next_attempt_at: datetime | None = None


class WitnessOutbox(Protocol):
    def enqueue(
        self,
        witness_id: str,
        checkpoint: RootCheckpoint,
        idempotency_key: str,
        created_at: datetime,
    ) -> None:
        raise NotImplementedError  # pragma: no cover - structural Protocol method

    def get_tree_head(self, witness_id: str) -> WitnessTreeHead | None:
        raise NotImplementedError  # pragma: no cover - structural Protocol method

    def list_tree_heads(self, witness_id: str) -> tuple[WitnessTreeHead, ...]:
        raise NotImplementedError  # pragma: no cover - structural Protocol method

    def retry_failed(self, witness_id: str, idempotency_key: str, now: datetime) -> bool:
        raise NotImplementedError  # pragma: no cover - structural Protocol method

    def claim_next(
        self,
        witness_id: str,
        now: datetime,
        lease_seconds: int,
    ) -> WitnessOutboxItem | None:
        raise NotImplementedError  # pragma: no cover - structural Protocol method

    def mark_delivered(
        self,
        item: WitnessOutboxItem,
        receipt: WitnessReceipt,
        delivered_at: datetime,
    ) -> None:
        raise NotImplementedError  # pragma: no cover - structural Protocol method

    def schedule_retry(
        self,
        item: WitnessOutboxItem,
        next_attempt_at: datetime,
        error_code: str,
        updated_at: datetime,
    ) -> None:
        raise NotImplementedError  # pragma: no cover - structural Protocol method

    def mark_failed(self, item: WitnessOutboxItem, error_code: str, failed_at: datetime) -> None:
        raise NotImplementedError  # pragma: no cover - structural Protocol method


class TransparencyWitness(Protocol):
    def submit(
        self,
        checkpoint: RootCheckpoint,
        *,
        idempotency_key: str,
        previous_tree_size: int,
        previous_tree_root_hash: str,
        timeout_seconds: float,
    ) -> WitnessReceipt:
        raise NotImplementedError  # pragma: no cover - structural Protocol method


class WitnessPublicationService:
    """Offline-first publisher with a durable outbox and independently verified receipts."""

    def __init__(
        self,
        outbox: WitnessOutbox,
        transport: TransparencyWitness,
        trust_registry: WitnessTrustRegistry,
        checkpoint_keyring: AnchorKeyring,
    ) -> None:
        required_outbox = (
            "enqueue",
            "get_tree_head",
            "list_tree_heads",
            "retry_failed",
            "claim_next",
            "mark_delivered",
            "schedule_retry",
            "mark_failed",
        )
        if any(not callable(getattr(outbox, name, None)) for name in required_outbox):
            raise TypeError("outbox does not implement the witness outbox contract")
        if not callable(getattr(transport, "submit", None)):
            raise TypeError("transport does not implement the transparency witness contract")
        if not isinstance(trust_registry, WitnessTrustRegistry):
            raise TypeError("trust_registry must be a WitnessTrustRegistry")
        if not isinstance(checkpoint_keyring, AnchorKeyring):
            raise TypeError("checkpoint_keyring must be an AnchorKeyring")
        self._outbox = outbox
        self._transport = transport
        self._trust_registry = trust_registry
        self._checkpoint_keyring = checkpoint_keyring

    def _verify_checkpoint_signature(self, checkpoint: RootCheckpoint) -> None:
        try:
            if not checkpoint.verify(self._checkpoint_keyring):
                raise WitnessCheckpointIntegrityError("root checkpoint signature is invalid")
        except WitnessCheckpointIntegrityError:
            raise
        except (TypeError, ValueError, RuntimeError) as exc:
            raise WitnessCheckpointIntegrityError("root checkpoint signing key is not trusted") from exc

    def _verify_checkpoint_chain(self, checkpoints: tuple[RootCheckpoint, ...]) -> None:
        try:
            verify_root_chain(checkpoints, self._checkpoint_keyring)
        except (TypeError, ValueError, RuntimeError) as exc:
            raise WitnessCheckpointIntegrityError("root checkpoint chain failed verification") from exc

    @staticmethod
    def idempotency_key(witness_id: str, checkpoint: RootCheckpoint) -> str:
        if not isinstance(witness_id, str) or not witness_id.strip() or "\x00" in witness_id:
            raise ValueError("witness_id must be non-empty text without NUL")
        if not isinstance(checkpoint, RootCheckpoint):
            raise TypeError("checkpoint must be a RootCheckpoint")
        payload = (
            b"ALETHEIA_WITNESS_OUTBOX_V1\x00"
            + witness_id.strip().encode("utf-8")
            + b"\x00"
            + checkpoint.checkpoint_hash.encode("ascii")
        )
        return hashlib.sha256(payload).hexdigest()

    def enqueue(
        self,
        witness_id: str,
        checkpoint: RootCheckpoint,
        *,
        created_at: datetime,
    ) -> str:
        key = self.idempotency_key(witness_id, checkpoint)
        self._verify_checkpoint_signature(checkpoint)
        timestamp = self._normalize_time(created_at, "created_at")
        self._outbox.enqueue(witness_id.strip(), checkpoint, key, timestamp)
        return key

    def retry_failed(
        self,
        witness_id: str,
        idempotency_key: str,
        *,
        now: datetime,
    ) -> bool:
        normalized_witness = witness_id.strip() if isinstance(witness_id, str) else ""
        if not normalized_witness or "\x00" in normalized_witness:
            raise ValueError("witness_id must be non-empty text without NUL")
        if not isinstance(idempotency_key, str) or re.fullmatch(r"[0-9a-f]{64}", idempotency_key) is None:
            raise ValueError("idempotency_key must be a lowercase SHA-256 digest")
        timestamp = self._normalize_time(now, "now")
        return self._outbox.retry_failed(normalized_witness, idempotency_key, timestamp)

    @staticmethod
    def _normalize_time(value: datetime, field: str) -> datetime:
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"{field} must be a timezone-aware datetime")
        return value.astimezone(timezone.utc)

    @staticmethod
    def _validate_limits(
        lease_seconds: int,
        timeout_seconds: float,
        max_attempts: int,
        base_delay_seconds: int,
        max_delay_seconds: int,
    ) -> None:
        if not isinstance(lease_seconds, int) or isinstance(lease_seconds, bool) or lease_seconds < 1:
            raise ValueError("lease_seconds must be a positive integer")
        if (
            not isinstance(timeout_seconds, (int, float))
            or isinstance(timeout_seconds, bool)
            or timeout_seconds <= 0
            or timeout_seconds > 120
        ):
            raise ValueError("timeout_seconds must be in the range (0, 120]")
        if not isinstance(max_attempts, int) or isinstance(max_attempts, bool) or not 1 <= max_attempts <= 100:
            raise ValueError("max_attempts must be between 1 and 100")
        if (
            not isinstance(base_delay_seconds, int)
            or isinstance(base_delay_seconds, bool)
            or base_delay_seconds < 1
        ):
            raise ValueError("base_delay_seconds must be a positive integer")
        if (
            not isinstance(max_delay_seconds, int)
            or isinstance(max_delay_seconds, bool)
            or max_delay_seconds < base_delay_seconds
            or max_delay_seconds > 86400
        ):
            raise ValueError("max_delay_seconds must be >= base_delay_seconds and <= 86400")

    def process_one(
        self,
        witness_id: str,
        *,
        now: datetime,
        lease_seconds: int = 30,
        timeout_seconds: float = 10.0,
        max_attempts: int = 8,
        base_delay_seconds: int = 2,
        max_delay_seconds: int = 300,
    ) -> WitnessPublicationResult:
        normalized_time = self._normalize_time(now, "now")
        if not isinstance(witness_id, str) or not witness_id.strip() or "\x00" in witness_id:
            raise ValueError("witness_id must be non-empty text without NUL")
        self._validate_limits(
            lease_seconds,
            timeout_seconds,
            max_attempts,
            base_delay_seconds,
            max_delay_seconds,
        )
        normalized_witness = witness_id.strip()
        item = self._outbox.claim_next(normalized_witness, normalized_time, lease_seconds)
        if item is None:
            return WitnessPublicationResult(WitnessPublicationState.IDLE, witness_id=normalized_witness)

        try:
            try:
                history = self._outbox.list_tree_heads(normalized_witness)
                previous_size = 0
                previous_root = MERKLE_EMPTY_ROOT
                for historical_head in history:
                    if historical_head.witness_id != normalized_witness:
                        raise WitnessReceiptError("stored witness history identity mismatch")
                    if historical_head.tree_size <= previous_size:
                        raise WitnessReceiptError("stored witness tree size is not strictly increasing")
                    if historical_head.checkpoint.checkpoint_hash != historical_head.receipt.checkpoint_hash:
                        raise WitnessReceiptError("stored witness receipt checkpoint mismatch")
                    historical_head.receipt.verify(
                        historical_head.checkpoint,
                        self._trust_registry,
                        known_tree_size=previous_size,
                        known_tree_root_hash=previous_root,
                    )
                    previous_size = historical_head.tree_size
                    previous_root = historical_head.root_hash

                latest = self._outbox.get_tree_head(normalized_witness)
                if history and latest != history[-1]:
                    raise WitnessReceiptError("stored witness tree head differs from delivered receipt history")
                if not history and latest is not None:
                    raise WitnessReceiptError("stored witness tree head exists without delivered receipt history")
            except WitnessOutboxIntegrityError:
                raise
            except (WitnessReceiptError, ValueError, TypeError) as exc:
                raise WitnessLocalHistoryIntegrityError(
                    "previously stored witness receipt history failed verification"
                ) from exc

            if history:
                previous_checkpoint = history[-1].checkpoint
                if (
                    item.checkpoint.anchor_sequence != previous_checkpoint.anchor_sequence + 1
                    or item.checkpoint.previous_anchor_hash != previous_checkpoint.checkpoint_hash
                ):
                    raise WitnessCheckpointOrderError(
                        "checkpoint does not directly extend the last witnessed root"
                    )
            else:
                if (
                    item.checkpoint.anchor_sequence != 1
                    or item.checkpoint.previous_anchor_hash != GENESIS_ANCHOR_HASH
                ):
                    raise WitnessCheckpointOrderError(
                        "the first witnessed checkpoint must be the ledger genesis root"
                    )

            self._verify_checkpoint_chain(
                tuple(head.checkpoint for head in history) + (item.checkpoint,)
            )

            receipt = self._transport.submit(
                item.checkpoint,
                idempotency_key=item.idempotency_key,
                previous_tree_size=previous_size,
                previous_tree_root_hash=previous_root,
                timeout_seconds=float(timeout_seconds),
            )
            if not isinstance(receipt, WitnessReceipt):
                raise WitnessReceiptError("witness transport returned a non-receipt object")
            if receipt.witness_id != normalized_witness:
                raise WitnessReceiptError("witness receipt identity does not match the outbox target")
            receipt.verify(
                item.checkpoint,
                self._trust_registry,
                known_tree_size=previous_size,
                known_tree_root_hash=previous_root,
            )
            self._outbox.mark_delivered(item, receipt, normalized_time)
            return WitnessPublicationResult(
                WitnessPublicationState.DELIVERED,
                witness_id=normalized_witness,
                idempotency_key=item.idempotency_key,
                attempts=item.attempts,
                receipt=receipt,
            )
        except WitnessCheckpointIntegrityError:
            self._outbox.mark_failed(item, "INVALID_ROOT_CHECKPOINT", normalized_time)
            return WitnessPublicationResult(
                WitnessPublicationState.FAILED,
                witness_id=normalized_witness,
                idempotency_key=item.idempotency_key,
                attempts=item.attempts,
                error_code="INVALID_ROOT_CHECKPOINT",
            )
        except WitnessCheckpointOrderError:
            self._outbox.mark_failed(item, "CHECKPOINT_CHAIN_CONFLICT", normalized_time)
            return WitnessPublicationResult(
                WitnessPublicationState.FAILED,
                witness_id=normalized_witness,
                idempotency_key=item.idempotency_key,
                attempts=item.attempts,
                error_code="CHECKPOINT_CHAIN_CONFLICT",
            )
        except WitnessOutboxIntegrityError:
            self._outbox.mark_failed(item, "LOCAL_HISTORY_INVALID", normalized_time)
            return WitnessPublicationResult(
                WitnessPublicationState.FAILED,
                witness_id=normalized_witness,
                idempotency_key=item.idempotency_key,
                attempts=item.attempts,
                error_code="LOCAL_HISTORY_INVALID",
            )
        except WitnessTransportError as exc:
            if not exc.retryable or item.attempts >= max_attempts:
                self._outbox.mark_failed(item, exc.code, normalized_time)
                return WitnessPublicationResult(
                    WitnessPublicationState.FAILED,
                    witness_id=normalized_witness,
                    idempotency_key=item.idempotency_key,
                    attempts=item.attempts,
                    error_code=exc.code,
                )
            delay = min(base_delay_seconds * (2 ** min(item.attempts - 1, 16)), max_delay_seconds)
            next_attempt = normalized_time + timedelta(seconds=delay)
            self._outbox.schedule_retry(item, next_attempt, exc.code, normalized_time)
            return WitnessPublicationResult(
                WitnessPublicationState.RETRY_SCHEDULED,
                witness_id=normalized_witness,
                idempotency_key=item.idempotency_key,
                attempts=item.attempts,
                error_code=exc.code,
                next_attempt_at=next_attempt,
            )
        except (WitnessReceiptError, ValueError, TypeError):
            self._outbox.mark_failed(item, "INVALID_RECEIPT", normalized_time)
            return WitnessPublicationResult(
                WitnessPublicationState.FAILED,
                witness_id=normalized_witness,
                idempotency_key=item.idempotency_key,
                attempts=item.attempts,
                error_code="INVALID_RECEIPT",
            )
