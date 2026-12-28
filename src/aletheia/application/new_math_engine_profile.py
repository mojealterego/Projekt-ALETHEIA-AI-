from __future__ import annotations

from aletheia.application.ledger import EvidenceLedger
from aletheia.application.ports import ArtifactStore, RepositorySnapshotSource
from aletheia.application.repository_importer import (
    RepositoryImportRejected,
    RepositoryImportResult,
    RepositorySnapshotImporter,
)
from datetime import datetime
from aletheia.domain.git_snapshot import GitRepositorySnapshot


NEW_MATH_ENGINE_ALLOWED_PATH_PREFIXES = (
    "README.md",
    "releases/",
    "src/",
)

NEW_MATH_ENGINE_MAX_ARTIFACTS = 64
NEW_MATH_ENGINE_MAX_SINGLE_ARTIFACT_BYTES = 2 * 1024 * 1024
NEW_MATH_ENGINE_MAX_TOTAL_ARTIFACT_BYTES = 8 * 1024 * 1024
NEW_MATH_ENGINE_MAX_TREE_ENTRIES = 10_000


def create_new_math_engine_importer(
    ledger: EvidenceLedger,
    artifact_store: ArtifactStore,
) -> RepositorySnapshotImporter:
    """Create the constrained NME source importer without embedding private repo credentials."""
    return RepositorySnapshotImporter(
        ledger,
        artifact_store,
        allowed_path_prefixes=NEW_MATH_ENGINE_ALLOWED_PATH_PREFIXES,
        max_artifacts=NEW_MATH_ENGINE_MAX_ARTIFACTS,
        max_single_artifact_bytes=NEW_MATH_ENGINE_MAX_SINGLE_ARTIFACT_BYTES,
        max_total_artifact_bytes=NEW_MATH_ENGINE_MAX_TOTAL_ARTIFACT_BYTES,
        max_tree_entries=NEW_MATH_ENGINE_MAX_TREE_ENTRIES,
    )


class NewMathEngineSourceImportService:
    """Compose the authenticated source port, strict NME profile and Evidence Ledger."""

    def __init__(
        self,
        source: RepositorySnapshotSource,
        ledger: EvidenceLedger,
        artifact_store: ArtifactStore,
    ) -> None:
        if not callable(getattr(source, "fetch_snapshot", None)):
            raise TypeError("source must implement fetch_snapshot")
        self._source = source
        self._importer = create_new_math_engine_importer(ledger, artifact_store)

    def import_at_commit(
        self,
        owner: str,
        repository: str,
        commit_sha: str,
        include_paths: tuple[str, ...] | list[str],
        *,
        imported_at: datetime | None = None,
    ) -> RepositoryImportResult:
        if not isinstance(owner, str) or not owner:
            raise ValueError("owner must be non-empty text")
        if not isinstance(repository, str) or not repository:
            raise ValueError("repository must be non-empty text")
        if (
            not isinstance(commit_sha, str)
            or len(commit_sha) != 40
            or any(character not in "0123456789abcdef" for character in commit_sha)
        ):
            raise ValueError("commit_sha must be a pinned lowercase 40-character Git SHA-1")
        if not isinstance(include_paths, (tuple, list)) or not include_paths:
            raise ValueError("include_paths must be a non-empty tuple or list")
        if len(include_paths) > NEW_MATH_ENGINE_MAX_ARTIFACTS:
            raise ValueError("include_paths exceeds the NME selected artifact count limit")
        selected_paths = tuple(include_paths)
        if any(not isinstance(path, str) or not path for path in selected_paths):
            raise ValueError("include_paths must contain non-empty strings")
        if len(set(selected_paths)) != len(selected_paths):
            raise ValueError("include_paths must not contain duplicates")
        snapshot = self._source.fetch_snapshot(
            owner,
            repository,
            commit_sha,
            selected_paths,
        )
        if not isinstance(snapshot, GitRepositorySnapshot):
            raise TypeError("repository source must return a verified GitRepositorySnapshot")
        if (
            snapshot.owner.casefold() != owner.casefold()
            or snapshot.repository.casefold() != repository.casefold()
            or snapshot.commit_sha != commit_sha
            or snapshot.ref != f"commit:{commit_sha}"
        ):
            raise RepositoryImportRejected(
                "repository source returned a snapshot that does not match the requested owner/repository/commit pin"
            )
        hydrated_paths = tuple(blob.path for blob in snapshot.hydrated_blobs)
        if len(hydrated_paths) != len(selected_paths) or set(hydrated_paths) != set(selected_paths):
            raise RepositoryImportRejected(
                "repository source returned a hydrated blob set different from the explicit import selection"
            )
        return self._importer.import_snapshot(snapshot, imported_at=imported_at)


def create_new_math_engine_source_import_service(
    source: RepositorySnapshotSource,
    ledger: EvidenceLedger,
    artifact_store: ArtifactStore,
) -> NewMathEngineSourceImportService:
    return NewMathEngineSourceImportService(source, ledger, artifact_store)
