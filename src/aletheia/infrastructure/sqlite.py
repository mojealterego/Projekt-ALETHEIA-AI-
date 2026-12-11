from __future__ import annotations

from datetime import datetime
import json
import math
from os import fspath
from pathlib import Path
import sqlite3
from threading import RLock
from typing import Any

from aletheia.application.ports import (
    AppendDisposition,
    AppendResult,
    IdempotencyConflict,
)
from aletheia.domain.evidence import ClaimKind, EvidenceRecord, VerificationStatus


_SCHEMA_VERSION = 1


class RepositoryClosed(RuntimeError):
    """Raised when an operation is attempted after the connection is closed."""


class SchemaVersionError(RuntimeError):
    """Raised when the database schema is incompatible with this application."""


class CorruptLedgerError(RuntimeError):
    """Raised when a stored event fails canonical or hash verification."""


class SQLiteEvidenceRepository:
    """Transactional append-only evidence repository backed by SQLite."""

    def __init__(self, database_path: str | Path) -> None:
        raw_path = fspath(database_path)
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError("database_path must be a non-empty string or Path")
        if raw_path != ":memory:":
            expanded_path = Path(raw_path).expanduser().resolve()
            expanded_path.parent.mkdir(parents=True, exist_ok=True)
            raw_path = str(expanded_path)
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
            if raw_path != ":memory:":
                self._connection.execute("PRAGMA journal_mode = WAL")
            self._initialize_schema()
        except Exception:
            self._connection.close()
            self._closed = True
            raise

    def _initialize_schema(self) -> None:
        version = int(self._connection.execute("PRAGMA user_version").fetchone()[0])
        if version not in (0, _SCHEMA_VERSION):
            raise SchemaVersionError(
                f"database schema version {version} is incompatible with supported {_SCHEMA_VERSION}"
            )
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            self._connection.execute(
                """CREATE TABLE IF NOT EXISTS evidence_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    idempotency_key TEXT NOT NULL UNIQUE CHECK(length(trim(idempotency_key)) > 0),
                    record_hash TEXT NOT NULL CHECK(length(record_hash) = 64),
                    canonical_json TEXT NOT NULL
                )"""
            )
            self._connection.execute(
                """CREATE TRIGGER IF NOT EXISTS evidence_events_no_update
                    BEFORE UPDATE ON evidence_events
                    BEGIN SELECT RAISE(ABORT, 'evidence ledger is append-only'); END"""
            )
            self._connection.execute(
                """CREATE TRIGGER IF NOT EXISTS evidence_events_no_delete
                    BEFORE DELETE ON evidence_events
                    BEGIN SELECT RAISE(ABORT, 'evidence ledger is append-only'); END"""
            )
            if version == 0:
                self._connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
            self._connection.execute("COMMIT")
        except Exception:
            if self._connection.in_transaction:  # pragma: no branch - SQLite may auto-rollback on I/O failure
                self._connection.execute("ROLLBACK")
            raise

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
                existing = self._connection.execute(
                    "SELECT sequence, record_hash FROM evidence_events WHERE idempotency_key = ?",
                    (key,),
                ).fetchone()
                if existing is not None:
                    if existing["record_hash"] != record.content_hash:
                        raise IdempotencyConflict(
                            "idempotency key already belongs to a different evidence record"
                        )
                    result = AppendResult(
                        record_hash=existing["record_hash"],
                        disposition=AppendDisposition.REPLAYED,
                        sequence=int(existing["sequence"]),
                    )
                else:
                    cursor = self._connection.execute(
                        "INSERT INTO evidence_events (idempotency_key, record_hash, canonical_json) "
                        "VALUES (?, ?, ?)",
                        (key, record.content_hash, record.canonical_json()),
                    )
                    result = AppendResult(
                        record_hash=record.content_hash,
                        disposition=AppendDisposition.CREATED,
                        sequence=int(cursor.lastrowid),
                    )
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
                "SELECT sequence, record_hash FROM evidence_events WHERE idempotency_key = ?",
                (idempotency_key.strip(),),
            ).fetchone()
            if row is None:
                return None
            return AppendResult(
                record_hash=row["record_hash"],
                disposition=AppendDisposition.CREATED,
                sequence=int(row["sequence"]),
            )

    def list_records(self) -> tuple[EvidenceRecord, ...]:
        with self._lock:
            self._ensure_open()
            rows = self._connection.execute(
                "SELECT record_hash, canonical_json FROM evidence_events ORDER BY sequence ASC"
            ).fetchall()
            return tuple(self._decode_record(row["canonical_json"], row["record_hash"]) for row in rows)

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
