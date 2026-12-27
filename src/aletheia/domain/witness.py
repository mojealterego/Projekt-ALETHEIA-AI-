from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
import hashlib
import hmac
import json
from types import MappingProxyType
from typing import Any, Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from aletheia.domain.transparency import AnchorKeyring, RootCheckpoint


WITNESS_RECEIPT_FORMAT = "aletheia-witness-receipt"
WITNESS_RECEIPT_VERSION = 1
MERKLE_EMPTY_ROOT = hashlib.sha256(b"").hexdigest()
MAX_MERKLE_TREE_SIZE = (1 << 63) - 1
MAX_MERKLE_PROOF_NODES = 64
_HASH_PREFIX_LEAF = b"\x00"
_HASH_PREFIX_NODE = b"\x01"


class WitnessReceiptError(RuntimeError):
    """Base error for external witness receipt verification."""


class UnknownWitness(WitnessReceiptError):
    """The witness identity is not pinned in the local trust registry."""


class WitnessSignatureError(WitnessReceiptError):
    """The external witness signature is invalid or uses an untrusted key."""


class WitnessInclusionProofError(WitnessReceiptError):
    """The receipt does not prove inclusion of the requested root checkpoint."""


class WitnessConsistencyProofError(WitnessReceiptError):
    """The receipt does not prove append-only consistency with the pinned tree head."""


