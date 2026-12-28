from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from typing import Any, Sequence

from aletheia.application.ledger import EvidenceLedger
from aletheia.application.ports import (
    AppendDisposition,
    AppendResult,
    ArtifactStore,
    IdempotencyConflict,
)
from aletheia.domain.evidence import ClaimKind, EvidenceRecord, VerificationStatus
from aletheia.domain.event import EvidenceEvent
from aletheia.domain.git_snapshot import (
    GitRepositorySnapshot,
    RepositorySnapshotError,
    git_blob_sha,
)


_IMPORT_DOMAIN = b"ALETHEIA_REPOSITORY_SNAPSHOT_IMPORT_V1\x00"
_IMPORTER_ID = "aletheia.repository-snapshot-importer.v1"
_IMPORT_SCHEMA_VERSION = 1
_DEFAULT_MAX_ARTIFACTS = 64
_DEFAULT_MAX_SINGLE_BYTES = 2 * 1024 * 1024
_DEFAULT_MAX_TOTAL_BYTES = 8 * 1024 * 1024
_DEFAULT_MAX_TREE_ENTRIES = 10_000
_IMPORT_ASSUMPTIONS = (
    "The source commit and recursive Git tree were supplied by an authenticated repository adapter.",
    "The full recursive Git tree SHA and every hydrated Git blob SHA were recomputed locally.",
    "Imported bytes are immutable content-addressed artifacts and were not executed.",
    "Repository provenance does not establish mathematical correctness, license approval, or verifier trust.",
)


class RepositoryImportRejected(RuntimeError):
    """The snapshot or import selection does not satisfy importer policy."""


class RepositoryImportConflict(RuntimeError):
    """An import idempotency key is already bound to different evidence."""


class RepositoryImportIntegrityError(RuntimeError):
    """The evidence ledger or artifact store cannot be reconciled with the import."""


@dataclass(frozen=True, slots=True)
class ImportedArtifact:
    path: str
    mode: str
    git_blob_sha: str
    sha256: str
    size: int


@dataclass(frozen=True, slots=True)
class RepositoryImportResult:
    snapshot: GitRepositorySnapshot
    record: EvidenceRecord
    append_result: AppendResult
    idempotency_key: str
    artifacts: tuple[ImportedArtifact, ...]


