from __future__ import annotations

from datetime import datetime, timedelta
import json
from os import fspath
from pathlib import Path
import re
import secrets
import sqlite3
from threading import RLock
from typing import Any

from aletheia.application.witness import (
    WitnessOutboxIntegrityError,
    WitnessOutboxItem,
    WitnessTreeHead,
)
from aletheia.domain.transparency import RootCheckpoint
from aletheia.domain.witness import WitnessReceipt


OUTBOX_SCHEMA_VERSION = 2
_ERROR_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_HASH_CODE = re.compile(r"^[0-9a-f]{64}$")


class WitnessOutboxError(WitnessOutboxIntegrityError):
    """Base error for the durable witness publication outbox."""


class WitnessOutboxClosed(WitnessOutboxError):
    """The outbox connection has been closed."""


class WitnessOutboxSchemaError(WitnessOutboxError):
    """The persisted outbox schema is unsupported or malformed."""


class WitnessOutboxConflict(WitnessOutboxError):
    """An idempotency key or checkpoint identity was reused with different content."""


class WitnessOutboxLeaseError(WitnessOutboxError):
    """The caller no longer owns the lease for an outbox item."""


class WitnessOutboxTreeHeadConflict(WitnessOutboxError):
    """A delivered receipt does not extend the locally pinned witness tree head."""


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be a timezone-aware datetime")
    return value.astimezone(timezone.utc)


def _timestamp(value: datetime) -> str:
    return _utc(value, "timestamp").isoformat(timespec="microseconds").replace("+00:00", "Z")


