"""Domain primitives for typed, immutable evidence and transparency roots."""

from aletheia.domain.attestation import VerificationAttestation, VerificationResult
from aletheia.domain.evidence import ClaimKind, EvidenceRecord, VerificationStatus
from aletheia.domain.event import (
    EvidenceEvent,
    GENESIS_EVENT_HASH,
    decode_audit_export,
    encode_audit_export,
    verify_event_chain,
)
from aletheia.domain.transparency import (
    ANCHOR_FORMAT,
    ANCHOR_VERSION,
    GENESIS_ANCHOR_HASH,
    AnchorKey,
    AnchorKeyError,
    AnchorKeyLifecycleError,
    AnchorKeyStatus,
    AnchorKeyring,
    RevokedAnchorKey,
    RootCheckpoint,
    UnknownAnchorKey,
    verify_root_chain,
)

__all__ = [
    "ANCHOR_FORMAT",
    "ANCHOR_VERSION",
    "AnchorKey",
    "AnchorKeyError",
    "AnchorKeyLifecycleError",
    "AnchorKeyStatus",
    "AnchorKeyring",
    "ClaimKind",
    "EvidenceRecord",
    "EvidenceEvent",
    "GENESIS_ANCHOR_HASH",
    "GENESIS_EVENT_HASH",
    "RevokedAnchorKey",
    "RootCheckpoint",
    "UnknownAnchorKey",
    "VerificationAttestation",
    "VerificationResult",
    "VerificationStatus",
    "decode_audit_export",
    "encode_audit_export",
    "verify_event_chain",
    "verify_root_chain",
]
