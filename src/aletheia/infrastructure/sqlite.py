from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from os import fspath
from pathlib import Path
import sqlite3
import tempfile
from threading import RLock
from typing import Any

from aletheia.application.ports import (
    AppendDisposition,
    AppendResult,
    ClaimConcurrencyConflict,
    IdempotencyConflict,
)
from aletheia.domain.evidence import ClaimKind, EvidenceRecord, VerificationStatus
from aletheia.domain.event import EvidenceEvent, GENESIS_EVENT_HASH
from aletheia.infrastructure.migration_backup import (
    InvalidMigrationBackup,
    MigrationBackupError,
    restore_pre_migration_backup,
)
from aletheia.infrastructure.migrations import (
    MIGRATIONS,
    MigrationIntegrityError,
    SchemaVersionError,
    _validate_legacy_v1_schema,
    _verify_history,
    apply_schema_migrations,
)




def _sqlite_dump_hash(connection: sqlite3.Connection) -> str:
    digest = hashlib.sha256()
    for line in connection.iterdump():
        digest.update(line.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _sqlite_schema_snapshot(connection: sqlite3.Connection) -> tuple[tuple[str, str, str, str], ...]:
    rows = connection.execute(
        "SELECT type, name, tbl_name, COALESCE(sql, '') FROM sqlite_schema "
        "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
    ).fetchall()
    return tuple(tuple(str(value) for value in row) for row in rows)


def _sqlite_table_counts(connection: sqlite3.Connection) -> tuple[tuple[str, int], ...]:
    rows = connection.execute(
        "SELECT name FROM sqlite_schema WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name"
    ).fetchall()
    counts: list[tuple[str, int]] = []
    for row in rows:
        table_name = str(row[0])
        escaped_name = table_name.replace('"', '""')
        count = int(connection.execute(f'SELECT COUNT(*) FROM "{escaped_name}"').fetchone()[0])
        counts.append((table_name, count))
    return tuple(counts)


def _verified_sqlite_snapshot(
    source: sqlite3.Connection,
    destination: Path,
    expected_schema_version: int,
) -> Path:
    """Atomically publish a verified SQLite snapshot without replacing any file."""
    temporary_path: Path | None = None
    published = False
    completed = False
    try:
        if destination.exists():
            raise FileExistsError(f"snapshot destination already exists: {destination}")
        source_check = source.execute("PRAGMA integrity_check").fetchone()
        if source_check is None or source_check[0] != "ok":
            raise MigrationBackupError("source SQLite database failed integrity_check")
        source_version = int(source.execute("PRAGMA user_version").fetchone()[0])
        if source_version != expected_schema_version:
            raise MigrationBackupError("source schema version changed during snapshot creation")
        source_schema = _sqlite_schema_snapshot(source)
        source_counts = _sqlite_table_counts(source)
        source_dump_hash = _sqlite_dump_hash(source)

        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
        )
        os.close(descriptor)
        temporary_path = Path(temporary_name)
        backup_connection = sqlite3.connect(str(temporary_path), isolation_level=None)
        try:
            source.backup(backup_connection)
            integrity = backup_connection.execute("PRAGMA integrity_check").fetchone()
            if integrity is None or integrity[0] != "ok":
                raise MigrationBackupError("snapshot SQLite database failed integrity_check")
            copied_version = int(backup_connection.execute("PRAGMA user_version").fetchone()[0])
            if copied_version != expected_schema_version:
                raise MigrationBackupError("snapshot schema version does not match source")
            if _sqlite_schema_snapshot(backup_connection) != source_schema:
                raise MigrationBackupError("snapshot schema does not match source")
            if _sqlite_table_counts(backup_connection) != source_counts:
                raise MigrationBackupError("snapshot table counts do not match source")
            if _sqlite_dump_hash(backup_connection) != source_dump_hash:
                raise MigrationBackupError("snapshot logical contents do not match source")
        finally:
            backup_connection.close()

        with temporary_path.open("rb") as snapshot_file:
            os.fsync(snapshot_file.fileno())
        os.link(temporary_path, destination)
        published = True
        temporary_path.unlink()
        temporary_path = None
        directory_descriptor = os.open(destination.parent, os.O_RDONLY)
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
        completed = True
        return destination
    except FileExistsError:
        raise
    except MigrationBackupError:
        raise
    except (OSError, sqlite3.Error) as exc:
        raise MigrationBackupError("could not create and publish a verified SQLite snapshot") from exc
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        if published and not completed:
            destination.unlink(missing_ok=True)