def _parse_timestamp(value: str, field: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise WitnessOutboxSchemaError(f"stored {field} is not a UTC timestamp")
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise WitnessOutboxSchemaError(f"stored {field} is invalid") from exc


def _validate_witness_id(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("witness_id must be non-empty text without NUL")
    return value.strip()


def _validate_idempotency_key(value: str) -> str:
    if not isinstance(value, str) or _HASH_CODE.fullmatch(value) is None:
        raise ValueError("idempotency_key must be a lowercase SHA-256 digest")
    return value


def _validate_error_code(value: str) -> str:
    if not isinstance(value, str) or _ERROR_CODE.fullmatch(value) is None:
        raise ValueError("error_code must be a short uppercase identifier")
    return value


class SQLiteWitnessOutbox:
    """Durable offline-first queue; remote delivery is never performed inside this adapter."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        timeout: float = 5.0,
    ) -> None:
        raw_path = fspath(database_path)
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError("database_path must be a non-empty filesystem path")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0 or timeout > 120:
            raise ValueError("timeout must be in the range (0, 120]")
        if raw_path != ":memory:":
            expanded = Path(raw_path).expanduser().resolve()
            expanded.parent.mkdir(parents=True, exist_ok=True)
            raw_path = str(expanded)
        self._database_path = None if raw_path == ":memory:" else Path(raw_path)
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
        except Exception:
            self._connection.close()
            self._closed = True
            raise

    def _ensure_open(self) -> None:
        if self._closed:
            raise WitnessOutboxClosed("witness outbox is closed")

    def _initialize_schema(self) -> None:
        rows = self._connection.execute("PRAGMA integrity_check").fetchall()
        if len(rows) != 1 or rows[0][0] != "ok":
            raise WitnessOutboxSchemaError("SQLite witness outbox failed integrity_check")
        version = int(self._connection.execute("PRAGMA user_version").fetchone()[0])
        if version < 0 or version > OUTBOX_SCHEMA_VERSION:
            raise WitnessOutboxSchemaError("witness outbox schema version is unsupported")
        if version == 0:
            dirty = self._connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' LIMIT 1"
            ).fetchone()
            if dirty is not None:
                raise WitnessOutboxSchemaError("unversioned witness outbox contains existing objects")
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                self._connection.execute(
                    """CREATE TABLE witness_publication_outbox (
                        witness_id TEXT NOT NULL,
                        idempotency_key TEXT NOT NULL CHECK(length(idempotency_key) = 64),
                        checkpoint_hash TEXT NOT NULL CHECK(length(checkpoint_hash) = 64),
                        checkpoint_json TEXT NOT NULL,
                        state TEXT NOT NULL CHECK(state IN ('PENDING', 'LEASED', 'DELIVERED', 'FAILED')),
                        attempts INTEGER NOT NULL CHECK(attempts >= 0),
                        next_attempt_at TEXT NOT NULL,
                        lease_token TEXT,
                        lease_until TEXT,
                        receipt_json TEXT,
                        error_code TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY(witness_id, idempotency_key),
                        UNIQUE(witness_id, checkpoint_hash),
                        CHECK(
                            (state = 'LEASED' AND lease_token IS NOT NULL AND lease_until IS NOT NULL)
                            OR
                            (state <> 'LEASED' AND lease_token IS NULL AND lease_until IS NULL)
                        ),
                        CHECK(
                            (state = 'DELIVERED' AND receipt_json IS NOT NULL)
                            OR
                            (state <> 'DELIVERED' AND receipt_json IS NULL)
                        )
                    )"""
                )
                self._connection.execute(
                    """CREATE INDEX witness_outbox_ready_idx
                       ON witness_publication_outbox(witness_id, state, next_attempt_at, created_at)"""
                )
                self._connection.execute(
                    """CREATE TABLE witness_tree_heads (
                        witness_id TEXT PRIMARY KEY,
                        tree_size INTEGER NOT NULL CHECK(tree_size > 0),
                        root_hash TEXT NOT NULL CHECK(length(root_hash) = 64),
                        receipt_json TEXT NOT NULL,
                        checkpoint_json TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )"""
                )
                self._connection.execute(f"PRAGMA user_version = {OUTBOX_SCHEMA_VERSION}")
                self._connection.execute("COMMIT")
            except Exception:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise
        elif version == 1:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                columns = {
                    row["name"]
                    for row in self._connection.execute("PRAGMA table_info(witness_tree_heads)").fetchall()
                }
                if "checkpoint_json" not in columns:
                    self._connection.execute(
                        "ALTER TABLE witness_tree_heads ADD COLUMN checkpoint_json TEXT"
                    )
                rows = self._connection.execute(
                    "SELECT witness_id, receipt_json FROM witness_tree_heads"
                ).fetchall()
                for row in rows:
                    try:
                        receipt = WitnessReceipt.from_dict(json.loads(row["receipt_json"]))
                    except (TypeError, ValueError, json.JSONDecodeError) as exc:
                        raise WitnessOutboxSchemaError(
                            "cannot migrate malformed witness tree-head receipt"
                        ) from exc
                    queued = self._connection.execute(
                        """SELECT checkpoint_json FROM witness_publication_outbox
                           WHERE witness_id = ? AND checkpoint_hash = ? AND state = 'DELIVERED'""",
                        (row["witness_id"], receipt.checkpoint_hash),
                    ).fetchone()
                    if queued is None:
                        raise WitnessOutboxSchemaError(
                            "cannot migrate witness tree head without its delivered checkpoint"
                        )
                    try:
                        checkpoint = RootCheckpoint.from_dict(json.loads(queued["checkpoint_json"]))
                    except (TypeError, ValueError, json.JSONDecodeError) as exc:
                        raise WitnessOutboxSchemaError(
                            "cannot migrate malformed delivered checkpoint"
                        ) from exc
                    if checkpoint.checkpoint_hash != receipt.checkpoint_hash:
                        raise WitnessOutboxSchemaError(
                            "cannot migrate mismatched witness tree-head checkpoint"
                        )
                    self._connection.execute(
                        "UPDATE witness_tree_heads SET checkpoint_json = ? WHERE witness_id = ?",
                        (queued["checkpoint_json"], row["witness_id"]),
                    )
                missing = self._connection.execute(
                    "SELECT 1 FROM witness_tree_heads WHERE checkpoint_json IS NULL LIMIT 1"
                ).fetchone()
                if missing is not None:
                    raise WitnessOutboxSchemaError("witness tree-head checkpoint migration is incomplete")
                self._connection.execute(f"PRAGMA user_version = {OUTBOX_SCHEMA_VERSION}")
                self._connection.execute("COMMIT")
            except Exception:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise
        self._verify_schema()

    def _verify_schema(self) -> None:
        version = int(self._connection.execute("PRAGMA user_version").fetchone()[0])
        if version != OUTBOX_SCHEMA_VERSION:
            raise WitnessOutboxSchemaError("witness outbox schema version is unsupported")
        expected = {
            "witness_publication_outbox": (
                ("witness_id", "TEXT", 1),
                ("idempotency_key", "TEXT", 2),
                ("checkpoint_hash", "TEXT", 0),
                ("checkpoint_json", "TEXT", 0),
                ("state", "TEXT", 0),
                ("attempts", "INTEGER", 0),
                ("next_attempt_at", "TEXT", 0),
                ("lease_token", "TEXT", 0),
                ("lease_until", "TEXT", 0),
                ("receipt_json", "TEXT", 0),
                ("error_code", "TEXT", 0),
                ("created_at", "TEXT", 0),
                ("updated_at", "TEXT", 0),
            ),
            "witness_tree_heads": (
                ("witness_id", "TEXT", 1),
                ("tree_size", "INTEGER", 0),
                ("root_hash", "TEXT", 0),
                ("receipt_json", "TEXT", 0),
                ("checkpoint_json", "TEXT", 0),
                ("updated_at", "TEXT", 0),
            ),
        }
        for table, wanted in expected.items():
            exists = self._connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?",
                (table,),
            ).fetchone()
            if exists is None:
                raise WitnessOutboxSchemaError(f"required outbox table is missing: {table}")
            actual = {
                row["name"]: (row["type"].upper(), int(row["pk"]))
                for row in self._connection.execute(f"PRAGMA table_info({table})").fetchall()
            }
            expected_columns = {
                name: (column_type, primary_key)
                for name, column_type, primary_key in wanted
            }
            if actual != expected_columns:
                raise WitnessOutboxSchemaError(f"outbox table columns do not match schema: {table}")
        index = self._connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='index' AND name='witness_outbox_ready_idx'"
        ).fetchone()
        if index is None:
            raise WitnessOutboxSchemaError("witness outbox readiness index is missing")

    def enqueue(
        self,
        witness_id: str,
        checkpoint: RootCheckpoint,
        idempotency_key: str,
        created_at: datetime,
    ) -> None:
        normalized_witness = _validate_witness_id(witness_id)
        if not isinstance(checkpoint, RootCheckpoint):
            raise TypeError("checkpoint must be a RootCheckpoint")
        normalized_key = _validate_idempotency_key(idempotency_key)
        now_text = _timestamp(created_at)
        checkpoint_json = json.dumps(
            checkpoint.to_dict(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        with self._lock:
            self._ensure_open()
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                existing = self._connection.execute(
                    """SELECT checkpoint_hash, checkpoint_json
                       FROM witness_publication_outbox
                       WHERE witness_id = ? AND idempotency_key = ?""",
                    (normalized_witness, normalized_key),
                ).fetchone()
                if existing is not None:
                    if (
                        existing["checkpoint_hash"] != checkpoint.checkpoint_hash
                        or existing["checkpoint_json"] != checkpoint_json
                    ):
                        raise WitnessOutboxConflict("idempotency key was reused for different checkpoint content")
                    self._connection.execute("COMMIT")
                    return
                same_checkpoint = self._connection.execute(
                    """SELECT idempotency_key FROM witness_publication_outbox
                       WHERE witness_id = ? AND checkpoint_hash = ?""",
                    (normalized_witness, checkpoint.checkpoint_hash),
                ).fetchone()
                if same_checkpoint is not None:
                    raise WitnessOutboxConflict("checkpoint was already queued with another idempotency key")
                self._connection.execute(
                    """INSERT INTO witness_publication_outbox(
                        witness_id, idempotency_key, checkpoint_hash, checkpoint_json,
                        state, attempts, next_attempt_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 'PENDING', 0, ?, ?, ?)""",
                    (
                        normalized_witness,
                        normalized_key,
                        checkpoint.checkpoint_hash,
                        checkpoint_json,
                        now_text,
                        now_text,
                        now_text,
                    ),
                )
                self._connection.execute("COMMIT")
            except sqlite3.IntegrityError as exc:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise WitnessOutboxConflict("checkpoint conflicts with an existing outbox record") from exc
            except Exception:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise

    def get_tree_head(self, witness_id: str) -> WitnessTreeHead | None:
        normalized_witness = _validate_witness_id(witness_id)
        with self._lock:
            self._ensure_open()
            row = self._connection.execute(
                """SELECT tree_size, root_hash, receipt_json, checkpoint_json, updated_at
                   FROM witness_tree_heads WHERE witness_id = ?""",
                (normalized_witness,),
            ).fetchone()
            if row is None:
                return None
            try:
                receipt = WitnessReceipt.from_dict(json.loads(row["receipt_json"]))
                checkpoint = RootCheckpoint.from_dict(json.loads(row["checkpoint_json"]))
                updated_at = _parse_timestamp(row["updated_at"], "tree head updated_at")
                if (
                    receipt.tree_size != int(row["tree_size"])
                    or receipt.tree_root_hash != row["root_hash"]
                    or checkpoint.checkpoint_hash != receipt.checkpoint_hash
                    or receipt.witness_id != normalized_witness
                ):
                    raise WitnessOutboxSchemaError("stored witness tree head does not match receipt")
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                raise WitnessOutboxSchemaError("stored witness tree head receipt is invalid") from exc
            return WitnessTreeHead(
                witness_id=normalized_witness,
                tree_size=int(row["tree_size"]),
                root_hash=row["root_hash"],
                updated_at=updated_at,
                checkpoint=checkpoint,
                receipt=receipt,
            )

    def list_tree_heads(self, witness_id: str) -> tuple[WitnessTreeHead, ...]:
        normalized_witness = _validate_witness_id(witness_id)
        with self._lock:
            self._ensure_open()
            rows = self._connection.execute(
                """SELECT checkpoint_json, receipt_json, updated_at
                   FROM witness_publication_outbox
                   WHERE witness_id = ? AND state = 'DELIVERED'
                   ORDER BY created_at ASC, idempotency_key ASC""",
                (normalized_witness,),
            ).fetchall()
            history: list[WitnessTreeHead] = []
            seen_sizes: set[int] = set()
            for row in rows:
                try:
                    checkpoint = RootCheckpoint.from_dict(json.loads(row["checkpoint_json"]))
                    receipt = WitnessReceipt.from_dict(json.loads(row["receipt_json"]))
                    updated_at = _parse_timestamp(row["updated_at"], "outbox updated_at")
                except (TypeError, ValueError, json.JSONDecodeError) as exc:
                    raise WitnessOutboxSchemaError("stored delivered witness record is invalid") from exc
                if (
                    receipt.witness_id != normalized_witness
                    or receipt.checkpoint_hash != checkpoint.checkpoint_hash
                ):
                    raise WitnessOutboxSchemaError("stored delivered receipt/checkpoint identity mismatch")
                if receipt.tree_size in seen_sizes:
                    raise WitnessOutboxSchemaError("multiple delivered receipts claim the same tree size")
                seen_sizes.add(receipt.tree_size)
                history.append(
                    WitnessTreeHead(
                        witness_id=normalized_witness,
                        tree_size=receipt.tree_size,
                        root_hash=receipt.tree_root_hash,
                        updated_at=updated_at,
                        checkpoint=checkpoint,
                        receipt=receipt,
                    )
                )
            history.sort(key=lambda item: (item.tree_size, item.updated_at))
            if len({item.tree_size for item in history}) != len(history):
                raise WitnessOutboxSchemaError("witness tree history has duplicate tree sizes")
            return tuple(history)

    def claim_next(
        self,
        witness_id: str,
        now: datetime,
        lease_seconds: int,
    ) -> WitnessOutboxItem | None:
        normalized_witness = _validate_witness_id(witness_id)
        current_time = _utc(now, "now")
        if not isinstance(lease_seconds, int) or isinstance(lease_seconds, bool) or lease_seconds < 1:
            raise ValueError("lease_seconds must be a positive integer")
        now_text = _timestamp(current_time)
        lease_until = _timestamp(current_time + timedelta(seconds=lease_seconds))
        with self._lock:
            self._ensure_open()
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._connection.execute(
                    """SELECT idempotency_key, checkpoint_json, attempts, state,
                              next_attempt_at, lease_until
                       FROM witness_publication_outbox
                       WHERE witness_id = ? AND state IN ('PENDING', 'LEASED')
                       ORDER BY created_at ASC, idempotency_key ASC
                       LIMIT 1""",
                    (normalized_witness,),
                ).fetchone()
                if row is None:
                    self._connection.execute("COMMIT")
                    return None
                if row["state"] == "LEASED" and row["lease_until"] > now_text:
                    self._connection.execute("COMMIT")
                    return None
                if row["state"] == "PENDING" and row["next_attempt_at"] > now_text:
                    self._connection.execute("COMMIT")
                    return None
                token = secrets.token_hex(16)
                attempts = int(row["attempts"]) + 1
                cursor = self._connection.execute(
                    """UPDATE witness_publication_outbox
                       SET state = 'LEASED', attempts = ?, lease_token = ?,
                           lease_until = ?, updated_at = ?
                       WHERE witness_id = ? AND idempotency_key = ?
                         AND state IN ('PENDING', 'LEASED')""",
                    (
                        attempts,
                        token,
                        lease_until,
                        now_text,
                        normalized_witness,
                        row["idempotency_key"],
                    ),
                )
                if cursor.rowcount != 1:
                    raise WitnessOutboxLeaseError("outbox item changed while acquiring lease")
                try:
                    checkpoint = RootCheckpoint.from_dict(json.loads(row["checkpoint_json"]))
                except (TypeError, ValueError, json.JSONDecodeError) as exc:
                    raise WitnessOutboxSchemaError("queued checkpoint JSON is invalid") from exc
                self._connection.execute("COMMIT")
                return WitnessOutboxItem(
                    witness_id=normalized_witness,
                    idempotency_key=row["idempotency_key"],
                    checkpoint=checkpoint,
                    attempts=attempts,
                    lease_token=token,
                )
            except Exception:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise

    def _leased_item_state(self, item: WitnessOutboxItem) -> sqlite3.Row:
        if not isinstance(item, WitnessOutboxItem):
            raise TypeError("item must be a WitnessOutboxItem")
        row = self._connection.execute(
            """SELECT state, lease_token, receipt_json, checkpoint_hash
               FROM witness_publication_outbox
               WHERE witness_id = ? AND idempotency_key = ?""",
            (item.witness_id, item.idempotency_key),
        ).fetchone()
        if row is None:
            raise WitnessOutboxLeaseError("outbox item no longer exists")
        return row

    def mark_delivered(
        self,
        item: WitnessOutboxItem,
        receipt: WitnessReceipt,
        delivered_at: datetime,
    ) -> None:
        if not isinstance(item, WitnessOutboxItem):
            raise TypeError("item must be a WitnessOutboxItem")
        if not isinstance(receipt, WitnessReceipt):
            raise TypeError("receipt must be a WitnessReceipt")
        if receipt.witness_id != item.witness_id:
            raise WitnessOutboxTreeHeadConflict("receipt witness id differs from outbox target")
        if receipt.checkpoint_hash != item.checkpoint.checkpoint_hash:
            raise WitnessOutboxTreeHeadConflict("receipt checkpoint hash differs from outbox item")
        now_text = _timestamp(delivered_at)
        receipt_json = json.dumps(
            receipt.to_dict(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        with self._lock:
            self._ensure_open()
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._leased_item_state(item)
                if row["state"] == "DELIVERED" and row["receipt_json"] == receipt_json:
                    self._connection.execute("COMMIT")
                    return
                if row["state"] != "LEASED" or row["lease_token"] != item.lease_token:
                    raise WitnessOutboxLeaseError("outbox delivery lease is no longer owned by this worker")
                if row["checkpoint_hash"] != receipt.checkpoint_hash:
                    raise WitnessOutboxTreeHeadConflict("persisted checkpoint identity differs from receipt")
                head = self._connection.execute(
                    "SELECT tree_size, root_hash FROM witness_tree_heads WHERE witness_id = ?",
                    (item.witness_id,),
                ).fetchone()
                if head is None:
                    if receipt.previous_tree_size != 0:
                        raise WitnessOutboxTreeHeadConflict("first persisted witness receipt must extend the empty tree")
                else:
                    if (
                        receipt.previous_tree_size != int(head["tree_size"])
                        or receipt.previous_tree_root_hash != head["root_hash"]
                    ):
                        raise WitnessOutboxTreeHeadConflict("receipt does not extend the stored witness tree head")
                    if receipt.tree_size < int(head["tree_size"]):
                        raise WitnessOutboxTreeHeadConflict("witness tree head moved backwards")
                self._connection.execute(
                    """INSERT INTO witness_tree_heads(
                           witness_id, tree_size, root_hash, receipt_json, checkpoint_json, updated_at
                       ) VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(witness_id) DO UPDATE SET
                         tree_size = excluded.tree_size,
                         root_hash = excluded.root_hash,
                         receipt_json = excluded.receipt_json,
                         checkpoint_json = excluded.checkpoint_json,
                         updated_at = excluded.updated_at""",
                    (
                        item.witness_id,
                        receipt.tree_size,
                        receipt.tree_root_hash,
                        receipt_json,
                        json.dumps(
                            item.checkpoint.to_dict(), ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"), allow_nan=False,
                        ),
                        now_text,
                    ),
                )
                self._connection.execute(
                    """UPDATE witness_publication_outbox
                       SET state = 'DELIVERED', receipt_json = ?, lease_token = NULL,
                           lease_until = NULL, error_code = NULL, updated_at = ?
                       WHERE witness_id = ? AND idempotency_key = ?""",
                    (receipt_json, now_text, item.witness_id, item.idempotency_key),
                )
                self._connection.execute("COMMIT")
            except Exception:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise

    def schedule_retry(
        self,
        item: WitnessOutboxItem,
        next_attempt_at: datetime,
        error_code: str,
        updated_at: datetime,
    ) -> None:
        self._finish_lease(
            item, "PENDING", _timestamp(next_attempt_at), _validate_error_code(error_code), _timestamp(updated_at)
        )

    def mark_failed(self, item: WitnessOutboxItem, error_code: str, failed_at: datetime) -> None:
        self._finish_lease(
            item, "FAILED", None, _validate_error_code(error_code), _timestamp(failed_at)
        )

    def _finish_lease(
        self,
        item: WitnessOutboxItem,
        new_state: str,
        next_attempt_at: str | None,
        error_code: str,
        updated_at: str,
    ) -> None:
        if not isinstance(item, WitnessOutboxItem):
            raise TypeError("item must be a WitnessOutboxItem")
        if new_state not in {"PENDING", "FAILED"}:
            raise ValueError("new_state must be PENDING or FAILED")
        now_text = updated_at
        with self._lock:
            self._ensure_open()
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._leased_item_state(item)
                if row["state"] != "LEASED" or row["lease_token"] != item.lease_token:
                    raise WitnessOutboxLeaseError("outbox lease is no longer owned by this worker")
                self._connection.execute(
                    """UPDATE witness_publication_outbox
                       SET state = ?, next_attempt_at = COALESCE(?, next_attempt_at),
                           lease_token = NULL, lease_until = NULL, error_code = ?, updated_at = ?
                       WHERE witness_id = ? AND idempotency_key = ?""",
                    (
                        new_state,
                        next_attempt_at,
                        error_code,
                        now_text,
                        item.witness_id,
                        item.idempotency_key,
                    ),
                )
                self._connection.execute("COMMIT")
            except Exception:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise

    def retry_failed(self, witness_id: str, idempotency_key: str, now: datetime) -> bool:
        normalized_witness = _validate_witness_id(witness_id)
        normalized_key = _validate_idempotency_key(idempotency_key)
        now_text = _timestamp(now)
        with self._lock:
            self._ensure_open()
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                row = self._connection.execute(
                    """SELECT state FROM witness_publication_outbox
                       WHERE witness_id = ? AND idempotency_key = ?""",
                    (normalized_witness, normalized_key),
                ).fetchone()
                if row is None or row["state"] != "FAILED":
                    self._connection.execute("COMMIT")
                    return False
                cursor = self._connection.execute(
                    """UPDATE witness_publication_outbox
                       SET state = 'PENDING', next_attempt_at = ?, error_code = NULL,
                           updated_at = ?
                       WHERE witness_id = ? AND idempotency_key = ? AND state = 'FAILED'""",
                    (now_text, now_text, normalized_witness, normalized_key),
                )
                if cursor.rowcount != 1:
                    raise WitnessOutboxLeaseError("failed item changed while re-queuing")
                self._connection.execute("COMMIT")
                return True
            except Exception:
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise

    def get_state(self, witness_id: str, idempotency_key: str) -> str | None:
        normalized_witness = _validate_witness_id(witness_id)
        normalized_key = _validate_idempotency_key(idempotency_key)
        with self._lock:
            self._ensure_open()
            row = self._connection.execute(
                """SELECT state FROM witness_publication_outbox
                   WHERE witness_id = ? AND idempotency_key = ?""",
                (normalized_witness, normalized_key),
            ).fetchone()
            return None if row is None else str(row["state"])

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._connection.close()
                self._closed = True

    def __enter__(self) -> SQLiteWitnessOutbox:
        with self._lock:
            self._ensure_open()
            return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        self.close()
