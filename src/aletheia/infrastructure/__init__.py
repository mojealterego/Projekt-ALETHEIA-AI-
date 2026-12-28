"""Infrastructure adapters for simulations, durable storage, migrations, and recovery."""

from aletheia.infrastructure.github_repository_source import (
    GitHubRepositorySourceAdapter,
    GitHubSourceConfigurationError,
    GitHubSourceError,
    GitHubSourceHTTPError,
    GitHubSourcePayloadError,
    GitHubSourceTransportError,
)
from aletheia.infrastructure.filesystem_artifact_store import (
    ArtifactStoreError,
    ArtifactStoreIntegrityError,
    FilesystemArtifactStore,
)
from aletheia.infrastructure.memory import InMemoryEvidenceRepository
from aletheia.infrastructure.migration_backup import (
    InvalidMigrationBackup,
    MigrationBackupError,
    inspect_pre_migration_backup,
    restore_pre_migration_backup,
)
from aletheia.infrastructure.migrations import MigrationIntegrityError
from aletheia.infrastructure.sqlite import (
    CorruptLedgerError,
    RepositoryClosed,
    SQLiteEvidenceRepository,
    SchemaVersionError,
)
from aletheia.infrastructure.sqlite_transparency import (
    AnchorRegistryIntegrityError,
    AnchorRepositoryClosed,
    AnchorSchemaVersionError,
    SQLiteAnchorRepository,
)
from aletheia.infrastructure.sqlite_witness_outbox import (
    SQLiteWitnessOutbox,
    WitnessOutboxClosed,
    WitnessOutboxConflict,
    WitnessOutboxError,
    WitnessOutboxLeaseError,
    WitnessOutboxSchemaError,
    WitnessOutboxTreeHeadConflict,
)
from aletheia.infrastructure.witness_http import HttpTransparencyWitness

__all__ = [
    "GitHubRepositorySourceAdapter",
    "GitHubSourceConfigurationError",
    "GitHubSourceError",
    "GitHubSourceHTTPError",
    "GitHubSourcePayloadError",
    "GitHubSourceTransportError",
    "ArtifactStoreError",
    "ArtifactStoreIntegrityError",
    "FilesystemArtifactStore",
    "AnchorRegistryIntegrityError",
    "AnchorRepositoryClosed",
    "AnchorSchemaVersionError",
    "CorruptLedgerError",
    "HttpTransparencyWitness",
    "InMemoryEvidenceRepository",
    "InvalidMigrationBackup",
    "MigrationBackupError",
    "MigrationIntegrityError",
    "RepositoryClosed",
    "SQLiteAnchorRepository",
    "SQLiteEvidenceRepository",
    "SQLiteWitnessOutbox",
    "SchemaVersionError",
    "WitnessOutboxClosed",
    "WitnessOutboxConflict",
    "WitnessOutboxError",
    "WitnessOutboxLeaseError",
    "WitnessOutboxSchemaError",
    "WitnessOutboxTreeHeadConflict",
    "inspect_pre_migration_backup",
    "restore_pre_migration_backup",
]
