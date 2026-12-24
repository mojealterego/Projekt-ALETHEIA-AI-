from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import StrEnum
import hashlib
import json
import re
from threading import RLock
from typing import Any, Iterable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


ANCHOR_FORMAT = "aletheia-transparency-root"
ANCHOR_VERSION = 1
GENESIS_ANCHOR_HASH = "0" * 64
_HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_SIGNATURE_PATTERN = re.compile(r"^[0-9a-f]{128}$")


class AnchorKeyStatus(StrEnum):
    ACTIVE = "ACTIVE"
    RETIRED = "RETIRED"
    REVOKED = "REVOKED"


class AnchorKeyError(RuntimeError):
    """Base error for trusted root-anchor signing keys."""


class UnknownAnchorKey(AnchorKeyError):
    """The checkpoint references a key absent from the trusted keyring."""


class RevokedAnchorKey(AnchorKeyError):
    """The checkpoint was signed with a revoked key."""


class AnchorKeyLifecycleError(AnchorKeyError):
    """A key lifecycle transition is invalid or outside its validity interval."""


def _required_text(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{field} must be non-empty text without NUL")
    return value.strip()


def _valid_hash(value: str, field: str) -> str:
    if not isinstance(value, str) or _HASH_PATTERN.fullmatch(value) is None:
        raise ValueError(f"{field} must be a lowercase SHA-256 hex digest")
    return value


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be a timezone-aware datetime")
    return value.astimezone(timezone.utc)


def _timestamp(value: datetime) -> str:
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _canonical(value: dict[str, Any]) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


@dataclass(frozen=True, slots=True)
class AnchorKey:
    key_id: str
    public_key: bytes
    status: AnchorKeyStatus
    activated_at: datetime
    retired_at: datetime | None = None
    revoked_at: datetime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "key_id", _required_text(self.key_id, "key_id"))
        if not isinstance(self.public_key, bytes) or len(self.public_key) != 32:
            raise ValueError("Ed25519 public key must contain exactly 32 raw bytes")
        try:
            object.__setattr__(self, "status", AnchorKeyStatus(self.status))
        except ValueError as exc:
            raise ValueError("unsupported anchor key status") from exc
        activated_at = _utc(self.activated_at, "activated_at")
        object.__setattr__(self, "activated_at", activated_at)
        retired_at = None if self.retired_at is None else _utc(self.retired_at, "retired_at")
        revoked_at = None if self.revoked_at is None else _utc(self.revoked_at, "revoked_at")
        if retired_at is not None and retired_at < activated_at:
            raise ValueError("retired_at cannot precede activated_at")
        if revoked_at is not None and revoked_at < activated_at:
            raise ValueError("revoked_at cannot precede activated_at")
        if self.status is AnchorKeyStatus.ACTIVE and (retired_at is not None or revoked_at is not None):
            raise ValueError("an active key cannot have retired_at or revoked_at")
        if self.status is AnchorKeyStatus.RETIRED and (retired_at is None or revoked_at is not None):
            raise ValueError("a retired key requires retired_at and cannot have revoked_at")
        if self.status is AnchorKeyStatus.REVOKED and revoked_at is None:
            raise ValueError("a revoked key requires revoked_at")
        if retired_at is not None and revoked_at is not None and revoked_at < retired_at:
            raise ValueError("revoked_at cannot precede retired_at")
        object.__setattr__(self, "retired_at", retired_at)
        object.__setattr__(self, "revoked_at", revoked_at)


