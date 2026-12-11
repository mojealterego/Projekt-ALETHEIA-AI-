"""Domain primitives for typed, immutable evidence."""

from aletheia.domain.attestation import VerificationAttestation, VerificationResult
from aletheia.domain.evidence import ClaimKind, EvidenceRecord, VerificationStatus

__all__ = [
    "ClaimKind",
    "EvidenceRecord",
    "VerificationAttestation",
    "VerificationResult",
    "VerificationStatus",
]