def _required_text(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{field} must be non-empty text without NUL")
    return value.strip()


def _hash_hex(value: str, field: str) -> str:
    if not isinstance(value, str) or len(value) != 64:
        raise ValueError(f"{field} must be a SHA-256 hex digest")
    try:
        bytes.fromhex(value)
    except ValueError as exc:
        raise ValueError(f"{field} must be a SHA-256 hex digest") from exc
    if value.lower() != value:
        raise ValueError(f"{field} must use lowercase hexadecimal")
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


def _proof_path(values: tuple[str, ...], field: str) -> tuple[str, ...]:
    if not isinstance(values, tuple):
        raise ValueError(f"{field} must be a tuple")
    if len(values) > MAX_MERKLE_PROOF_NODES:
        raise ValueError(f"{field} exceeds the maximum Merkle proof length")
    return tuple(_hash_hex(value, field) for value in values)


def _leaf_hash(leaf_data: bytes) -> bytes:
    return hashlib.sha256(_HASH_PREFIX_LEAF + leaf_data).digest()


def _node_hash(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(_HASH_PREFIX_NODE + left + right).digest()


def verify_merkle_inclusion(
    leaf_data: bytes,
    leaf_index: int,
    tree_size: int,
    inclusion_path: tuple[str, ...],
    root_hash: str,
) -> bool:
    """Verify an RFC 9162 Merkle inclusion proof for a byte-string leaf."""
    if not isinstance(leaf_data, bytes):
        raise TypeError("leaf_data must be bytes")
    if (
        not isinstance(tree_size, int)
        or isinstance(tree_size, bool)
        or tree_size < 1
        or tree_size > MAX_MERKLE_TREE_SIZE
    ):
        raise ValueError("tree_size is outside the supported positive range")
    if (
        not isinstance(leaf_index, int)
        or isinstance(leaf_index, bool)
        or leaf_index < 0
        or leaf_index >= tree_size
    ):
        raise ValueError("leaf_index must be in the range [0, tree_size)")
    if not isinstance(inclusion_path, tuple):
        raise ValueError("inclusion_path must be a tuple")
    if len(inclusion_path) > MAX_MERKLE_PROOF_NODES:
        raise ValueError("inclusion_path exceeds the maximum Merkle proof length")
    expected_root = bytes.fromhex(_hash_hex(root_hash, "root_hash"))
    path = tuple(bytes.fromhex(_hash_hex(value, "inclusion_path")) for value in inclusion_path)

    fn = leaf_index
    sn = tree_size - 1
    current = _leaf_hash(leaf_data)
    for sibling in path:
        if sn == 0:
            return False
        if (fn & 1) == 1 or fn == sn:
            current = _node_hash(sibling, current)
            if (fn & 1) == 0:
                while fn != 0 and (fn & 1) == 0:
                    fn >>= 1
                    sn >>= 1
        else:
            current = _node_hash(current, sibling)
        fn >>= 1
        sn >>= 1
    return sn == 0 and hmac.compare_digest(current, expected_root)


def verify_merkle_consistency(
    first_tree_size: int,
    second_tree_size: int,
    first_root_hash: str,
    second_root_hash: str,
    consistency_path: tuple[str, ...],
) -> bool:
    """Verify an RFC 9162 consistency proof between two append-only tree heads."""
    for value, name in (
        (first_tree_size, "first_tree_size"),
        (second_tree_size, "second_tree_size"),
    ):
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")
        if value > MAX_MERKLE_TREE_SIZE:
            raise ValueError(f"{name} exceeds the supported maximum")
    if first_tree_size > second_tree_size:
        return False
    if not isinstance(consistency_path, tuple):
        raise ValueError("consistency_path must be a tuple")
    if len(consistency_path) > MAX_MERKLE_PROOF_NODES:
        raise ValueError("consistency_path exceeds the maximum Merkle proof length")

    first_root = bytes.fromhex(_hash_hex(first_root_hash, "first_root_hash"))
    second_root = bytes.fromhex(_hash_hex(second_root_hash, "second_root_hash"))
    path = [bytes.fromhex(_hash_hex(value, "consistency_path")) for value in consistency_path]

    if first_tree_size == 0:
        return (
            hmac.compare_digest(first_root, bytes.fromhex(MERKLE_EMPTY_ROOT))
            and not path
        )
    if first_tree_size == second_tree_size:
        return hmac.compare_digest(first_root, second_root) and not path
    if second_tree_size == 0 or not path:
        return False

    if (first_tree_size & (first_tree_size - 1)) == 0:
        path.insert(0, first_root)

    fn = first_tree_size - 1
    sn = second_tree_size - 1
    if (fn & 1) == 1:
        while (fn & 1) == 1:
            fn >>= 1
            sn >>= 1

    first_calculated = path[0]
    second_calculated = path[0]
    for node in path[1:]:
        if sn == 0:
            return False
        if (fn & 1) == 1 or fn == sn:
            first_calculated = _node_hash(node, first_calculated)
            second_calculated = _node_hash(node, second_calculated)
            if (fn & 1) == 0:
                while fn != 0 and (fn & 1) == 0:
                    fn >>= 1
                    sn >>= 1
        else:
            second_calculated = _node_hash(second_calculated, node)
        fn >>= 1
        sn >>= 1

    return (
        sn == 0
        and hmac.compare_digest(first_calculated, first_root)
        and hmac.compare_digest(second_calculated, second_root)
    )


class WitnessTrustRegistry:
    """Immutable mapping of witness identities to separately pinned signing-key rings."""

    def __init__(self, witness_keyrings: Mapping[str, AnchorKeyring]) -> None:
        if not isinstance(witness_keyrings, Mapping):
            raise TypeError("witness_keyrings must be a mapping")
        normalized: dict[str, AnchorKeyring] = {}
        for witness_id, keyring in witness_keyrings.items():
            normalized_id = _required_text(witness_id, "witness_id")
            if not isinstance(keyring, AnchorKeyring):
                raise TypeError("each witness keyring must be an AnchorKeyring")
            if normalized_id in normalized:
                raise ValueError("duplicate witness identity")
            normalized[normalized_id] = keyring
        self._keyrings = MappingProxyType(normalized)

    def verification_key(self, witness_id: str, key_id: str, issued_at: datetime) -> bytes:
        normalized_id = _required_text(witness_id, "witness_id")
        keyring = self._keyrings.get(normalized_id)
        if keyring is None:
            raise UnknownWitness(normalized_id)
        try:
            return keyring.verification_key(key_id, issued_at)
        except (ValueError, RuntimeError) as exc:
            raise WitnessSignatureError("witness signing key is not trusted at receipt time") from exc


@dataclass(frozen=True, slots=True)
class WitnessReceipt:
    witness_id: str
    checkpoint_hash: str
    tree_size: int
    leaf_index: int
    tree_root_hash: str
    issued_at: datetime
    key_id: str
    inclusion_path: tuple[str, ...]
    previous_tree_size: int
    previous_tree_root_hash: str
    consistency_path: tuple[str, ...]
    signature: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "witness_id", _required_text(self.witness_id, "witness_id"))
        object.__setattr__(self, "checkpoint_hash", _hash_hex(self.checkpoint_hash, "checkpoint_hash"))
        object.__setattr__(self, "tree_root_hash", _hash_hex(self.tree_root_hash, "tree_root_hash"))
        object.__setattr__(
            self,
            "previous_tree_root_hash",
            _hash_hex(self.previous_tree_root_hash, "previous_tree_root_hash"),
        )
        object.__setattr__(self, "issued_at", _utc(self.issued_at, "issued_at"))
        object.__setattr__(self, "key_id", _required_text(self.key_id, "key_id"))
        for value, name, minimum in (
            (self.tree_size, "tree_size", 1),
            (self.leaf_index, "leaf_index", 0),
            (self.previous_tree_size, "previous_tree_size", 0),
        ):
            if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
                raise ValueError(f"{name} must be an integer >= {minimum}")
        if self.tree_size > MAX_MERKLE_TREE_SIZE or self.previous_tree_size > self.tree_size:
            raise ValueError("witness tree sizes are inconsistent or outside the supported range")
        if self.leaf_index >= self.tree_size:
            raise ValueError("leaf_index must be less than tree_size")
        object.__setattr__(self, "inclusion_path", _proof_path(self.inclusion_path, "inclusion_path"))
        object.__setattr__(self, "consistency_path", _proof_path(self.consistency_path, "consistency_path"))
        if self.previous_tree_size == 0:
            if self.previous_tree_root_hash != MERKLE_EMPTY_ROOT or self.consistency_path:
                raise ValueError("the empty witness tree must use the empty root and no consistency path")
        elif self.previous_tree_size == self.tree_size:
            if self.previous_tree_root_hash != self.tree_root_hash or self.consistency_path:
                raise ValueError("equal tree sizes require identical roots and an empty consistency path")
        elif not self.consistency_path:
            raise ValueError("a growing witness tree requires a consistency proof")
        if not isinstance(self.signature, str) or len(self.signature) != 128:
            raise ValueError("signature must be a 128-character Ed25519 signature")
        try:
            bytes.fromhex(self.signature)
        except ValueError as exc:
            raise ValueError("signature must be hexadecimal") from exc
        if self.signature.lower() != self.signature:
            raise ValueError("signature must use lowercase hexadecimal")

    def signing_payload(self) -> dict[str, Any]:
        return {
            "format": WITNESS_RECEIPT_FORMAT,
            "version": WITNESS_RECEIPT_VERSION,
            "signature_algorithm": "Ed25519",
            "witness_id": self.witness_id,
            "checkpoint_hash": self.checkpoint_hash,
            "tree_size": self.tree_size,
            "leaf_index": self.leaf_index,
            "tree_root_hash": self.tree_root_hash,
            "issued_at": _timestamp(self.issued_at),
            "key_id": self.key_id,
            "inclusion_path": list(self.inclusion_path),
            "previous_tree_size": self.previous_tree_size,
            "previous_tree_root_hash": self.previous_tree_root_hash,
            "consistency_path": list(self.consistency_path),
        }

    def canonical_payload(self) -> str:
        return _canonical(self.signing_payload())

    def to_dict(self) -> dict[str, Any]:
        return {**self.signing_payload(), "signature": self.signature}

    @classmethod
    def issue(
        cls,
        *,
        witness_id: str,
        checkpoint_hash: str,
        tree_size: int,
        leaf_index: int,
        tree_root_hash: str,
        issued_at: datetime,
        key_id: str,
        inclusion_path: tuple[str, ...],
        previous_tree_size: int,
        previous_tree_root_hash: str,
        consistency_path: tuple[str, ...],
        signing_private_key: bytes,
    ) -> WitnessReceipt:
        if not isinstance(signing_private_key, bytes) or len(signing_private_key) != 32:
            raise ValueError("Ed25519 private key must contain exactly 32 raw bytes")
        unsigned = cls(
            witness_id=witness_id,
            checkpoint_hash=checkpoint_hash,
            tree_size=tree_size,
            leaf_index=leaf_index,
            tree_root_hash=tree_root_hash,
            issued_at=issued_at,
            key_id=key_id,
            inclusion_path=inclusion_path,
            previous_tree_size=previous_tree_size,
            previous_tree_root_hash=previous_tree_root_hash,
            consistency_path=consistency_path,
            signature="0" * 128,
        )
        signature = Ed25519PrivateKey.from_private_bytes(signing_private_key).sign(
            unsigned.canonical_payload().encode("utf-8")
        ).hex()
        return replace(unsigned, signature=signature)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> WitnessReceipt:
        expected = {
            "format",
            "version",
            "signature_algorithm",
            "witness_id",
            "checkpoint_hash",
            "tree_size",
            "leaf_index",
            "tree_root_hash",
            "issued_at",
            "key_id",
            "inclusion_path",
            "previous_tree_size",
            "previous_tree_root_hash",
            "consistency_path",
            "signature",
        }
        if not isinstance(value, dict) or set(value) != expected:
            raise ValueError("witness receipt has an unexpected schema")
        if value["format"] != WITNESS_RECEIPT_FORMAT:
            raise ValueError("witness receipt format is unsupported")
        if type(value["version"]) is not int or value["version"] != WITNESS_RECEIPT_VERSION:
            raise ValueError("witness receipt version is unsupported")
        if value["signature_algorithm"] != "Ed25519":
            raise ValueError("witness receipt signature algorithm is unsupported")
        timestamp = value["issued_at"]
        if not isinstance(timestamp, str) or not timestamp.endswith("Z"):
            raise ValueError("witness receipt issued_at must be a UTC timestamp")
        try:
            issued_at = datetime.fromisoformat(timestamp[:-1] + "+00:00")
        except ValueError as exc:
            raise ValueError("witness receipt issued_at is invalid") from exc
        inclusion = value["inclusion_path"]
        consistency = value["consistency_path"]
        if not isinstance(inclusion, list) or not isinstance(consistency, list):
            raise ValueError("witness proof paths must be arrays")
        return cls(
            witness_id=value["witness_id"],
            checkpoint_hash=value["checkpoint_hash"],
            tree_size=value["tree_size"],
            leaf_index=value["leaf_index"],
            tree_root_hash=value["tree_root_hash"],
            issued_at=issued_at,
            key_id=value["key_id"],
            inclusion_path=tuple(inclusion),
            previous_tree_size=value["previous_tree_size"],
            previous_tree_root_hash=value["previous_tree_root_hash"],
            consistency_path=tuple(consistency),
            signature=value["signature"],
        )

    def verify(
        self,
        checkpoint: RootCheckpoint,
        trust_registry: WitnessTrustRegistry,
        *,
        known_tree_size: int | None = None,
        known_tree_root_hash: str | None = None,
    ) -> None:
        if not isinstance(checkpoint, RootCheckpoint):
            raise TypeError("checkpoint must be a RootCheckpoint")
        if not isinstance(trust_registry, WitnessTrustRegistry):
            raise TypeError("trust_registry must be a WitnessTrustRegistry")
        if self.checkpoint_hash != checkpoint.checkpoint_hash:
            raise WitnessInclusionProofError("receipt is bound to a different checkpoint")
        if self.issued_at < checkpoint.issued_at:
            raise WitnessReceiptError("witness receipt predates the checkpoint")
        public_key = trust_registry.verification_key(self.witness_id, self.key_id, self.issued_at)
        try:
            Ed25519PublicKey.from_public_bytes(public_key).verify(
                bytes.fromhex(self.signature),
                self.canonical_payload().encode("utf-8"),
            )
        except InvalidSignature as exc:
            raise WitnessSignatureError("witness receipt signature is invalid") from exc
        except ValueError as exc:
            raise WitnessSignatureError("witness public key or signature is invalid") from exc

        if not verify_merkle_inclusion(
            bytes.fromhex(self.checkpoint_hash),
            self.leaf_index,
            self.tree_size,
            self.inclusion_path,
            self.tree_root_hash,
        ):
            raise WitnessInclusionProofError("Merkle inclusion proof is invalid")

        if (known_tree_size is None) != (known_tree_root_hash is None):
            raise ValueError("known_tree_size and known_tree_root_hash must be provided together")
        if known_tree_size is None:
            if self.previous_tree_size != 0:
                raise WitnessConsistencyProofError(
                    "a pinned previous tree head is required to verify this receipt"
                )
            expected_previous_size = 0
            expected_previous_root = MERKLE_EMPTY_ROOT
        else:
            if (
                not isinstance(known_tree_size, int)
                or isinstance(known_tree_size, bool)
                or known_tree_size < 0
                or known_tree_size > MAX_MERKLE_TREE_SIZE
            ):
                raise ValueError("known_tree_size is outside the supported range")
            expected_previous_size = known_tree_size
            expected_previous_root = _hash_hex(known_tree_root_hash, "known_tree_root_hash")
            if known_tree_size > self.tree_size:
                raise WitnessConsistencyProofError("witness tree head moved backwards")
            if known_tree_size == self.tree_size:
                if not hmac.compare_digest(expected_previous_root, self.tree_root_hash):
                    raise WitnessConsistencyProofError("same witness tree size has a different root")
                return

        if self.previous_tree_size != expected_previous_size:
            raise WitnessConsistencyProofError("receipt consistency proof does not start at the pinned tree size")
        if self.previous_tree_root_hash != expected_previous_root:
            raise WitnessConsistencyProofError("receipt consistency proof does not start at the pinned root")
        if not verify_merkle_consistency(
            self.previous_tree_size,
            self.tree_size,
            self.previous_tree_root_hash,
            self.tree_root_hash,
            self.consistency_path,
        ):
            raise WitnessConsistencyProofError("Merkle consistency proof is invalid")
