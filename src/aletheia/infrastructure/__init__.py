"""Infrastructure adapters for simulations, durable storage, and migrations."""

from aletheia.infrastructure.memory import InMemoryEvidenceRepository
from aletheia.infrastructure.migrations import MigrationIntegrityError
from aletheia.infrastructure.sqlite import (
    CorruptLedgerError,
    MigrationBackupError,
    RepositoryClosed,
    SQLiteEvidenceRepository,
    SchemaVersionError,
)

__all__ = [
    "CorruptLedgerError",
    "InMemoryEvidenceRepository",
    "MigrationBackupError",
    "MigrationIntegrityError",
    "RepositoryClosed",
    "SQLiteEvidenceRepository",
    "SchemaVersionError",
]
