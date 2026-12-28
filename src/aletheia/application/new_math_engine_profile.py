from __future__ import annotations

from aletheia.application.ledger import EvidenceLedger
from aletheia.application.ports import ArtifactStore
from aletheia.application.repository_importer import RepositorySnapshotImporter


NEW_MATH_ENGINE_ALLOWED_PATH_PREFIXES = (
    "README.md",
    "releases/v64/",
    "releases/v65/",
    "src/msc2020-00a05/",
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
