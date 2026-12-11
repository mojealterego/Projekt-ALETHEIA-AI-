from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import sqlite3


class SchemaVersionError(RuntimeError):
    """Raised when the database schema is newer than this application supports."""


class MigrationIntegrityError(RuntimeError):
    """Raised when persisted migration history does not match the migration registry."""


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    migration_id: str
    statements: tuple[str, ...]

    @property
    def checksum(self) -> str:
        canonical = "\n-- ALETHEIA MIGRATION STATEMENT --\n".join(self.statements)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


MIGRATIONS = (
    Migration(
        version=1,
        migration_id="001_initial_evidence_events",
        statements=(
            """CREATE TABLE IF NOT EXISTS evidence_events (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                idempotency_key TEXT NOT NULL UNIQUE CHECK(length(trim(idempotency_key)) > 0),
                record_hash TEXT NOT NULL CHECK(length(record_hash) = 64),
                canonical_json TEXT NOT NULL
            )""",
            """CREATE TRIGGER IF NOT EXISTS evidence_events_no_update
                BEFORE UPDATE ON evidence_events
                BEGIN SELECT RAISE(ABORT, 'evidence ledger is append-only'); END""",
            """CREATE TRIGGER IF NOT EXISTS evidence_events_no_delete
                BEFORE DELETE ON evidence_events
                BEGIN SELECT RAISE(ABORT, 'evidence ledger is append-only'); END""",
        ),
    ),
    Migration(
        version=2,
        migration_id="002_index_evidence_hash",
        statements=(
            "CREATE INDEX IF NOT EXISTS evidence_events_hash_idx ON evidence_events(record_hash)",
        ),
    ),
)


_CREATE_MIGRATION_HISTORY = """CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY CHECK(version > 0),
    migration_id TEXT NOT NULL UNIQUE,
    checksum TEXT NOT NULL CHECK(length(checksum) = 64),
    applied_at TEXT NOT NULL
)"""
_CREATE_MIGRATION_HISTORY_NO_UPDATE = """CREATE TRIGGER IF NOT EXISTS schema_migrations_no_update
    BEFORE UPDATE ON schema_migrations
    BEGIN SELECT RAISE(ABORT, 'migration history is append-only'); END"""
_CREATE_MIGRATION_HISTORY_NO_DELETE = """CREATE TRIGGER IF NOT EXISTS schema_migrations_no_delete
    BEFORE DELETE ON schema_migrations
    BEGIN SELECT RAISE(ABORT, 'migration history is append-only'); END"""


def _table_exists(connection: sqlite3.Connection, table_name: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?", (table_name,)
    ).fetchone()
    return row is not None


def _ensure_migration_history(connection: sqlite3.Connection) -> None:
    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute(_CREATE_MIGRATION_HISTORY)
        connection.execute(_CREATE_MIGRATION_HISTORY_NO_UPDATE)
        connection.execute(_CREATE_MIGRATION_HISTORY_NO_DELETE)
        connection.execute("COMMIT")
    except Exception:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


def _validate_legacy_v1_schema(connection: sqlite3.Connection) -> None:
    if not _table_exists(connection, "evidence_events"):
        raise MigrationIntegrityError("schema version 1 is missing evidence_events table")
    column_rows = connection.execute("PRAGMA table_info(evidence_events)").fetchall()
    columns = {row[1]: row for row in column_rows}
    required = {"sequence", "idempotency_key", "record_hash", "canonical_json"}
    if set(columns) != required:
        raise MigrationIntegrityError("schema version 1 evidence_events columns do not match registry")
    if columns["sequence"][5] != 1 or any(
        columns[name][3] != 1 for name in ("idempotency_key", "record_hash", "canonical_json")
    ):
        raise MigrationIntegrityError("schema version 1 evidence_events constraints do not match registry")
    unique_indexes = connection.execute("PRAGMA index_list(evidence_events)").fetchall()
    has_idempotency_unique = False
    for index in unique_indexes:
        if index[2] == 1:
            index_name = str(index[1]).replace("'", "''")
            indexed_columns = connection.execute(f"PRAGMA index_info('{index_name}')").fetchall()
            if tuple(row[2] for row in indexed_columns) == ("idempotency_key",):
                has_idempotency_unique = True
                break
    if not has_idempotency_unique:
        raise MigrationIntegrityError("schema version 1 idempotency uniqueness constraint is missing")
    trigger_rows = connection.execute(
        "SELECT name, sql FROM sqlite_schema WHERE type = 'trigger' AND tbl_name = 'evidence_events'"
    ).fetchall()
    triggers = {row[0]: (row[1] or "").upper() for row in trigger_rows}
    for trigger_name, operation in (
        ("evidence_events_no_update", "BEFORE UPDATE"),
        ("evidence_events_no_delete", "BEFORE DELETE"),
    ):
        definition = triggers.get(trigger_name)
        if definition is None or operation not in definition or "RAISE(ABORT" not in definition:
            raise MigrationIntegrityError("schema version 1 append-only triggers are missing or invalid")


