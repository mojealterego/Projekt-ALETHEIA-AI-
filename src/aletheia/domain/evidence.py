from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
import hashlib
import json
import math
from typing import Any


class ClaimKind(StrEnum):
    DEFINITION = "DEFINITION"
    ASSUMPTION = "ASSUMPTION"
    CONJECTURE = "CONJECTURE"
    EXACT_FINITE = "EXACT_FINITE"
    NUMERICAL = "NUMERICAL"
    INTERVAL_CERTIFIED = "INTERVAL_CERTIFIED"
    ANALOGY = "ANALOGY"
    THEOREM = "THEOREM"


class VerificationStatus(StrEnum):
    OPEN = "OPEN"
    BLOCKED = "BLOCKED"
    CONDITIONAL = "CONDITIONAL"
    FORMALLY_CHECKED = "FORMALLY_CHECKED"
    INDEPENDENTLY_CHECKED = "INDEPENDENTLY_CHECKED"
    REFUTED = "REFUTED"


def _required_text(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    if "\x00" in value:
        raise ValueError(f"{field_name} must not contain NUL characters")
    return value.strip()


def _string_tuple(values: tuple[str, ...], field_name: str) -> tuple[str, ...]:
    if not isinstance(values, (tuple, list)):
        raise ValueError(f"{field_name} must be a tuple or list of strings")
    normalized = tuple(_required_text(value, field_name) for value in values)
    return tuple(dict.fromkeys(normalized))


def _canonical_metadata(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("metadata_json must be a JSON string")

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("metadata_json must not contain duplicate object keys")
            result[key] = item
        return result

    def reject_non_finite(token: str) -> None:
        raise ValueError(f"metadata_json must not contain non-finite value: {token}")

    try:
        parsed: Any = json.loads(
            value,
            object_pairs_hook=unique_object,
            parse_constant=reject_non_finite,
        )
    except (json.JSONDecodeError, TypeError, RecursionError) as exc:
        raise ValueError("metadata_json must contain valid JSON") from exc
    if not isinstance(parsed, dict):
        raise ValueError("metadata_json must encode a JSON object")

    stack: list[tuple[Any, int]] = [(parsed, 0)]
    while stack:
        item, depth = stack.pop()
        if depth > 64:
            raise ValueError("metadata_json exceeds maximum nesting depth of 64")
        if isinstance(item, dict):
            stack.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            stack.extend((child, depth + 1) for child in item)
        elif isinstance(item, float) and not math.isfinite(item):
            raise ValueError("metadata_json must contain finite JSON numbers")

    return json.dumps(
        parsed,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


@dataclass(frozen=True, slots=True)
class EvidenceRecord:
    """Immutable, typed evidence event; a status is a claim, not an authority."""

    claim_id: str
    statement: str
    kind: ClaimKind
    status: VerificationStatus
    producer: str
    occurred_at: datetime
    assumptions: tuple[str, ...] = ()
    source_refs: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    metadata_json: str = "{}"

    def __post_init__(self) -> None:
        for field_name in ("claim_id", "statement", "producer"):
            object.__setattr__(self, field_name, _required_text(getattr(self, field_name), field_name))
        try:
            object.__setattr__(self, "kind", ClaimKind(self.kind))
            object.__setattr__(self, "status", VerificationStatus(self.status))
        except ValueError as exc:
            raise ValueError("kind or status is not a supported enum value") from exc
        if not isinstance(self.occurred_at, datetime):
            raise ValueError("occurred_at must be a datetime")
        if self.occurred_at.tzinfo is None or self.occurred_at.utcoffset() is None:
            raise ValueError("occurred_at must be timezone-aware")
        object.__setattr__(self, "occurred_at", self.occurred_at.astimezone(timezone.utc))
        for field_name in ("assumptions", "source_refs", "evidence_refs"):
            object.__setattr__(self, field_name, _string_tuple(getattr(self, field_name), field_name))
        object.__setattr__(self, "metadata_json", _canonical_metadata(self.metadata_json))

    def to_dict(self) -> dict[str, Any]:
        return {
            "claim_id": self.claim_id,
            "statement": self.statement,
            "kind": self.kind.value,
            "status": self.status.value,
            "producer": self.producer,
            "occurred_at": self.occurred_at.isoformat(timespec="microseconds").replace("+00:00", "Z"),
            "assumptions": list(self.assumptions),
            "source_refs": list(self.source_refs),
            "evidence_refs": list(self.evidence_refs),
            "metadata": json.loads(self.metadata_json),
        }

    def canonical_json(self) -> str:
        return json.dumps(
            self.to_dict(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )

    @property
    def claim_hash(self) -> str:
        """Stable fingerprint of the proposition, independent of status and attestations."""
        claim = {
            "claim_id": self.claim_id,
            "statement": self.statement,
            "kind": self.kind.value,
            "assumptions": list(self.assumptions),
            "source_refs": list(self.source_refs),
        }
        canonical = json.dumps(
            claim, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()
