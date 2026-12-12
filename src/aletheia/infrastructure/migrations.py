from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import sqlite3
from typing import Callable
from pathlib import Path

from aletheia.domain.event import GENESIS_EVENT_HASH, compute_event_hash
from aletheia.infrastructure.migration_backup import create_pre_migration_backup


class SchemaVersionError(RuntimeError):
    """Raised when the database schema is newer than this application supports."""


class MigrationIntegrityError(RuntimeError):
    """Raised when persisted migration history does not match the migration registry."""


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    migration_id: str
    statements: tuple[str, ...]
    backfill_id: str | None = None
    backfill: Callable[[sqlite3.Connection], None] | None = None

    @property
    def checksum(self) -> str:
        canonical = "\n-- ALETHEIA MIGRATION STATEMENT --\n".join(self.statements)
        if self.backfill_id is not None:
            canonical += "\n-- ALETHEIA MIGRATION BACKFILL --\n" + self.backfill_id
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _backfill_event_chain(connection: sqlite3.Connection) -> None:
    previous_hash = GENESIS_EVENT_HASH
    rows = connection.execute(
        "SELECT sequence, idempotency_key, record_hash FROM evidence_events ORDER BY sequence ASC"
    ).fetchall()
    for expected_sequence, row in enumerate(rows, start=1):
        sequence = int(row["sequence"])
        if sequence != expected_sequence:
            raise MigrationIntegrityError("legacy evidence sequence is not contiguous")
        event_hash = compute_event_hash(
            sequence, row["idempotency_key"], row["record_hash"], previous_hash
        )
        connection.execute(
            "INSERT INTO evidence_event_chain(sequence, idempotency_key, record_hash, "
            "previous_event_hash, event_hash) VALUES (?, ?, ?, ?, ?)",
            (sequence, row["idempotency_key"], row["record_hash"], previous_hash, event_hash),
        )
        previous_hash = event_hash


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
    Migration(
        version=3,
        migration_id="003_append_only_event_hash_chain",
        statements=(
            """CREATE TABLE evidence_event_chain (
                sequence INTEGER PRIMARY KEY,
                idempotency_key TEXT NOT NULL UNIQUE,
                record_hash TEXT NOT NULL CHECK(length(record_hash) = 64),
                previous_event_hash TEXT NOT NULL CHECK(length(previous_event_hash) = 64),
                event_hash TEXT NOT NULL UNIQUE CHECK(length(event_hash) = 64),
                FOREIGN KEY(sequence) REFERENCES evidence_events(sequence),
                FOREIGN KEY(idempotency_key) REFERENCES evidence_events(idempotency_key)
            )""",
            """CREATE TRIGGER evidence_event_chain_no_update
                BEFORE UPDATE ON evidence_event_chain
                BEGIN SELECT RAISE(ABORT, 'evidence event chain is append-only'); END""",
            """CREATE TRIGGER evidence_event_chain_no_delete
                BEFORE DELETE ON evidence_event_chain
                BEGIN SELECT RAISE(ABORT, 'evidence event chain is append-only'); END""",
        ),
        backfill_id="event-chain-sha256-v1",
        backfill=_backfill_event_chain,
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


def _ensure_migration_history_in_transaction(connection: sqlite3.Connection) -> None:
    connection.execute(_CREATE_MIGRATION_HISTORY)
    connection.execute(_CREATE_MIGRATION_HISTORY_NO_UPDATE)
    connection.execute(_CREATE_MIGRATION_HISTORY_NO_DELETE)


def _ensure_migration_history(connection: sqlite3.Connection) -> None:
    connection.execute("BEGIN IMMEDIATE")
    try:
        _ensure_migration_history_in_transaction(connection)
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


def _record_legacy_v1_in_transaction(connection: sqlite3.Connection) -> None:
    migration = MIGRATIONS[0]
    _validate_legacy_v1_schema(connection)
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


def _record_legacy_v1(connection: sqlite3.Connection) -> None:
    connection.execute("BEGIN IMMEDIATE")
    try:
        _record_legacy_v1_in_transaction(connection)
        connection.execute("COMMIT")
    except Exception:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


def _apply_migration_in_transaction(
    connection: sqlite3.Connection, migration: Migration
) -> None:
    for statement in migration.statements:
        connection.execute(statement)
    if migration.backfill is not None:
        migration.backfill(connection)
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


def _apply_migration(connection: sqlite3.Connection, migration: Migration) -> None:
    connection.execute("BEGIN IMMEDIATE")
    try:
        _apply_migration_in_transaction(connection, migration)
        connection.execute("COMMIT")
    except Exception:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


def _verify_history(connection: sqlite3.Connection, current_version: int) -> None:
    if not _table_exists(connection, "schema_migrations"):
        raise MigrationIntegrityError("schema_migrations table is missing")
    history_triggers = {
        row[0]: (row[1] or "").upper()
        for row in connection.execute(
            "SELECT name, sql FROM sqlite_schema WHERE type = 'trigger' AND tbl_name = 'schema_migrations'"
        ).fetchall()
    }
    for trigger_name, operation in (
        ("schema_migrations_no_update", "BEFORE UPDATE"),
        ("schema_migrations_no_delete", "BEFORE DELETE"),
    ):
        definition = history_triggers.get(trigger_name)
        if definition is None or operation not in definition or "RAISE(ABORT" not in definition:
            raise MigrationIntegrityError("migration history append-only triggers are missing or invalid")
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
    if current_version >= 3:
        if not _table_exists(connection, "evidence_event_chain"):
            raise MigrationIntegrityError("evidence event hash chain table is missing")
        chain_triggers = {
            row[0]: (row[1] or "").upper()
            for row in connection.execute(
                "SELECT name, sql FROM sqlite_schema WHERE type = 'trigger' "
                "AND tbl_name = 'evidence_event_chain'"
            ).fetchall()
        }
        for trigger_name, operation in (
            ("evidence_event_chain_no_update", "BEFORE UPDATE"),
            ("evidence_event_chain_no_delete", "BEFORE DELETE"),
        ):
            definition = chain_triggers.get(trigger_name)
            if definition is None or operation not in definition or "RAISE(ABORT" not in definition:
                raise MigrationIntegrityError("evidence event hash chain append-only triggers are missing or invalid")
        previous_hash = GENESIS_EVENT_HASH
        chain_count = int(connection.execute("SELECT COUNT(*) FROM evidence_event_chain").fetchone()[0])
        event_count = int(connection.execute("SELECT COUNT(*) FROM evidence_events").fetchone()[0])
        if chain_count != event_count:
            raise MigrationIntegrityError("evidence event hash chain length does not match event ledger")
        chain_rows = connection.execute(
            "SELECT c.sequence, c.idempotency_key, c.record_hash, c.previous_event_hash, c.event_hash, "
            "e.idempotency_key AS event_idempotency_key, e.record_hash AS event_record_hash "
            "FROM evidence_event_chain AS c JOIN evidence_events AS e ON e.sequence = c.sequence "
            "ORDER BY c.sequence ASC"
        ).fetchall()
        if len(chain_rows) != event_count:
            raise MigrationIntegrityError("evidence event hash chain contains an orphaned entry")
        for expected_sequence, row in enumerate(chain_rows, start=1):
            sequence = int(row["sequence"])
            expected_hash = compute_event_hash(
                sequence, row["idempotency_key"], row["record_hash"], previous_hash
            )
            if (
                sequence != expected_sequence
                or row["idempotency_key"] != row["event_idempotency_key"]
                or row["record_hash"] != row["event_record_hash"]
            ):
                raise MigrationIntegrityError("evidence event hash chain row does not match its base event")
            if row["previous_event_hash"] != previous_hash or row["event_hash"] != expected_hash:
                raise MigrationIntegrityError("evidence event hash chain integrity check failed")
            previous_hash = expected_hash


def apply_schema_migrations(
    connection: sqlite3.Connection,
    backup_directory: str | Path | None = None,
    backup_callback: Callable[[Path], None] | None = None,
) -> int:
    """Back up and upgrade a database in one reserved SQLite write transaction."""
    if not isinstance(connection, sqlite3.Connection):
        raise TypeError("connection must be a sqlite3.Connection")
    if backup_callback is not None and not callable(backup_callback):
        raise TypeError("backup_callback must be callable")

    initial_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    latest_version = MIGRATIONS[-1].version
    if initial_version < 0 or initial_version > latest_version:
        raise SchemaVersionError(
            f"database schema version {initial_version} is outside supported range 0..{latest_version}"
        )
    if initial_version == latest_version:
        _verify_history(connection, initial_version)
        return initial_version

    connection.execute("BEGIN IMMEDIATE")
    try:
        current_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if current_version < 0 or current_version > latest_version:
            raise SchemaVersionError(
                f"database schema version {current_version} is outside supported range 0..{latest_version}"
            )
        if current_version == latest_version:
            _verify_history(connection, current_version)
            connection.execute("COMMIT")
            return current_version

        pending = [
            {
                "version": migration.version,
                "migration_id": migration.migration_id,
                "checksum": migration.checksum,
            }
            for migration in MIGRATIONS[current_version:]
        ]
        backup_path = create_pre_migration_backup(
            connection,
            latest_version,
            backup_directory=backup_directory,
            pending_migrations=pending,
        )
        if backup_path is not None and backup_callback is not None:
            backup_callback(backup_path)

        if not _table_exists(connection, "schema_migrations"):
            if current_version == 1:
                _ensure_migration_history_in_transaction(connection)
                _record_legacy_v1_in_transaction(connection)
            elif current_version == 0:
                _ensure_migration_history_in_transaction(connection)
            else:
                raise MigrationIntegrityError("migration history is missing for a versioned database")

        if current_version == 0:
            for migration in MIGRATIONS:
                _apply_migration_in_transaction(connection, migration)
                current_version = migration.version
        else:
            _verify_history(connection, current_version)
            for migration in MIGRATIONS[current_version:]:
                _apply_migration_in_transaction(connection, migration)
                current_version = migration.version

        _verify_history(connection, current_version)
        connection.execute("COMMIT")
        return current_version
    except Exception:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise
