from __future__ import annotations

from os import fspath
from pathlib import Path
import json
import sqlite3
from threading import RLock
from typing import Any

from aletheia.application.transparency import AnchorAppendDisposition
from aletheia.domain.transparency import (
    AnchorKeyring,
    GENESIS_ANCHOR_HASH,
    RootCheckpoint,
    verify_root_chain,
)
from aletheia.infrastructure.transparency import (
    AnchorChainConflict,
    AnchorLedgerRegression,
    AnchorReplayConflict,
    AnchorSequenceGap,
    InvalidRootCheckpointSignature,
)


ANCHOR_SCHEMA_VERSION = 1


class AnchorRepositoryClosed(RuntimeError):
    """Raised when an operation is attempted after the registry is closed."""


class AnchorRegistryIntegrityError(RuntimeError):
    """Raised when the durable transparency registry fails structural or cryptographic checks."""


class AnchorSchemaVersionError(RuntimeError):
    """Raised when the durable transparency registry has an unsupported schema version."""


class SQLiteAnchorRepository:
    """Durable, append-only local anchor registry with transactional anti-replay checks."""

    def __init__(
        self,
        database_path: str | Path,
        keyring: AnchorKeyring,
        *,
        timeout: float = 5.0,
    ) -> None:
        raw_path = fspath(database_path)
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError("database_path must be a non-empty filesystem path")
        if not isinstance(keyring, AnchorKeyring):
            raise TypeError("keyring must be an AnchorKeyring")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
            raise ValueError("timeout must be a positive number")
        if raw_path != ":memory:":
            expanded = Path(raw_path).expanduser().resolve()
            expanded.parent.mkdir(parents=True, exist_ok=True)
            raw_path = str(expanded)
        self._database_path = None if raw_path == ":memory:" else Path(raw_path)
        self._keyring = keyring
        self._lock = RLock()
        self._closed = False
        self._connection = sqlite3.connect(
            raw_path,
            timeout=float(timeout),
            isolation_level=None,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        try:
            self._connection.execute(f"PRAGMA busy_timeout = {int(float(timeout) * 1000)}")
            self._connection.execute("PRAGMA foreign_keys = ON")
            self._initialize_schema()
            if self._database_path is not None:
                self._connection.execute("PRAGMA journal_mode = WAL")
            self.verify_all()
        except Exception:
            self._connection.close()
            self._closed = True
            raise

    def _ensure_open(self) -> None:
        if self._closed:
            raise AnchorRepositoryClosed("SQLite anchor repository is closed")

    @staticmethod
    def _table_exists(connection: sqlite3.Connection) -> bool:
        return connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='root_checkpoints'"
        ).fetchone() is not None

    def _initialize_schema(self) -> None:
        integrity_rows = self._connection.execute("PRAGMA integrity_check").fetchall()
        if len(integrity_rows) != 1 or integrity_rows[0][0] != "ok":
            raise AnchorRegistryIntegrityError("SQLite anchor registry failed integrity_check")
        version = int(self._connection.execute("PRAGMA user_version").fetchone()[0])
        if version < 0 or version > ANCHOR_SCHEMA_VERSION:
            raise AnchorSchemaVersionError(
                f"anchor registry schema version {version} is outside supported range 0..{ANCHOR_SCHEMA_VERSION}"
            )
        if version == 0:
            if self._connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' LIMIT 1"
            ).fetchone() is not None:
                raise AnchorRegistryIntegrityError("unversioned anchor registry contains existing objects")
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                self._connection.execute(
                    """CREATE TABLE root_checkpoints (
                        anchor_sequence INTEGER PRIMARY KEY CHECK(anchor_sequence > 0),
                        checkpoint_hash TEXT NOT NULL UNIQUE
                            CHECK(length(checkpoint_hash) = 64),
                        checkpoint_json TEXT NOT NULL
                    )"""
                )
                self._connection.execute(
                    """CREATE TRIGGER root_checkpoints_no_update
                       BEFORE UPDATE ON root_checkpoints
                       BEGIN SELECT RAISE(ABORT, 'root checkpoint registry is append-only'); END"""
                )
                self._connection.execute(
                    """CREATE TRIGGER root_checkpoints_no_delete
                       BEFORE DELETE ON root_checkpoints
                       BEGIN SELECT RAISE(ABORT, 'root checkpoint registry is append-only'); END"""
                )
                self._connection.execute(f"PRAGMA user_version = {ANCHOR_SCHEMA_VERSION}")
                self._connection.execute("COMMIT")
            except Exception:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise
        self._verify_schema()

    def _verify_schema(self) -> None:
        version = int(self._connection.execute("PRAGMA user_version").fetchone()[0])
        if version != ANCHOR_SCHEMA_VERSION:
            raise AnchorSchemaVersionError("anchor registry schema version is unsupported")
        if not self._table_exists(self._connection):
            raise AnchorRegistryIntegrityError("root_checkpoints table is missing")
        columns = tuple(
            (row["name"], row["type"], int(row["pk"]))
            for row in self._connection.execute("PRAGMA table_info(root_checkpoints)").fetchall()
        )
        if columns != (
            ("anchor_sequence", "INTEGER", 1),
            ("checkpoint_hash", "TEXT", 0),
            ("checkpoint_json", "TEXT", 0),
        ):
            raise AnchorRegistryIntegrityError("root checkpoint table columns do not match registry schema")
        unique_hash_index = False
        for index in self._connection.execute("PRAGMA index_list(root_checkpoints)").fetchall():
            if int(index["unique"]) != 1:
                continue
            indexed_columns = self._connection.execute(
                "SELECT name FROM pragma_index_info(?) ORDER BY seqno",
                (index["name"],),
            ).fetchall()
            if tuple(column["name"] for column in indexed_columns) == ("checkpoint_hash",):
                unique_hash_index = True
                break
        if not unique_hash_index:
            raise AnchorRegistryIntegrityError("root checkpoint hash uniqueness constraint is missing")
        triggers = {
            row["name"]: (row["sql"] or "").upper()
            for row in self._connection.execute(
                "SELECT name, sql FROM sqlite_schema WHERE type='trigger' AND tbl_name='root_checkpoints'"
            ).fetchall()
        }
        for name, operation in (
            ("root_checkpoints_no_update", "BEFORE UPDATE"),
            ("root_checkpoints_no_delete", "BEFORE DELETE"),
        ):
            definition = triggers.get(name)
            if definition is None or operation not in definition or "RAISE(ABORT" not in definition:
                raise AnchorRegistryIntegrityError("root checkpoint append-only triggers are missing or invalid")

    def _read_checkpoints(self) -> tuple[RootCheckpoint, ...]:
        rows = self._connection.execute(
            "SELECT anchor_sequence, checkpoint_hash, checkpoint_json "
            "FROM root_checkpoints ORDER BY anchor_sequence ASC"
        ).fetchall()
        checkpoints: list[RootCheckpoint] = []
        for expected_sequence, row in enumerate(rows, start=1):
            try:
                checkpoint = RootCheckpoint.from_dict(json.loads(row["checkpoint_json"]))
            except (TypeError, ValueError, sqlite3.Error) as exc:
                raise AnchorRegistryIntegrityError("stored root checkpoint JSON is invalid") from exc
            if (
                checkpoint.anchor_sequence != expected_sequence
                or checkpoint.anchor_sequence != int(row["anchor_sequence"])
                or checkpoint.checkpoint_hash != row["checkpoint_hash"]
            ):
                raise AnchorRegistryIntegrityError("stored root checkpoint identity or hash is inconsistent")
            checkpoints.append(checkpoint)
        try:
            verify_root_chain(tuple(checkpoints), self._keyring)
        except (TypeError, ValueError, RuntimeError) as exc:
            raise AnchorRegistryIntegrityError("stored root checkpoint chain failed verification") from exc
        return tuple(checkpoints)

    def latest(self) -> RootCheckpoint | None:
        with self._lock:
            self._ensure_open()
            checkpoints = self._read_checkpoints()
            return checkpoints[-1] if checkpoints else None

    def get(self, anchor_sequence: int) -> RootCheckpoint | None:
        if (
            not isinstance(anchor_sequence, int)
            or isinstance(anchor_sequence, bool)
            or anchor_sequence < 1
        ):
            raise ValueError("anchor_sequence must be a positive integer")
        with self._lock:
            self._ensure_open()
            checkpoints = self._read_checkpoints()
            if anchor_sequence > len(checkpoints):
                return None
            return checkpoints[anchor_sequence - 1]

    def list_checkpoints(self) -> tuple[RootCheckpoint, ...]:
        with self._lock:
            self._ensure_open()
            return self._read_checkpoints()

    def verify_all(self) -> str:
        with self._lock:
            self._ensure_open()
            return verify_root_chain(self._read_checkpoints(), self._keyring)

    def append(self, checkpoint: RootCheckpoint) -> AnchorAppendDisposition:
        if not isinstance(checkpoint, RootCheckpoint):
            raise TypeError("checkpoint must be a RootCheckpoint")
        with self._lock:
            self._ensure_open()
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                if not checkpoint.verify(self._keyring):
                    raise InvalidRootCheckpointSignature("root checkpoint signature is invalid")
                checkpoints = self._read_checkpoints()
                if checkpoint.anchor_sequence <= len(checkpoints):
                    existing = checkpoints[checkpoint.anchor_sequence - 1]
                    if existing.checkpoint_hash == checkpoint.checkpoint_hash:
                        self._connection.execute("COMMIT")
                        return AnchorAppendDisposition.REPLAYED
                    raise AnchorReplayConflict("anchor sequence was already used by different content")
                latest = checkpoints[-1] if checkpoints else None
                expected_sequence = 1 if latest is None else latest.anchor_sequence + 1
                if checkpoint.anchor_sequence != expected_sequence:
                    raise AnchorSequenceGap(
                        f"expected anchor sequence {expected_sequence}, got {checkpoint.anchor_sequence}"
                    )
                previous_hash = GENESIS_ANCHOR_HASH if latest is None else latest.checkpoint_hash
                if checkpoint.previous_anchor_hash != previous_hash:
                    raise AnchorChainConflict("checkpoint does not extend the latest anchor hash")
                if latest is not None:
                    if checkpoint.ledger_sequence < latest.ledger_sequence:
                        raise AnchorLedgerRegression("checkpoint ledger sequence moved backwards")
                    if checkpoint.issued_at <= latest.issued_at:
                        raise AnchorChainConflict("checkpoint timestamp must increase strictly")
                self._connection.execute(
                    "INSERT INTO root_checkpoints(anchor_sequence, checkpoint_hash, checkpoint_json) "
                    "VALUES (?, ?, ?)",
                    (
                        checkpoint.anchor_sequence,
                        checkpoint.checkpoint_hash,
                        json.dumps(
                            checkpoint.to_dict(), ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"), allow_nan=False,
                        ),
                    ),
                )
                self._connection.execute("COMMIT")
                return AnchorAppendDisposition.CREATED
            except Exception:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._connection.close()
                self._closed = True

    def __enter__(self) -> SQLiteAnchorRepository:
        with self._lock:
            self._ensure_open()
            return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        self.close()