def _validate_snapshot_database(connection: sqlite3.Connection) -> int:
    integrity = connection.execute("PRAGMA integrity_check").fetchone()
    if integrity is None or integrity[0] != "ok":
        raise CorruptLedgerError("backup SQLite database failed integrity_check")
    version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    latest = MIGRATIONS[-1].version
    if version < 0 or version > latest:
        raise SchemaVersionError(
            f"backup schema version {version} is outside supported range 0..{latest}"
        )
    if version == 0:
        if _sqlite_schema_snapshot(connection):
            raise MigrationIntegrityError("schema version 0 backup contains an unversioned schema")
    elif version == 1:
        _validate_legacy_v1_schema(connection)
    else:
        _verify_history(connection, version)
    return version


class RepositoryClosed(RuntimeError):
    """Raised when an operation is attempted after the connection is closed."""


class CorruptLedgerError(RuntimeError):
    """Raised when a stored event fails canonical or hash verification."""


class SQLiteEvidenceRepository:
    """Transactional append-only evidence repository backed by SQLite."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        migration_backup_dir: str | Path | None = None,
    ) -> None:
        raw_path = fspath(database_path)
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError("database_path must be a non-empty string or Path")
        if raw_path != ":memory:":
            expanded_path = Path(raw_path).expanduser().resolve()
            expanded_path.parent.mkdir(parents=True, exist_ok=True)
            raw_path = str(expanded_path)

        if migration_backup_dir is not None:
            backup_dir_value = fspath(migration_backup_dir)
            if not isinstance(backup_dir_value, str) or not backup_dir_value.strip():
                raise ValueError("migration_backup_dir must be a non-empty filesystem path")
            self._migration_backup_dir: Path | None = Path(backup_dir_value).expanduser().resolve()
        elif raw_path != ":memory:":
            self._migration_backup_dir = Path(raw_path).parent / ".aletheia-backups"
        else:
            self._migration_backup_dir = None

        self._database_path = None if raw_path == ":memory:" else Path(raw_path)
        self._pre_migration_backup_path: Path | None = None
        self._lock = RLock()
        self._closed = False
        self._connection = sqlite3.connect(
            raw_path,
            timeout=5.0,
            isolation_level=None,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        try:
            self._connection.execute("PRAGMA foreign_keys = ON")
            self._connection.execute("PRAGMA busy_timeout = 5000")
            # The migration runner captures its pre-migration snapshot before it
            # mutates schema or journal mode. WAL is enabled only afterwards.
            self._initialize_schema()
            if self._database_path is not None:
                self._connection.execute("PRAGMA journal_mode = WAL")
        except Exception:
            self._connection.close()
            self._closed = True
            raise

    def _remember_migration_backup(self, path: Path) -> None:
        self._pre_migration_backup_path = path

    @property
    def pre_migration_backup_path(self) -> Path | None:
        """Verified snapshot created before the schema upgrade, if an upgrade occurred."""
        return self._pre_migration_backup_path

    @property
    def last_migration_backup(self) -> Path | None:
        """Compatibility alias for the most recent pre-migration snapshot."""
        return self._pre_migration_backup_path

    @property
    def schema_version(self) -> int:
        """Return the persisted SQLite schema version for this open repository."""
        with self._lock:
            self._ensure_open()
            row = self._connection.execute("PRAGMA user_version").fetchone()
            if row is None:
                raise MigrationIntegrityError("SQLite did not return a schema version")
            return int(row[0])

    def _initialize_schema(self) -> None:
        apply_schema_migrations(
            self._connection,
            backup_directory=self._migration_backup_dir,
            backup_callback=self._remember_migration_backup,
        )

    def _ensure_open(self) -> None:
        if self._closed:
            raise RepositoryClosed("SQLite evidence repository is closed")

    @staticmethod
    def _decode_record(canonical_json: str, expected_hash: str) -> EvidenceRecord:
        try:
            data: Any = json.loads(canonical_json)
            if not isinstance(data, dict):
                raise ValueError("event payload is not an object")
            expected_fields = {
                "claim_id", "statement", "kind", "status", "producer", "occurred_at",
                "assumptions", "source_refs", "evidence_refs", "metadata",
            }
            if set(data) != expected_fields:
                raise ValueError("event payload has an unexpected schema")
            if not isinstance(data["metadata"], dict):
                raise ValueError("event metadata is not an object")
            if not isinstance(data["occurred_at"], str):
                raise ValueError("event timestamp is not a string")
            timestamp = datetime.fromisoformat(data["occurred_at"].replace("Z", "+00:00"))
            metadata_json = json.dumps(
                data["metadata"], ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            )
            record = EvidenceRecord(
                claim_id=data["claim_id"],
                statement=data["statement"],
                kind=ClaimKind(data["kind"]),
                status=VerificationStatus(data["status"]),
                producer=data["producer"],
                occurred_at=timestamp,
                assumptions=tuple(data["assumptions"]),
                source_refs=tuple(data["source_refs"]),
                evidence_refs=tuple(data["evidence_refs"]),
                metadata_json=metadata_json,
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError, RecursionError) as exc:
            raise CorruptLedgerError("stored evidence event is invalid") from exc
        if record.canonical_json() != canonical_json or record.content_hash != expected_hash:
            raise CorruptLedgerError("stored evidence event failed canonical/hash verification")
        return record

    def _append_in_transaction(self, record: EvidenceRecord, key: str) -> AppendResult:
        existing = self._connection.execute(
            "SELECT e.sequence, e.record_hash, c.previous_event_hash, c.event_hash "
            "FROM evidence_events AS e JOIN evidence_event_chain AS c "
            "ON c.sequence = e.sequence WHERE e.idempotency_key = ?",
            (key,),
        ).fetchone()
        if existing is not None:
            if existing["record_hash"] != record.content_hash:
                raise IdempotencyConflict(
                    "idempotency key already belongs to a different evidence record"
                )
            return AppendResult(
                record_hash=existing["record_hash"],
                disposition=AppendDisposition.REPLAYED,
                sequence=int(existing["sequence"]),
                previous_event_hash=existing["previous_event_hash"],
                event_hash=existing["event_hash"],
            )

        previous = self._connection.execute(
            "SELECT event_hash FROM evidence_event_chain ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        previous_hash = previous["event_hash"] if previous is not None else GENESIS_EVENT_HASH
        cursor = self._connection.execute(
            "INSERT INTO evidence_events (idempotency_key, record_hash, canonical_json) "
            "VALUES (?, ?, ?)",
            (key, record.content_hash, record.canonical_json()),
        )
        sequence = int(cursor.lastrowid)
        event = EvidenceEvent.create(sequence, key, record, previous_hash)
        self._connection.execute(
            "INSERT INTO evidence_event_chain (sequence, idempotency_key, record_hash, "
            "previous_event_hash, event_hash) VALUES (?, ?, ?, ?, ?)",
            (sequence, key, record.content_hash, previous_hash, event.event_hash),
        )
        return AppendResult(
            record_hash=record.content_hash,
            disposition=AppendDisposition.CREATED,
            sequence=sequence,
            previous_event_hash=previous_hash,
            event_hash=event.event_hash,
        )

    def append(self, record: EvidenceRecord, idempotency_key: str) -> AppendResult:
        if not isinstance(record, EvidenceRecord):
            raise TypeError("record must be an EvidenceRecord")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key must be a non-empty string")
        key = idempotency_key.strip()
        if "\x00" in key:
            raise ValueError("idempotency_key must not contain NUL characters")
        with self._lock:
            self._ensure_open()
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                result = self._append_in_transaction(record, key)
                self._connection.execute("COMMIT")
                return result
            except Exception:
                if self._connection.in_transaction:  # pragma: no branch - transaction guard
                    self._connection.execute("ROLLBACK")
                raise

    def compare_and_append(
        self,
        record: EvidenceRecord,
        idempotency_key: str,
        claim_id: str,
        expected_previous_event_hash: str | None,
    ) -> AppendResult:
        if not isinstance(record, EvidenceRecord):
            raise TypeError("record must be an EvidenceRecord")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key must be a non-empty string")
        if "\x00" in idempotency_key:
            raise ValueError("idempotency_key must not contain NUL characters")
        if not isinstance(claim_id, str) or not claim_id.strip():
            raise ValueError("claim_id must be a non-empty string")
        normalized_claim_id = claim_id.strip()
        if record.claim_id != normalized_claim_id:
            raise ValueError("claim_id must match record.claim_id")
        if expected_previous_event_hash is not None and (
            not isinstance(expected_previous_event_hash, str)
            or len(expected_previous_event_hash) != 64
            or any(character not in "0123456789abcdef" for character in expected_previous_event_hash)
        ):
            raise ValueError("expected_previous_event_hash must be a SHA-256 digest or None")
        key = idempotency_key.strip()
        with self._lock:
            self._ensure_open()
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                existing = self._connection.execute(
                    "SELECT record_hash FROM evidence_events WHERE idempotency_key = ?", (key,)
                ).fetchone()
                if existing is not None:
                    result = self._append_in_transaction(record, key)
                    self._connection.execute("COMMIT")
                    return result

                current_events = self.list_events()
                current = next(
                    (event for event in reversed(current_events)
                     if event.record.claim_id == normalized_claim_id),
                    None,
                )
                actual_hash = current.event_hash if current is not None else None
                if actual_hash != expected_previous_event_hash:
                    raise ClaimConcurrencyConflict(
                        "claim head changed before compare-and-append"
                    )
                result = self._append_in_transaction(record, key)
                self._connection.execute("COMMIT")
                return result
            except Exception:
                if self._connection.in_transaction:  # pragma: no branch - transaction guard
                    self._connection.execute("ROLLBACK")
                raise

    def get_by_idempotency_key(self, idempotency_key: str) -> AppendResult | None:
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key must be a non-empty string")
        with self._lock:
            self._ensure_open()
            row = self._connection.execute(
                "SELECT e.sequence, e.record_hash, c.previous_event_hash, c.event_hash "
                "FROM evidence_events AS e JOIN evidence_event_chain AS c "
                "ON c.sequence = e.sequence WHERE e.idempotency_key = ?",
                (idempotency_key.strip(),),
            ).fetchone()
            if row is None:
                return None
            return AppendResult(
                record_hash=row["record_hash"],
                disposition=AppendDisposition.CREATED,
                sequence=int(row["sequence"]),
                previous_event_hash=row["previous_event_hash"],
                event_hash=row["event_hash"],
            )

    def list_records(self) -> tuple[EvidenceRecord, ...]:
        return tuple(event.record for event in self.list_events())

    def list_events(self) -> tuple[EvidenceEvent, ...]:
        with self._lock:
            self._ensure_open()
            rows = self._connection.execute(
                "SELECT e.sequence, e.idempotency_key, e.record_hash, e.canonical_json, "
                "c.previous_event_hash, c.event_hash "
                "FROM evidence_events AS e JOIN evidence_event_chain AS c ON c.sequence = e.sequence "
                "ORDER BY e.sequence ASC"
            ).fetchall()
            events = []
            for row in rows:
                record = self._decode_record(row["canonical_json"], row["record_hash"])
                events.append(EvidenceEvent(
                    sequence=int(row["sequence"]),
                    idempotency_key=row["idempotency_key"],
                    record=record,
                    previous_event_hash=row["previous_event_hash"],
                    event_hash=row["event_hash"],
                ))
            from aletheia.domain.event import verify_event_chain
            event_snapshot = tuple(events)
            verify_event_chain(event_snapshot)
            event_count = int(self._connection.execute("SELECT COUNT(*) FROM evidence_events").fetchone()[0])
            if event_count != len(event_snapshot):
                raise CorruptLedgerError("event chain is missing one or more ledger events")
            return event_snapshot

    def backup_to(self, destination_path: str | Path) -> Path:
        """Create and verify a new backup without overwriting an existing path."""
        raw_path = fspath(destination_path)
        if not isinstance(raw_path, str) or not raw_path.strip() or raw_path == ":memory:":
            raise ValueError("destination_path must be a non-empty filesystem path")
        destination = Path(raw_path).expanduser().resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)

        temporary_path: Path | None = None
        with self._lock:
            self._ensure_open()
            # Refuse to create a self-copy, including alternate path spellings.
            source_row = self._connection.execute("PRAGMA database_list").fetchone()
            source_name = str(source_row[2]) if source_row is not None else ":memory:"
            if source_name and source_name != ":memory:":
                if Path(source_name).resolve() == destination:
                    raise ValueError("backup destination must differ from source database")
            if destination.exists():
                raise FileExistsError(f"backup destination already exists: {destination}")

            self.list_records()  # Verify every source event before exporting it.
            file_descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
            )
            os.close(file_descriptor)
            temporary_path = Path(temporary_name)
            try:
                backup_connection = sqlite3.connect(str(temporary_path), isolation_level=None)
                try:
                    self._connection.backup(backup_connection)
                    check = backup_connection.execute("PRAGMA integrity_check").fetchone()
                    if check is None or check[0] != "ok":
                        raise CorruptLedgerError("SQLite backup failed integrity_check")
                finally:
                    backup_connection.close()

                with SQLiteEvidenceRepository(temporary_path) as verified_backup:
                    verified_records = verified_backup.list_records()
                if verified_records != self.list_records():
                    raise CorruptLedgerError("backup verification found a record mismatch")

                with temporary_path.open("rb") as backup_file:
                    os.fsync(backup_file.fileno())
                # Hard-link publication is atomic and fails rather than replacing an existing file.
                os.link(temporary_path, destination)
                temporary_path.unlink()
                temporary_path = None
                directory_fd = os.open(destination.parent, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
                return destination
            finally:
                if temporary_path is not None:
                    temporary_path.unlink(missing_ok=True)

    @classmethod
    def restore_snapshot_from_backup(
        cls, backup_path: str | Path, destination_path: str | Path
    ) -> Path:
        """Restore an exact pre-migration snapshot, validating its manifest when present."""
        raw_source = fspath(backup_path)
        raw_destination = fspath(destination_path)
        if not isinstance(raw_source, str) or not raw_source.strip():
            raise ValueError("backup_path must be a non-empty filesystem path")
        if not isinstance(raw_destination, str) or not raw_destination.strip():
            raise ValueError("destination_path must be a non-empty filesystem path")
        source_path = Path(raw_source).expanduser().resolve()
        destination = Path(raw_destination).expanduser().resolve()
        if source_path == destination:
            raise ValueError("restore destination must differ from backup source")
        if destination.exists():
            raise FileExistsError(f"restore destination already exists: {destination}")

        manifest_path = Path(f"{source_path}.manifest.json")
        if manifest_path.is_file():
            try:
                return restore_pre_migration_backup(source_path, destination)
            except InvalidMigrationBackup:
                raise
            except (OSError, sqlite3.Error) as exc:
                raise InvalidMigrationBackup("pre-migration snapshot restore failed") from exc

        if not source_path.is_file():
            raise FileNotFoundError(f"backup file does not exist: {source_path}")
        source_connection = sqlite3.connect(str(source_path), timeout=5.0)
        source_connection.row_factory = sqlite3.Row
        try:
            source_version = _validate_snapshot_database(source_connection)
            destination.parent.mkdir(parents=True, exist_ok=True)
            restored_path = _verified_sqlite_snapshot(
                source_connection, destination, source_version
            )
        finally:
            source_connection.close()

        try:
            restored_connection = sqlite3.connect(str(restored_path), timeout=5.0)
            restored_connection.row_factory = sqlite3.Row
            try:
                restored_version = _validate_snapshot_database(restored_connection)
                if restored_version != source_version:
                    raise CorruptLedgerError("restored schema version does not match source backup")
            finally:
                restored_connection.close()
        except Exception:
            restored_path.unlink(missing_ok=True)
            raise
        return restored_path

    @classmethod
    def restore_from_backup(
        cls, backup_path: str | Path, destination_path: str | Path
    ) -> Path:
        """Restore, migrate, and verify that no evidence records were lost or changed."""
        raw_source = fspath(backup_path)
        if not isinstance(raw_source, str) or not raw_source.strip():
            raise ValueError("backup_path must be a non-empty filesystem path")
        source_path = Path(raw_source).expanduser().resolve()
        if not source_path.is_file():
            raise FileNotFoundError(f"backup file does not exist: {source_path}")

        source_uri = f"{source_path.as_uri()}?mode=ro"
        source_connection = sqlite3.connect(source_uri, uri=True, timeout=5.0)
        source_connection.row_factory = sqlite3.Row
        try:
            source_version = _validate_snapshot_database(source_connection)
            if source_version == 0:
                expected_records: tuple[EvidenceRecord, ...] = ()
            else:
                rows = source_connection.execute(
                    "SELECT canonical_json, record_hash FROM evidence_events ORDER BY sequence ASC"
                ).fetchall()
                expected_records = tuple(
                    cls._decode_record(row["canonical_json"], row["record_hash"])
                    for row in rows
                )
        finally:
            source_connection.close()

        restored_path = cls.restore_snapshot_from_backup(source_path, destination_path)
        try:
            with cls(restored_path) as restored_repository:
                restored_records = restored_repository.list_records()
                if restored_records != expected_records:
                    raise CorruptLedgerError(
                        "restored evidence records do not match the source backup"
                    )
            return restored_path
        except Exception:
            restored_path.unlink(missing_ok=True)
            raise

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._connection.close()
                self._closed = True

    def __enter__(self) -> SQLiteEvidenceRepository:
        with self._lock:
            self._ensure_open()
            return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        self.close()