class RepositorySnapshotImporter:
    """Import selected, hash-verified files from a complete pinned Git tree."""

    def __init__(
        self,
        ledger: EvidenceLedger,
        artifact_store: ArtifactStore,
        *,
        allowed_path_prefixes: Sequence[str],
        max_artifacts: int = _DEFAULT_MAX_ARTIFACTS,
        max_single_artifact_bytes: int = _DEFAULT_MAX_SINGLE_BYTES,
        max_total_artifact_bytes: int = _DEFAULT_MAX_TOTAL_BYTES,
        max_tree_entries: int = _DEFAULT_MAX_TREE_ENTRIES,
    ) -> None:
        if not isinstance(ledger, EvidenceLedger):
            raise TypeError("ledger must be an EvidenceLedger")
        if not callable(getattr(artifact_store, "put_if_absent", None)) or not callable(
            getattr(artifact_store, "get", None)
        ):
            raise TypeError("artifact_store must implement put_if_absent and get")
        if not isinstance(allowed_path_prefixes, (tuple, list)) or not allowed_path_prefixes:
            raise ValueError("allowed_path_prefixes must be a non-empty tuple or list")
        normalized_prefixes: list[str] = []
        for prefix in allowed_path_prefixes:
            if not isinstance(prefix, str) or not prefix:
                raise ValueError("allowed path prefixes must be non-empty strings")
            directory_prefix = prefix.endswith("/")
            normalized = prefix[:-1] if directory_prefix else prefix
            if (
                not normalized
                or normalized.startswith("/")
                or "\\" in normalized
                or "\x00" in normalized
                or any(segment in {"", ".", ".."} for segment in normalized.split("/"))
            ):
                raise ValueError("allowed path prefixes must be safe relative POSIX paths")
            normalized_prefixes.append(normalized + ("/" if directory_prefix else ""))
        if len(set(normalized_prefixes)) != len(normalized_prefixes):
            raise ValueError("allowed path prefixes must be unique")
        for value, name, maximum in (
            (max_artifacts, "max_artifacts", 1024),
            (max_single_artifact_bytes, "max_single_artifact_bytes", 64 * 1024 * 1024),
            (max_total_artifact_bytes, "max_total_artifact_bytes", 256 * 1024 * 1024),
            (max_tree_entries, "max_tree_entries", 200_000),
        ):
            if type(value) is not int or value < 1 or value > maximum:
                raise ValueError(f"{name} must be an integer between 1 and {maximum}")
        if max_single_artifact_bytes > max_total_artifact_bytes:
            raise ValueError("single artifact limit cannot exceed the total artifact limit")
        self._ledger = ledger
        self._artifact_store = artifact_store
        self._allowed_path_prefixes = tuple(normalized_prefixes)
        self._max_artifacts = max_artifacts
        self._max_single_artifact_bytes = max_single_artifact_bytes
        self._max_total_artifact_bytes = max_total_artifact_bytes
        self._max_tree_entries = max_tree_entries

    def _path_is_allowed(self, path: str) -> bool:
        return any(
            path == prefix or (prefix.endswith("/") and path.startswith(prefix))
            for prefix in self._allowed_path_prefixes
        )

    def validate_requested_paths(self, paths: Sequence[str]) -> tuple[str, ...]:
        """Validate explicit artifact selection before a source adapter performs network I/O."""
        if not isinstance(paths, (tuple, list)) or not paths:
            raise ValueError("requested paths must be a non-empty tuple or list")
        if len(paths) > self._max_artifacts:
            raise RepositoryImportRejected("requested paths exceed the configured artifact count limit")
        normalized: list[str] = []
        for path in paths:
            if not isinstance(path, str) or not path or len(path) > 1024:
                raise RepositoryImportRejected("requested artifact path must be non-empty text of at most 1024 characters")
            if (
                path.startswith("/")
                or "\\" in path
                or "\x00" in path
                or any(ord(character) < 32 or ord(character) == 127 for character in path)
                or any(segment in {"", ".", ".."} for segment in path.split("/"))
            ):
                raise RepositoryImportRejected(f"requested artifact path is unsafe: {path!r}")
            if path in normalized:
                raise ValueError("requested artifact paths must be unique")
            if not self._path_is_allowed(path):
                raise RepositoryImportRejected(
                    f"artifact path is outside the configured allowlist: {path}"
                )
            normalized.append(path)
        return tuple(normalized)

    def _describe_artifacts(self, snapshot: GitRepositorySnapshot) -> tuple[ImportedArtifact, ...]:
        if len(snapshot.entries) > self._max_tree_entries:
            raise RepositoryImportRejected("repository tree exceeds the configured entry limit")
        if not snapshot.hydrated_blobs:
            raise RepositoryImportRejected("snapshot must hydrate at least one selected source artifact")
        if len(snapshot.hydrated_blobs) > self._max_artifacts:
            raise RepositoryImportRejected("snapshot contains more hydrated artifacts than the configured limit")

        total_bytes = 0
        artifacts: list[ImportedArtifact] = []
        for blob in sorted(snapshot.hydrated_blobs, key=lambda item: item.path):
            if not self._path_is_allowed(blob.path):
                raise RepositoryImportRejected(f"artifact path is outside the configured allowlist: {blob.path}")
            entry = snapshot.entry_for(blob.path)
            if entry is None or entry.object_type != "blob" or entry.mode == "120000":
                raise RepositoryImportRejected(f"artifact is not an allowed regular Git blob: {blob.path}")
            size = len(blob.content)
            if size > self._max_single_artifact_bytes:
                raise RepositoryImportRejected(f"artifact exceeds the per-file byte limit: {blob.path}")
            total_bytes += size
            if total_bytes > self._max_total_artifact_bytes:
                raise RepositoryImportRejected("selected artifacts exceed the aggregate byte limit")
            actual_git_sha = git_blob_sha(blob.content)
            if actual_git_sha != entry.sha or size != entry.size:
                raise RepositoryImportRejected(f"artifact failed Git object verification: {blob.path}")
            artifacts.append(
                ImportedArtifact(
                    path=blob.path,
                    mode=entry.mode,
                    git_blob_sha=actual_git_sha,
                    sha256=hashlib.sha256(blob.content).hexdigest(),
                    size=size,
                )
            )
        return tuple(artifacts)

    def _persist_artifacts(
        self,
        snapshot: GitRepositorySnapshot,
        artifacts: tuple[ImportedArtifact, ...],
    ) -> None:
        blobs = {blob.path: blob.content for blob in snapshot.hydrated_blobs}
        for artifact in artifacts:
            content = blobs[artifact.path]
            try:
                self._artifact_store.put_if_absent(artifact.sha256, content)
                persisted = self._artifact_store.get(artifact.sha256)
            except Exception as exc:
                raise RepositoryImportIntegrityError(
                    f"artifact store failed for selected path {artifact.path!r}"
                ) from exc
            if persisted is None or persisted != content:
                raise RepositoryImportIntegrityError(
                    f"artifact store did not preserve the requested bytes for {artifact.path!r}"
                )
            if hashlib.sha256(persisted).hexdigest() != artifact.sha256:
                raise RepositoryImportIntegrityError(
                    f"artifact store returned bytes with an unexpected digest for {artifact.path!r}"
                )

    @staticmethod
    def _idempotency_key(snapshot: GitRepositorySnapshot) -> str:
        digest = hashlib.sha256()
        digest.update(_IMPORT_DOMAIN)
        digest.update(bytes.fromhex(snapshot.snapshot_sha256))
        return digest.hexdigest()

    @staticmethod
    def _build_record(
        snapshot: GitRepositorySnapshot,
        artifacts: tuple[ImportedArtifact, ...],
        occurred_at: datetime,
    ) -> EvidenceRecord:
        artifact_metadata = [
            {
                "path": item.path,
                "mode": item.mode,
                "git_blob_sha": item.git_blob_sha,
                "sha256": item.sha256,
                "size": item.size,
            }
            for item in artifacts
        ]
        metadata: dict[str, Any] = {
            "repository_snapshot_import": {
                "schema_version": _IMPORT_SCHEMA_VERSION,
                "importer_id": _IMPORTER_ID,
                "repository_url": snapshot.repository_url,
                "owner": snapshot.owner,
                "repository": snapshot.repository,
                "ref": snapshot.ref,
                "commit_sha": snapshot.commit_sha,
                "tree_sha": snapshot.tree_sha,
                "snapshot_sha256": snapshot.snapshot_sha256,
                "tree_entry_count": len(snapshot.entries),
                "tree_blob_count": snapshot.blob_count,
                "tree_directory_count": snapshot.tree_count,
                "tree_total_file_bytes": snapshot.total_file_bytes,
                "imported_artifact_count": len(artifacts),
                "imported_artifact_bytes": sum(item.size for item in artifacts),
                "full_git_tree_verified": True,
                "hydrated_git_blobs_verified": True,
                "source_code_executed": False,
                "trust_status_promoted": False,
                "artifacts": artifact_metadata,
            }
        }
        claim_id = (
            f"repository-snapshot:{snapshot.owner}/{snapshot.repository}:"
            f"{snapshot.commit_sha}:{snapshot.snapshot_sha256}"
        )
        statement = (
            f"Imported selected source artifacts from {snapshot.owner}/{snapshot.repository} "
            f"at commit {snapshot.commit_sha}; the complete Git tree and hydrated blob identities "
            "were verified, but source correctness and tool trust were not established."
        )
        return EvidenceRecord(
            claim_id=claim_id,
            statement=statement,
            kind=ClaimKind.DEFINITION,
            status=VerificationStatus.OPEN,
            producer=_IMPORTER_ID,
            occurred_at=occurred_at,
            assumptions=_IMPORT_ASSUMPTIONS,
            source_refs=(
                snapshot.repository_url,
                f"{snapshot.repository_url}/commit/{snapshot.commit_sha}",
            ),
            evidence_refs=tuple(
                reference
                for item in artifacts
                for reference in (f"git-blob:{item.git_blob_sha}", f"sha256:{item.sha256}")
            ),
            metadata_json=json.dumps(
                metadata,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ),
        )

    def _existing_import(
        self,
        snapshot: GitRepositorySnapshot,
        artifacts: tuple[ImportedArtifact, ...],
        idempotency_key: str,
    ) -> RepositoryImportResult | None:
        indexed = self._ledger.get_by_idempotency_key(idempotency_key)
        if indexed is None:
            return None
        event = next(
            (item for item in self._ledger.events() if item.idempotency_key == idempotency_key),
            None,
        )
        if event is None or event.record.content_hash != indexed.record_hash:
            raise RepositoryImportIntegrityError(
                "ledger idempotency index does not match an event in the verified event chain"
            )
        expected = self._build_record(snapshot, artifacts, event.record.occurred_at)
        try:
            metadata = json.loads(event.record.metadata_json)
            stored = metadata["repository_snapshot_import"]
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise RepositoryImportConflict(
                "repository import idempotency key belongs to a different evidence event"
            ) from exc
        if (
            not isinstance(stored, dict)
            or stored.get("schema_version") != _IMPORT_SCHEMA_VERSION
            or stored.get("importer_id") != _IMPORTER_ID
            or event.record != expected
        ):
            raise RepositoryImportConflict(
                "repository import idempotency key is already bound to different evidence content"
            )
        return RepositoryImportResult(
            snapshot=snapshot,
            record=event.record,
            append_result=AppendResult(
                record_hash=event.record.content_hash,
                disposition=AppendDisposition.REPLAYED,
                sequence=event.sequence,
                previous_event_hash=event.previous_event_hash,
                event_hash=event.event_hash,
            ),
            idempotency_key=idempotency_key,
            artifacts=artifacts,
        )

    def import_snapshot(
        self,
        snapshot: GitRepositorySnapshot,
        *,
        imported_at: datetime | None = None,
    ) -> RepositoryImportResult:
        if not isinstance(snapshot, GitRepositorySnapshot):
            raise TypeError("snapshot must be a verified GitRepositorySnapshot")
        timestamp = imported_at if imported_at is not None else datetime.now(timezone.utc)
        if not isinstance(timestamp, datetime) or timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("imported_at must be a timezone-aware datetime")
        timestamp = timestamp.astimezone(timezone.utc)

        artifacts = self._describe_artifacts(snapshot)
        self._persist_artifacts(snapshot, artifacts)
        idempotency_key = self._idempotency_key(snapshot)
        existing = self._existing_import(snapshot, artifacts, idempotency_key)
        if existing is not None:
            return existing

        record = self._build_record(snapshot, artifacts, timestamp)
        try:
            result = self._ledger.append(record, idempotency_key)
        except IdempotencyConflict:
            replay = self._existing_import(snapshot, artifacts, idempotency_key)
            if replay is None:
                raise
            return replay

        if result.record_hash != record.content_hash:
            raise RepositoryImportIntegrityError(
                "ledger append returned a hash different from the submitted repository snapshot record"
            )
        if result.disposition == AppendDisposition.REPLAYED:
            replay = self._existing_import(snapshot, artifacts, idempotency_key)
            if replay is None:
                raise RepositoryImportIntegrityError(
                    "ledger reported a replay but the original import event could not be verified"
                )
            return replay
        return RepositoryImportResult(
            snapshot=snapshot,
            record=record,
            append_result=result,
            idempotency_key=idempotency_key,
            artifacts=artifacts,
        )
