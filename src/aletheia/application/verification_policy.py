from __future__ import annotations

from dataclasses import dataclass, replace
import json
from typing import Sequence

from aletheia.domain.attestation import VerificationAttestation, VerificationResult
from aletheia.domain.evidence import EvidenceRecord, VerificationStatus


_ENVELOPE_KEY = "_aletheia_verification"
_STRONG_STATUSES = {
    VerificationStatus.FORMALLY_CHECKED,
    VerificationStatus.INDEPENDENTLY_CHECKED,
    VerificationStatus.REFUTED,
}


class VerificationRejected(RuntimeError):
    """Evidence cannot receive its requested status under the configured trust policy."""


def _text(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{field_name} must be a non-empty text value")
    return value.strip()


@dataclass(frozen=True, slots=True)
class TrustedVerifier:
    """Pinned verifier identity; only the Ed25519 public key is held by ALETHEIA."""

    verifier_id: str
    version: str
    family: str
    build_hash: str
    dependency_ids: tuple[str, ...]
    public_key: bytes

    def __post_init__(self) -> None:
        for field_name in ("verifier_id", "version", "family"):
            object.__setattr__(self, field_name, _text(getattr(self, field_name), field_name))
        if (
            not isinstance(self.build_hash, str)
            or len(self.build_hash) != 64
            or any(character not in "0123456789abcdef" for character in self.build_hash)
        ):
            raise ValueError("build_hash must be a lowercase SHA-256 hex digest")
        if not isinstance(self.public_key, bytes) or len(self.public_key) != 32:
            raise ValueError("Ed25519 public keys must contain exactly 32 raw bytes")
        if not isinstance(self.dependency_ids, (tuple, list)):
            raise ValueError("dependency_ids must be a tuple or list of strings")
        dependencies = tuple(_text(item, "dependency_id") for item in self.dependency_ids)
        if len(set(dependencies)) != len(dependencies):
            raise ValueError("dependency_ids must be unique")
        object.__setattr__(self, "dependency_ids", dependencies)


class VerificationPolicy:
    """Fail-closed policy that authorizes elevated statuses using Ed25519 attestations."""

    def __init__(self, trusted_verifiers: Sequence[TrustedVerifier] = ()) -> None:
        if not isinstance(trusted_verifiers, (tuple, list)):
            raise ValueError("trusted_verifiers must be a tuple or list")
        registry: dict[str, TrustedVerifier] = {}
        for verifier in trusted_verifiers:
            if not isinstance(verifier, TrustedVerifier):
                raise TypeError("trusted_verifiers must contain TrustedVerifier values")
            if verifier.verifier_id in registry:
                raise ValueError("trusted verifier IDs must be unique")
            registry[verifier.verifier_id] = verifier
        self._registry = registry

    def authorize_for_append(
        self,
        record: EvidenceRecord,
        attestations: Sequence[VerificationAttestation] = (),
    ) -> EvidenceRecord:
        if not isinstance(record, EvidenceRecord):
            raise TypeError("record must be an EvidenceRecord")
        if not isinstance(attestations, (tuple, list)):
            raise TypeError("attestations must be a tuple or list")
        metadata = json.loads(record.metadata_json)
        if _ENVELOPE_KEY in metadata:
            raise VerificationRejected("reserved verification metadata cannot be supplied by callers")
        verified = self._validate_attestations(record, attestations)
        if record.status not in _STRONG_STATUSES:
            if attestations:
                raise VerificationRejected("attestations are only accepted for elevated verification statuses")
            return record
        envelope = {
            "schema_version": 1,
            "attestations": [attestation.to_dict() for attestation, _ in verified],
        }
        metadata[_ENVELOPE_KEY] = envelope
        enriched = replace(
            record,
            metadata_json=json.dumps(metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        )
        self.verify_persisted_record(enriched)
        return enriched

    def verify_persisted_record(self, record: EvidenceRecord) -> None:
        if not isinstance(record, EvidenceRecord):
            raise TypeError("record must be an EvidenceRecord")
        metadata = json.loads(record.metadata_json)
        envelope = metadata.get(_ENVELOPE_KEY)
        if record.status not in _STRONG_STATUSES:
            if envelope is not None:
                raise VerificationRejected("non-elevated record must not carry a verification envelope")
            return
        if not isinstance(envelope, dict) or set(envelope) != {"schema_version", "attestations"}:
            raise VerificationRejected("elevated status requires a valid verification envelope")
        if envelope["schema_version"] != 1 or not isinstance(envelope["attestations"], list):
            raise VerificationRejected("verification envelope schema is unsupported")
        try:
            attestations = tuple(VerificationAttestation.from_dict(item) for item in envelope["attestations"])
        except (TypeError, ValueError) as exc:
            raise VerificationRejected("verification envelope contains an invalid attestation") from exc
        self._validate_attestations(record, attestations)

    def _validate_attestations(
        self,
        record: EvidenceRecord,
        attestations: Sequence[VerificationAttestation],
    ) -> tuple[tuple[VerificationAttestation, TrustedVerifier], ...]:
        validated: list[tuple[VerificationAttestation, TrustedVerifier]] = []
        seen: set[str] = set()
        for attestation in attestations:
            if not isinstance(attestation, VerificationAttestation):
                raise VerificationRejected("attestations must contain VerificationAttestation values")
            if attestation.verifier_id in seen:
                raise VerificationRejected("duplicate verifier attestations are not allowed")
            seen.add(attestation.verifier_id)
            trusted = self._registry.get(attestation.verifier_id)
            if trusted is None:
                raise VerificationRejected("attestation signer is not in the trusted verifier registry")
            if (
                attestation.verifier_version != trusted.version
                or attestation.verifier_build_hash != trusted.build_hash
            ):
                raise VerificationRejected("attestation verifier version or build hash is not trusted")
            if attestation.claim_hash != record.claim_hash:
                raise VerificationRejected("attestation does not bind to this claim")
            if not attestation.verify_signature(trusted.public_key):
                raise VerificationRejected("attestation signature is invalid")
            validated.append((attestation, trusted))

        if record.status not in _STRONG_STATUSES:
            return tuple(validated)
        if not validated:
            raise VerificationRejected("elevated verification status requires signed attestations")

        if record.status == VerificationStatus.FORMALLY_CHECKED:
            if any(
                attestation.result != VerificationResult.ACCEPTED or verifier.family != "formal"
                for attestation, verifier in validated
            ):
                raise VerificationRejected("FORMALLY_CHECKED requires accepted formal verifier attestations")
        elif record.status == VerificationStatus.INDEPENDENTLY_CHECKED:
            if len(validated) < 2:
                raise VerificationRejected("INDEPENDENTLY_CHECKED requires at least two verifiers")
            if any(attestation.result != VerificationResult.ACCEPTED for attestation, _ in validated):
                raise VerificationRejected("independent verification requires accepted attestations")
            families = [verifier.family for _, verifier in validated]
            builds = [verifier.build_hash for _, verifier in validated]
            if len(set(families)) != len(families) or len(set(builds)) != len(builds):
                raise VerificationRejected("independent verifiers must use distinct families and builds")
            for index, (_, first) in enumerate(validated):
                if not first.dependency_ids:
                    raise VerificationRejected("independent verifier dependencies must be declared")
                for _, second in validated[index + 1 :]:
                    if not second.dependency_ids:
                        raise VerificationRejected("independent verifier dependencies must be declared")
                    if set(first.dependency_ids).intersection(second.dependency_ids):
                        raise VerificationRejected("independent verifiers must have disjoint declared dependencies")
        if record.status == VerificationStatus.REFUTED:
            if any(
                attestation.result != VerificationResult.REFUTED or verifier.family != "adversarial"
                for attestation, verifier in validated
            ):
                raise VerificationRejected("REFUTED requires a refuting adversarial verifier attestation")
        return tuple(validated)
