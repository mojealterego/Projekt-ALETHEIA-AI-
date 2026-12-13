"""Infrastructure adapters for simulations, durable storage, migrations, and recovery."""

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

__all__ = [
    "AnchorRegistryIntegrityError",
    "AnchorRepositoryClosed",
    "AnchorSchemaVersionError",
    "CorruptLedgerError",
    "InMemoryEvidenceRepository",
    "InvalidMigrationBackup",
    "MigrationBackupError",
    "MigrationIntegrityError",
    "RepositoryClosed",
    "SQLiteAnchorRepository",
    "SQLiteEvidenceRepository",
    "SchemaVersionError",
    "inspect_pre_migration_backup",
    "restore_pre_migration_backup",
]