class AnchorKeyring:
    """Thread-safe public-key registry; private signing keys never enter this object."""

    def __init__(self, keys: Iterable[AnchorKey] = ()) -> None:
        self._lock = RLock()
        self._keys: dict[str, AnchorKey] = {}
        for key in keys:
            self.add(key)

    def add(self, key: AnchorKey) -> None:
        if not isinstance(key, AnchorKey):
            raise TypeError("key must be an AnchorKey")
        with self._lock:
            if key.key_id in self._keys:
                raise ValueError("anchor key id already exists")
            if key.status is AnchorKeyStatus.ACTIVE and any(
                candidate.status is AnchorKeyStatus.ACTIVE for candidate in self._keys.values()
            ):
                raise AnchorKeyLifecycleError("only one anchor signing key may be active")
            self._keys[key.key_id] = key

    def active_key_id(self) -> str:
        with self._lock:
            active = [key.key_id for key in self._keys.values() if key.status is AnchorKeyStatus.ACTIVE]
            if len(active) != 1:
                raise AnchorKeyLifecycleError("exactly one active anchor signing key is required")
            return active[0]

    def rotate(self, key_id: str, public_key: bytes, activated_at: datetime) -> None:
        normalized_id = _required_text(key_id, "key_id")
        at = _utc(activated_at, "activated_at")
        new_key = AnchorKey(normalized_id, public_key, AnchorKeyStatus.ACTIVE, at)
        with self._lock:
            if normalized_id in self._keys:
                raise ValueError("anchor key id already exists")
            active_keys = [key for key in self._keys.values() if key.status is AnchorKeyStatus.ACTIVE]
            if len(active_keys) != 1:
                raise AnchorKeyLifecycleError("exactly one active anchor signing key is required for rotation")
            current = active_keys[0]
            if at <= current.activated_at:
                raise AnchorKeyLifecycleError("new key activation must follow current key activation")
            self._keys[current.key_id] = replace(
                current,
                status=AnchorKeyStatus.RETIRED,
                retired_at=at,
            )
            self._keys[normalized_id] = new_key

    def activate_recovery_key(
        self,
        key_id: str,
        public_key: bytes,
        activated_at: datetime,
    ) -> None:
        """Restore signing capability after revocation without revalidating revoked history."""
        normalized_id = _required_text(key_id, "key_id")
        at = _utc(activated_at, "activated_at")
        recovery_key = AnchorKey(normalized_id, public_key, AnchorKeyStatus.ACTIVE, at)
        with self._lock:
            if normalized_id in self._keys:
                raise ValueError("anchor key id already exists")
            if any(key.status is AnchorKeyStatus.ACTIVE for key in self._keys.values()):
                raise AnchorKeyLifecycleError(
                    "recovery key activation is allowed only when no key is active"
                )
            lifecycle_times = [
                timestamp
                for key in self._keys.values()
                for timestamp in (key.activated_at, key.retired_at, key.revoked_at)
                if timestamp is not None
            ]
            if lifecycle_times and at <= max(lifecycle_times):
                raise AnchorKeyLifecycleError(
                    "recovery key activation must follow the latest key lifecycle event"
                )
            self._keys[normalized_id] = recovery_key

    def revoke(self, key_id: str, revoked_at: datetime) -> None:
        normalized_id = _required_text(key_id, "key_id")
        at = _utc(revoked_at, "revoked_at")
        with self._lock:
            current = self._keys.get(normalized_id)
            if current is None:
                raise UnknownAnchorKey(normalized_id)
            if current.status is AnchorKeyStatus.REVOKED:
                raise AnchorKeyLifecycleError("anchor key is already revoked")
            if at < current.activated_at:
                raise AnchorKeyLifecycleError("revocation cannot precede key activation")
            if current.retired_at is not None and at < current.retired_at:
                raise AnchorKeyLifecycleError("revocation cannot precede key retirement")
            self._keys[normalized_id] = replace(
                current,
                status=AnchorKeyStatus.REVOKED,
                revoked_at=at,
            )

    def verification_key(self, key_id: str, issued_at: datetime) -> bytes:
        normalized_id = _required_text(key_id, "key_id")
        at = _utc(issued_at, "issued_at")
        with self._lock:
            key = self._keys.get(normalized_id)
            if key is None:
                raise UnknownAnchorKey(normalized_id)
            if key.status is AnchorKeyStatus.REVOKED:
                raise RevokedAnchorKey(normalized_id)
            if at < key.activated_at:
                raise AnchorKeyLifecycleError("checkpoint predates signing key activation")
            if key.status is AnchorKeyStatus.RETIRED and at > key.retired_at:
                raise AnchorKeyLifecycleError("checkpoint postdates signing key retirement")
            return key.public_key

    def get(self, key_id: str) -> AnchorKey:
        with self._lock:
            key = self._keys.get(key_id)
            if key is None:
                raise UnknownAnchorKey(key_id)
            return key


