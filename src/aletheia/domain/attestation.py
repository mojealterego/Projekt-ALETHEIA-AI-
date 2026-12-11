from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import StrEnum
import json
import re
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


_HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class VerificationResult(StrEnum):
    ACCEPTED = "ACCEPTED"
    REFUTED = "REFUTED"


def _required_text(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{field_name} must be a non-empty text value")
    return value.strip()


def _valid_hash(value: str, field_name: str) -> str:
    normalized = _required_text(value, field_name)
    if _HASH_PATTERN.fullmatch(normalized) is None:
        raise ValueError(f"{field_name} must be a lowercase SHA-256 hex digest")
    return normalized


def _valid_private_key(value: bytes) -> bytes:
    if not isinstance(value, bytes) or len(value) != 32:
        raise ValueError("Ed25519 private keys must contain exactly 32 raw bytes")
    return value


def _valid_public_key(value: bytes) -> bytes:
    if not isinstance(value, bytes) or len(value) != 32:
        raise ValueError("Ed25519 public keys must contain exactly 32 raw bytes")
    return value


def _valid_signature(value: str) -> str:
    normalized = _required_text(value, "signature")
    if re.fullmatch(r"[0-9a-f]{128}", normalized) is None:
        raise ValueError("signature must be a 128-character Ed25519 hex signature")
    return normalized


def _canonical(value: dict[str, Any]) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


@dataclass(frozen=True, slots=True)
class VerificationAttestation:
    """Ed25519-signed statement emitted by one registered verification build."""

    claim_hash: str
    input_hash: str
    artifact_hash: str
    verifier_id: str
    verifier_version: str
    verifier_build_hash: str
    result: VerificationResult
    issued_at: datetime
    signature: str

    def __post_init__(self) -> None:
        for field_name in ("claim_hash", "input_hash", "artifact_hash", "verifier_build_hash"):
            object.__setattr__(self, field_name, _valid_hash(getattr(self, field_name), field_name))
        for field_name in ("verifier_id", "verifier_version"):
            object.__setattr__(self, field_name, _required_text(getattr(self, field_name), field_name))
        try:
            object.__setattr__(self, "result", VerificationResult(self.result))
        except ValueError as exc:
            raise ValueError("result is not a supported verification result") from exc
        if not isinstance(self.issued_at, datetime):
            raise ValueError("issued_at must be a datetime")
        if self.issued_at.tzinfo is None or self.issued_at.utcoffset() is None:
            raise ValueError("issued_at must be timezone-aware")
        object.__setattr__(self, "issued_at", self.issued_at.astimezone(timezone.utc))
        object.__setattr__(self, "signature", _valid_signature(self.signature))

    def signing_payload(self) -> dict[str, Any]:
        return {
            "signature_algorithm": "Ed25519",
            "claim_hash": self.claim_hash,
            "input_hash": self.input_hash,
            "artifact_hash": self.artifact_hash,
            "verifier_id": self.verifier_id,
            "verifier_version": self.verifier_version,
            "verifier_build_hash": self.verifier_build_hash,
            "result": self.result.value,
            "issued_at": self.issued_at.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        }

    def canonical_payload(self) -> str:
        return _canonical(self.signing_payload())

    @classmethod
    def issue(
        cls,
        *,
        claim_hash: str,
        input_hash: str,
        artifact_hash: str,
        verifier_id: str,
        verifier_version: str,
        verifier_build_hash: str,
        result: VerificationResult,
        issued_at: datetime,
        signing_private_key: bytes,
    ) -> VerificationAttestation:
        key = _valid_private_key(signing_private_key)
        unsigned = cls(
            claim_hash=claim_hash,
            input_hash=input_hash,
            artifact_hash=artifact_hash,
            verifier_id=verifier_id,
            verifier_version=verifier_version,
            verifier_build_hash=verifier_build_hash,
            result=result,
            issued_at=issued_at,
            signature="0" * 128,
        )
        private_key = Ed25519PrivateKey.from_private_bytes(key)
        signature = private_key.sign(unsigned.canonical_payload().encode("utf-8")).hex()
        return replace(unsigned, signature=signature)

    def verify_signature(self, public_key: bytes) -> bool:
        key = _valid_public_key(public_key)
        try:
            Ed25519PublicKey.from_public_bytes(key).verify(
                bytes.fromhex(self.signature), self.canonical_payload().encode("utf-8")
            )
        except (InvalidSignature, ValueError):
            return False
        return True

    def to_dict(self) -> dict[str, Any]:
        return {**self.signing_payload(), "signature": self.signature}

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> VerificationAttestation:
        if not isinstance(value, dict):
            raise ValueError("attestation payload must be an object")
        expected = {
            "signature_algorithm", "claim_hash", "input_hash", "artifact_hash", "verifier_id",
            "verifier_version", "verifier_build_hash", "result", "issued_at", "signature",
        }
        if set(value) != expected:
            raise ValueError("attestation payload has an unexpected schema")
        if value["signature_algorithm"] != "Ed25519":
            raise ValueError("attestation signature algorithm is unsupported")
        if not isinstance(value["issued_at"], str):
            raise ValueError("issued_at must be an ISO-8601 string")
        try:
            issued_at = datetime.fromisoformat(value["issued_at"].replace("Z", "+00:00"))
            return cls(
                claim_hash=value["claim_hash"],
                input_hash=value["input_hash"],
                artifact_hash=value["artifact_hash"],
                verifier_id=value["verifier_id"],
                verifier_version=value["verifier_version"],
                verifier_build_hash=value["verifier_build_hash"],
                result=VerificationResult(value["result"]),
                issued_at=issued_at,
                signature=value["signature"],
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("attestation payload is invalid") from exc