def _record_legacy_v1(connection: sqlite3.Connection) -> None:
    migration = MIGRATIONS[0]
    _validate_legacy_v1_schema(connection)
    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute(
            "INSERT INTO schema_migrations(version, migration_id, checksum, applied_at) "
            "VALUES (?, ?, ?, ?)",
            (
                migration.version,
                migration.migration_id,
                migration.checksum,
                datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z"),
            ),
        )
        connection.execute("COMMIT")
    except Exception:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


def _apply_migration(connection: sqlite3.Connection, migration: Migration) -> None:
    connection.execute("BEGIN IMMEDIATE")
    try:
        for statement in migration.statements:
            connection.execute(statement)
        connection.execute(
            "INSERT INTO schema_migrations(version, migration_id, checksum, applied_at) "
            "VALUES (?, ?, ?, ?)",
            (
                migration.version,
                migration.migration_id,
                migration.checksum,
                datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z"),
            ),
        )
        connection.execute(f"PRAGMA user_version = {migration.version}")
        connection.execute("COMMIT")
    except Exception:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


def _verify_history(connection: sqlite3.Connection, current_version: int) -> None:
    if not _table_exists(connection, "schema_migrations"):
        raise MigrationIntegrityError("schema_migrations table is missing")
    history_triggers = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_schema WHERE type = 'trigger' AND tbl_name = 'schema_migrations'"
        ).fetchall()
    }
    if not {"schema_migrations_no_update", "schema_migrations_no_delete"}.issubset(history_triggers):
        raise MigrationIntegrityError("migration history append-only triggers are missing")
    rows = connection.execute(
        "SELECT version, migration_id, checksum FROM schema_migrations ORDER BY version"
    ).fetchall()
    expected = MIGRATIONS[:current_version]
    if len(rows) != len(expected):
        raise MigrationIntegrityError("migration history length does not match schema version")
    for row, migration in zip(rows, expected, strict=True):
        if (
            int(row["version"]) != migration.version
            or row["migration_id"] != migration.migration_id
            or row["checksum"] != migration.checksum
        ):
            raise MigrationIntegrityError("persisted migration checksum or identity does not match registry")


def apply_schema_migrations(connection: sqlite3.Connection) -> int:
    """Upgrade a database atomically, recording immutable, checksummed migrations."""
    version_row = connection.execute("PRAGMA user_version").fetchone()
    current_version = int(version_row[0])
    latest_version = MIGRATIONS[-1].version
    if current_version < 0 or current_version > latest_version:
        raise SchemaVersionError(
            f"database schema version {current_version} is outside supported range 0..{latest_version}"
        )

    if not _table_exists(connection, "schema_migrations"):
        if current_version == 1:
            _ensure_migration_history(connection)
            _record_legacy_v1(connection)
        elif current_version == 0:
            _ensure_migration_history(connection)
        else:
            raise MigrationIntegrityError("migration history is missing for a versioned database")

    if current_version == 0:
        for migration in MIGRATIONS:
            _apply_migration(connection, migration)
            current_version = migration.version
    else:
        _verify_history(connection, current_version)
        for migration in MIGRATIONS[current_version:]:
            _apply_migration(connection, migration)
            current_version = migration.version

    _verify_history(connection, current_version)
    return current_version