@dataclass(frozen=True, slots=True)
class RootCheckpoint:
    anchor_sequence: int
    ledger_sequence: int
    ledger_root_hash: str
    ledger_head_hash: str
    previous_anchor_hash: str
    key_id: str
    issued_at: datetime
    signature: str

    def __post_init__(self) -> None:
        for value, name in (
            (self.anchor_sequence, "anchor_sequence"),
            (self.ledger_sequence, "ledger_sequence"),
        ):
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.anchor_sequence < 1:
            raise ValueError("anchor_sequence must be positive")
        for name in ("ledger_root_hash", "ledger_head_hash", "previous_anchor_hash"):
            object.__setattr__(self, name, _valid_hash(getattr(self, name), name))
        object.__setattr__(self, "key_id", _required_text(self.key_id, "key_id"))
        object.__setattr__(self, "issued_at", _utc(self.issued_at, "issued_at"))
        if not isinstance(self.signature, str) or _SIGNATURE_PATTERN.fullmatch(self.signature) is None:
            raise ValueError("signature must be a 128-character lowercase Ed25519 signature")

    def signing_payload(self) -> dict[str, Any]:
        return {
            "format": ANCHOR_FORMAT,
            "version": ANCHOR_VERSION,
            "anchor_sequence": self.anchor_sequence,
            "ledger_sequence": self.ledger_sequence,
            "ledger_root_hash": self.ledger_root_hash,
            "ledger_head_hash": self.ledger_head_hash,
            "previous_anchor_hash": self.previous_anchor_hash,
            "key_id": self.key_id,
            "issued_at": _timestamp(self.issued_at),
            "signature_algorithm": "Ed25519",
        }

    def canonical_payload(self) -> str:
        return _canonical(self.signing_payload())

    @property
    def checkpoint_hash(self) -> str:
        payload = _canonical({**self.signing_payload(), "signature": self.signature})
        return hashlib.sha256(
            b"ALETHEIA_TRANSPARENCY_CHECKPOINT_HASH_V1\x00" + payload.encode("utf-8")
        ).hexdigest()

    @classmethod
    def issue(
        cls,
        *,
        anchor_sequence: int,
        ledger_sequence: int,
        ledger_root_hash: str,
        ledger_head_hash: str,
        previous_anchor_hash: str,
        key_id: str,
        issued_at: datetime,
        signing_private_key: bytes,
    ) -> RootCheckpoint:
        if not isinstance(signing_private_key, bytes) or len(signing_private_key) != 32:
            raise ValueError("Ed25519 private key must contain exactly 32 raw bytes")
        unsigned = cls(
            anchor_sequence=anchor_sequence,
            ledger_sequence=ledger_sequence,
            ledger_root_hash=ledger_root_hash,
            ledger_head_hash=ledger_head_hash,
            previous_anchor_hash=previous_anchor_hash,
            key_id=key_id,
            issued_at=issued_at,
            signature="0" * 128,
        )
        signature = Ed25519PrivateKey.from_private_bytes(signing_private_key).sign(
            unsigned.canonical_payload().encode("utf-8")
        ).hex()
        return replace(unsigned, signature=signature)

    def verify(self, keyring: AnchorKeyring) -> bool:
        if not isinstance(keyring, AnchorKeyring):
            raise TypeError("keyring must be an AnchorKeyring")
        public_key = keyring.verification_key(self.key_id, self.issued_at)
        try:
            Ed25519PublicKey.from_public_bytes(public_key).verify(
                bytes.fromhex(self.signature),
                self.canonical_payload().encode("utf-8"),
            )
        except InvalidSignature:
            return False
        return True

    def to_dict(self) -> dict[str, Any]:
        return {**self.signing_payload(), "signature": self.signature}

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> RootCheckpoint:
        expected = {
            "format", "version", "anchor_sequence", "ledger_sequence", "ledger_root_hash",
            "ledger_head_hash", "previous_anchor_hash", "key_id", "issued_at",
            "signature_algorithm", "signature",
        }
        if not isinstance(value, dict) or set(value) != expected:
            raise ValueError("root checkpoint has an unexpected schema")
        if value["format"] != ANCHOR_FORMAT or type(value["version"]) is not int or value["version"] != ANCHOR_VERSION:
            raise ValueError("root checkpoint format or version is unsupported")
        if value["signature_algorithm"] != "Ed25519":
            raise ValueError("root checkpoint signature algorithm is unsupported")
        timestamp = value["issued_at"]
        if not isinstance(timestamp, str) or not timestamp.endswith("Z"):
            raise ValueError("root checkpoint issued_at must be a UTC timestamp")
        try:
            issued_at = datetime.fromisoformat(timestamp[:-1] + "+00:00")
        except ValueError as exc:
            raise ValueError("root checkpoint issued_at is invalid") from exc
        return cls(
            anchor_sequence=value["anchor_sequence"],
            ledger_sequence=value["ledger_sequence"],
            ledger_root_hash=value["ledger_root_hash"],
            ledger_head_hash=value["ledger_head_hash"],
            previous_anchor_hash=value["previous_anchor_hash"],
            key_id=value["key_id"],
            issued_at=issued_at,
            signature=value["signature"],
        )


def verify_root_chain(checkpoints: Iterable[RootCheckpoint], keyring: AnchorKeyring) -> str:
    previous_hash = GENESIS_ANCHOR_HASH
    previous_time: datetime | None = None
    previous_ledger_sequence: int | None = None
    count = 0
    for expected_sequence, checkpoint in enumerate(checkpoints, start=1):
        if not isinstance(checkpoint, RootCheckpoint):
            raise TypeError("checkpoints must contain RootCheckpoint values")
        if checkpoint.anchor_sequence != expected_sequence:
            raise ValueError("root checkpoint sequence is not contiguous")
        if checkpoint.previous_anchor_hash != previous_hash:
            raise ValueError("root checkpoint previous hash mismatch")
        if previous_time is not None and checkpoint.issued_at <= previous_time:
            raise ValueError("root checkpoint timestamps must increase strictly")
        if (
            previous_ledger_sequence is not None
            and checkpoint.ledger_sequence < previous_ledger_sequence
        ):
            raise ValueError("root checkpoint ledger sequence moved backwards")
        if not checkpoint.verify(keyring):
            raise ValueError("root checkpoint signature is invalid")
        previous_hash = checkpoint.checkpoint_hash
        previous_time = checkpoint.issued_at
        previous_ledger_sequence = checkpoint.ledger_sequence
        count += 1
    if count == 0:
        return GENESIS_ANCHOR_HASH
    return previous_hash
