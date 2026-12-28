from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from typing import Any

from aletheia.application.ledger import EvidenceLedger
from aletheia.application.ports import AppendDisposition, AppendResult, IdempotencyConflict
from aletheia.domain.evidence import ClaimKind, EvidenceRecord, VerificationStatus
from aletheia.domain.event import EvidenceEvent
from aletheia.domain.tool_manifest import ValidatedMathematicalToolManifest


_REGISTRATION_DOMAIN = b"ALETHEIA_TOOL_MANIFEST_REGISTRATION_V1\x00"
_PRODUCER = "aletheia.tool-manifest-registry.v1"
_REGISTRATION_SCHEMA_VERSION = 1
_TRUST_BOUNDARY = (
    "Metadata validation is not tool execution, build verification, license approval, "
    "mathematical proof verification, or a trust attestation."
)
_REGISTRATION_ASSUMPTIONS = (
    "The manifest is untrusted declarative metadata validated against ALETHEIA schema version 1.",
    "Registration does not prove that the declared repository, artifact, runtime, or verifier exists.",
    "Registration does not authorize redistribution or promote any mathematical claim status.",
)


class ManifestRegistrationConflict(RuntimeError):
    """A manifest registration idempotency key is already bound to different content."""


class ManifestRegistrationIntegrityError(RuntimeError):
    """The ledger contains an idempotency index that cannot be reconciled with its event chain."""


@dataclass(frozen=True, slots=True)
class ManifestRegistration:
    """Immutable result of registering one validated tool manifest in the evidence ledger."""

    manifest: ValidatedMathematicalToolManifest
    record: EvidenceRecord
    append_result: AppendResult
    idempotency_key: str


class MathematicalToolManifestRegistry:
    """Register validated manifest metadata as OPEN evidence, never as a trust attestation."""

    def __init__(self, ledger: EvidenceLedger) -> None:
        if not isinstance(ledger, EvidenceLedger):
            raise TypeError("ledger must be an EvidenceLedger")
        self._ledger = ledger

    @staticmethod
    def idempotency_key(manifest: ValidatedMathematicalToolManifest) -> str:
        if not isinstance(manifest, ValidatedMathematicalToolManifest):
            raise TypeError("manifest must be a ValidatedMathematicalToolManifest")
        digest = hashlib.sha256()
        digest.update(_REGISTRATION_DOMAIN)
        digest.update(bytes.fromhex(manifest.sha256))
        return digest.hexdigest()

    @staticmethod
    def _record(
        manifest: ValidatedMathematicalToolManifest,
        occurred_at: datetime,
    ) -> EvidenceRecord:
        manifest_data = manifest.to_dict()
        metadata: dict[str, Any] = {
            "manifest_registration": {
                "schema_version": _REGISTRATION_SCHEMA_VERSION,
                "manifest_sha256": manifest.sha256,
                "manifest": manifest_data,
                "trust_boundary": _TRUST_BOUNDARY,
                "trust_status_promoted": False,
            }
        }
        statement = (
            f"Validated metadata manifest for mathematical tool {manifest.tool_id!r} "
            f"(category {manifest.category!r}) at {manifest.repository_url}; "
            "validation does not establish tool correctness or trust."
        )
        return EvidenceRecord(
            claim_id=f"tool-manifest:{manifest.tool_id}:{manifest.sha256}",
            statement=statement,
            kind=ClaimKind.DEFINITION,
            status=VerificationStatus.OPEN,
            producer=_PRODUCER,
            occurred_at=occurred_at,
            assumptions=_REGISTRATION_ASSUMPTIONS,
            source_refs=(manifest.repository_url,),
            evidence_refs=(f"sha256:{manifest.sha256}",),
            metadata_json=json.dumps(
                metadata,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ),
        )

    @staticmethod
    def _result_from_event(event: EvidenceEvent) -> AppendResult:
        return AppendResult(
            record_hash=event.record.content_hash,
            disposition=AppendDisposition.REPLAYED,
            sequence=event.sequence,
            previous_event_hash=event.previous_event_hash,
            event_hash=event.event_hash,
        )

    def _existing_registration(
        self,
        manifest: ValidatedMathematicalToolManifest,
        idempotency_key: str,
    ) -> ManifestRegistration | None:
        indexed = self._ledger.get_by_idempotency_key(idempotency_key)
        if indexed is None:
            return None

        event = next(
            (item for item in self._ledger.events() if item.idempotency_key == idempotency_key),
            None,
        )
        if event is None or event.record.content_hash != indexed.record_hash:
            raise ManifestRegistrationIntegrityError(
                "ledger idempotency index does not match an event in the verified event chain"
            )

        try:
            metadata = json.loads(event.record.metadata_json)
            if not isinstance(metadata, dict):
                raise TypeError("evidence metadata must be an object")
            registration = metadata.get("manifest_registration")
            if not isinstance(registration, dict):
                raise TypeError("manifest registration metadata must be an object")
            expected_fields = {
                "schema_version",
                "manifest_sha256",
                "manifest",
                "trust_boundary",
                "trust_status_promoted",
            }
            if set(registration) != expected_fields:
                raise ValueError("manifest registration metadata fields do not match schema")
            stored_manifest = registration["manifest"]
            if not isinstance(stored_manifest, dict):
                raise TypeError("stored manifest must be an object")
            stored_manifest_json = json.dumps(
                stored_manifest,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ManifestRegistrationConflict(
                "registration idempotency key belongs to a different or malformed evidence event"
            ) from exc

        expected_record = self._record(manifest, event.record.occurred_at)
        if (
            registration["schema_version"] != _REGISTRATION_SCHEMA_VERSION
            or registration["manifest_sha256"] != manifest.sha256
            or stored_manifest_json != manifest.canonical_json
            or event.record != expected_record
        ):
            raise ManifestRegistrationConflict(
                "registration idempotency key is already bound to different evidence content"
            )

        return ManifestRegistration(
            manifest=manifest,
            record=event.record,
            append_result=self._result_from_event(event),
            idempotency_key=idempotency_key,
        )

    def register(
        self,
        manifest: ValidatedMathematicalToolManifest,
        *,
        registered_at: datetime | None = None,
    ) -> ManifestRegistration:
        if not isinstance(manifest, ValidatedMathematicalToolManifest):
            raise TypeError("manifest must be a ValidatedMathematicalToolManifest")
        timestamp = registered_at if registered_at is not None else datetime.now(timezone.utc)
        if (
            not isinstance(timestamp, datetime)
            or timestamp.tzinfo is None
            or timestamp.utcoffset() is None
        ):
            raise ValueError("registered_at must be a timezone-aware datetime")
        timestamp = timestamp.astimezone(timezone.utc)

        key = self.idempotency_key(manifest)
        existing = self._existing_registration(manifest, key)
        if existing is not None:
            return existing

        record = self._record(manifest, timestamp)
        try:
            result = self._ledger.append(record, key)
        except IdempotencyConflict:
            # A concurrent identical registration may win between the read and append.
            replay = self._existing_registration(manifest, key)
            if replay is None:
                raise
            return replay

        if result.record_hash != record.content_hash:
            raise ManifestRegistrationIntegrityError(
                "ledger append returned a record hash different from the submitted manifest record"
            )
        return ManifestRegistration(
            manifest=manifest,
            record=record,
            append_result=result,
            idempotency_key=key,
        )

    def register_json(
        self,
        raw_manifest: str | bytes,
        *,
        registered_at: datetime | None = None,
    ) -> ManifestRegistration:
        manifest = ValidatedMathematicalToolManifest.from_json(raw_manifest)
        return self.register(manifest, registered_at=registered_at)
