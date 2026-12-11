"""Domain primitives for typed, immutable evidence."""

from aletheia.domain.attestation import VerificationAttestation, VerificationResult
from aletheia.domain.evidence import ClaimKind, EvidenceRecord, VerificationStatus
from aletheia.domain.event import (
    EvidenceEvent,
    GENESIS_EVENT_HASH,
    decode_audit_export,
    encode_audit_export,
    verify_event_chain,
)

__all__ = [
    "ClaimKind",
    "EvidenceRecord",
    "EvidenceEvent",
    "GENESIS_EVENT_HASH",
    "decode_audit_export",
    "encode_audit_export",
    "verify_event_chain",
    "VerificationAttestation",
    "VerificationResult",
    "VerificationStatus",
]
