from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from aletheia.application.transparency import AnchorAppendDisposition
from aletheia.domain.transparency import (
    AnchorKey,
    AnchorKeyStatus,
    AnchorKeyring,
    GENESIS_ANCHOR_HASH,
    RootCheckpoint,
)
import aletheia.infrastructure.sqlite_transparency as sqlite_transparency_module
from aletheia.infrastructure.sqlite_transparency import (
    AnchorRegistryIntegrityError,
    AnchorRepositoryClosed,
    AnchorSchemaVersionError,
    SQLiteAnchorRepository,
)
from aletheia.infrastructure.transparency import (
    AnchorChainConflict,
    AnchorLedgerRegression,
    AnchorReplayConflict,
    AnchorSequenceGap,
    InvalidRootCheckpointSignature,
)


BASE_TIME = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
ROOT_A = "a" * 64
HEAD_A = "b" * 64
ROOT_B = "c" * 64
HEAD_B = "d" * 64


def make_keys(seed: int = 20) -> tuple[bytes, bytes]:
    private = bytes((seed + index) % 256 for index in range(32))
    public = Ed25519PrivateKey.from_private_bytes(private).public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    return private, public


class SQLiteAnchorRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.private, self.public = make_keys()
        self.keyring = AnchorKeyring([
            AnchorKey("root-key", self.public, AnchorKeyStatus.ACTIVE, BASE_TIME)
        ])

    def issue(
        self,
        *,
        sequence: int = 1,
        ledger_sequence: int = 1,
        root_hash: str = ROOT_A,
        head_hash: str = HEAD_A,
        previous_hash: str = GENESIS_ANCHOR_HASH,
        issued_at: datetime | None = None,
    ) -> RootCheckpoint:
        return RootCheckpoint.issue(
            anchor_sequence=sequence,
            ledger_sequence=ledger_sequence,
            ledger_root_hash=root_hash,
            ledger_head_hash=head_hash,
            previous_anchor_hash=previous_hash,
            key_id="root-key",
            issued_at=issued_at or BASE_TIME + timedelta(seconds=sequence),
            signing_private_key=self.private,
        )

    def test_persistent_append_reopen_and_idempotent_replay(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "anchors.sqlite3"
            first = self.issue()
            with SQLiteAnchorRepository(path, self.keyring) as repository:
                self.assertIsNone(repository.latest())
                self.assertEqual(repository.verify_all(), GENESIS_ANCHOR_HASH)
                self.assertEqual(repository.append(first), AnchorAppendDisposition.CREATED)
                self.assertEqual(repository.append(first), AnchorAppendDisposition.REPLAYED)
                self.assertEqual(repository.latest(), first)
                self.assertEqual(repository.get(1), first)
                self.assertIsNone(repository.get(2))
                self.assertEqual(repository.list_checkpoints(), (first,))
                self.assertEqual(repository.verify_all(), first.checkpoint_hash)
            with SQLiteAnchorRepository(path, self.keyring) as reopened:
                self.assertEqual(reopened.list_checkpoints(), (first,))
                self.assertEqual(reopened.verify_all(), first.checkpoint_hash)

    def test_append_checks_sequence_link_ledger_progress_and_timestamp(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with SQLiteAnchorRepository(Path(directory) / "anchors.sqlite3", self.keyring) as repository:
                first = self.issue()
                repository.append(first)
                gap = self.issue(sequence=3, ledger_sequence=3, previous_hash=first.checkpoint_hash)
                with self.assertRaises(AnchorSequenceGap):
                    repository.append(gap)
                wrong_link = self.issue(sequence=2, ledger_sequence=2, previous_hash=GENESIS_ANCHOR_HASH)
                with self.assertRaises(AnchorChainConflict):
                    repository.append(wrong_link)
                regression = self.issue(
                    sequence=2,
                    ledger_sequence=0,
                    previous_hash=first.checkpoint_hash,
                    issued_at=BASE_TIME + timedelta(seconds=2),
                )
                with self.assertRaises(AnchorLedgerRegression):
                    repository.append(regression)
                old_time = self.issue(
                    sequence=2,
                    ledger_sequence=2,
                    previous_hash=first.checkpoint_hash,
                    issued_at=first.issued_at,
                )
                with self.assertRaisesRegex(AnchorChainConflict, "timestamp"):
                    repository.append(old_time)
                self.assertEqual(repository.list_checkpoints(), (first,))

    def test_duplicate_sequence_with_different_content_is_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with SQLiteAnchorRepository(Path(directory) / "anchors.sqlite3", self.keyring) as repository:
                repository.append(self.issue())
                changed = self.issue(root_hash=ROOT_B)
                with self.assertRaises(AnchorReplayConflict):
                    repository.append(changed)

    def test_invalid_signature_is_rejected_before_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with SQLiteAnchorRepository(Path(directory) / "anchors.sqlite3", self.keyring) as repository:
                invalid = RootCheckpoint(
                    anchor_sequence=1,
                    ledger_sequence=1,
                    ledger_root_hash=ROOT_A,
                    ledger_head_hash=HEAD_A,
                    previous_anchor_hash=GENESIS_ANCHOR_HASH,
                    key_id="root-key",
                    issued_at=BASE_TIME + timedelta(seconds=1),
                    signature="0" * 128,
                )
                with self.assertRaises(InvalidRootCheckpointSignature):
                    repository.append(invalid)
                self.assertEqual(repository.list_checkpoints(), ())

    def test_concurrent_exact_retries_commit_one_row(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "concurrent.sqlite3"
            checkpoint = self.issue()
            first = SQLiteAnchorRepository(path, self.keyring)
            second = SQLiteAnchorRepository(path, self.keyring)
            try:
                with ThreadPoolExecutor(max_workers=8) as executor:
                    results = list(executor.map(
                        lambda index: (first if index % 2 == 0 else second).append(checkpoint),
                        range(16),
                    ))
                self.assertEqual(results.count(AnchorAppendDisposition.CREATED), 1)
                self.assertEqual(results.count(AnchorAppendDisposition.REPLAYED), 15)
                self.assertEqual(len(first.list_checkpoints()), 1)
            finally:
                first.close()
                second.close()

    def test_schema_version_and_existing_unversioned_objects_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            future = Path(directory) / "future.sqlite3"
            connection = sqlite3.connect(future)
            connection.execute("PRAGMA user_version = 2")
            connection.close()
            with self.assertRaises(AnchorSchemaVersionError):
                SQLiteAnchorRepository(future, self.keyring)

            dirty = Path(directory) / "dirty.sqlite3"
            connection = sqlite3.connect(dirty)
            connection.execute("CREATE TABLE unrelated(value TEXT)")
            connection.close()
            with self.assertRaisesRegex(AnchorRegistryIntegrityError, "unversioned"):
                SQLiteAnchorRepository(dirty, self.keyring)

    def test_missing_unique_checkpoint_hash_index_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "no-unique-hash.sqlite3"
            connection = sqlite3.connect(path)
            connection.execute(
                "CREATE TABLE root_checkpoints("
                "anchor_sequence INTEGER PRIMARY KEY, checkpoint_hash TEXT NOT NULL, "
                "checkpoint_json TEXT NOT NULL UNIQUE)"
            )
            connection.execute("CREATE INDEX root_checkpoint_hash_lookup ON root_checkpoints(checkpoint_hash)")
            connection.execute(
                "CREATE TRIGGER root_checkpoints_no_update BEFORE UPDATE ON root_checkpoints "
                "BEGIN SELECT RAISE(ABORT, 'root checkpoint registry is append-only'); END"
            )
            connection.execute(
                "CREATE TRIGGER root_checkpoints_no_delete BEFORE DELETE ON root_checkpoints "
                "BEGIN SELECT RAISE(ABORT, 'root checkpoint registry is append-only'); END"
            )
            connection.execute("PRAGMA user_version = 1")
            connection.close()
            with self.assertRaisesRegex(AnchorRegistryIntegrityError, "uniqueness constraint"):
                SQLiteAnchorRepository(path, self.keyring)

    def test_bad_table_definition_and_missing_append_only_guard_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            malformed = Path(directory) / "malformed.sqlite3"
            connection = sqlite3.connect(malformed)
            connection.execute("CREATE TABLE root_checkpoints(anchor_sequence TEXT)")
            connection.execute("PRAGMA user_version = 1")
            connection.close()
            with self.assertRaisesRegex(AnchorRegistryIntegrityError, "columns"):
                SQLiteAnchorRepository(malformed, self.keyring)

            missing_guard = Path(directory) / "missing-guard.sqlite3"
            with SQLiteAnchorRepository(missing_guard, self.keyring):
                pass
            connection = sqlite3.connect(missing_guard)
            connection.execute("DROP TRIGGER root_checkpoints_no_delete")
            connection.commit()
            connection.close()
            with self.assertRaisesRegex(AnchorRegistryIntegrityError, "triggers"):
                SQLiteAnchorRepository(missing_guard, self.keyring)

    def test_append_only_sql_guards_block_update_and_delete(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "immutable.sqlite3"
            with SQLiteAnchorRepository(path, self.keyring) as repository:
                repository.append(self.issue())
            connection = sqlite3.connect(path)
            try:
                with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                    connection.execute("UPDATE root_checkpoints SET checkpoint_hash = ? WHERE anchor_sequence = 1", ("f" * 64,))
                with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                    connection.execute("DELETE FROM root_checkpoints WHERE anchor_sequence = 1")
            finally:
                connection.close()

    def test_corrupted_persisted_checkpoint_is_detected_on_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tampered.sqlite3"
            with SQLiteAnchorRepository(path, self.keyring) as repository:
                repository.append(self.issue())
            connection = sqlite3.connect(path)
            try:
                connection.execute("DROP TRIGGER root_checkpoints_no_update")
                connection.execute("UPDATE root_checkpoints SET checkpoint_json = '{}' WHERE anchor_sequence = 1")
                connection.commit()
            finally:
                connection.close()
            with self.assertRaises(AnchorRegistryIntegrityError):
                SQLiteAnchorRepository(path, self.keyring)

    def test_persisted_checkpoint_hash_mismatch_is_detected_by_get(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hash-mismatch.sqlite3"
            with SQLiteAnchorRepository(path, self.keyring) as repository:
                repository.append(self.issue())
                connection = sqlite3.connect(path)
                try:
                    connection.execute("DROP TRIGGER root_checkpoints_no_update")
                    connection.execute(
                        "UPDATE root_checkpoints SET checkpoint_hash = ? WHERE anchor_sequence = 1",
                        ("f" * 64,),
                    )
                    connection.execute(
                        "CREATE TRIGGER root_checkpoints_no_update BEFORE UPDATE ON root_checkpoints "
                        "BEGIN SELECT RAISE(ABORT, 'root checkpoint registry is append-only'); END"
                    )
                    connection.commit()
                finally:
                    connection.close()
                with self.assertRaisesRegex(AnchorRegistryIntegrityError, "identity or hash"):
                    repository.get(1)

    def test_repository_rejects_bad_constructor_inputs_and_closed_access(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with SQLiteAnchorRepository(Path(directory) / "type-check.sqlite3", self.keyring) as open_repository:
                with self.assertRaisesRegex(TypeError, "RootCheckpoint"):
                    open_repository.append(object())  # type: ignore[arg-type]
        with self.assertRaisesRegex(ValueError, "database_path"):
            SQLiteAnchorRepository(" ", self.keyring)
        with self.assertRaises(TypeError):
            SQLiteAnchorRepository(":memory:", object())  # type: ignore[arg-type]
        for timeout in (0, -1, True, "5"):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                SQLiteAnchorRepository(":memory:", self.keyring, timeout=timeout)  # type: ignore[arg-type]
        repository = SQLiteAnchorRepository(":memory:", self.keyring)
        repository.close()
        repository.close()
        with self.assertRaises(AnchorRepositoryClosed):
            repository.latest()
        with self.assertRaises(AnchorRepositoryClosed):
            repository.list_checkpoints()
        with self.assertRaises(AnchorRepositoryClosed):
            repository.verify_all()
        with self.assertRaises(AnchorRepositoryClosed):
            repository.append(self.issue())
        with self.assertRaises(AnchorRepositoryClosed):
            repository.__enter__()
        with self.assertRaises(ValueError):
            repository.get(0)

    def test_bad_integrity_check_and_missing_table_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broken.sqlite3"
            with SQLiteAnchorRepository(path, self.keyring):
                pass
            connection = sqlite3.connect(path)
            connection.execute("DROP TABLE root_checkpoints")
            connection.execute("PRAGMA user_version = 1")
            connection.commit()
            connection.close()
            with self.assertRaisesRegex(AnchorRegistryIntegrityError, "table is missing"):
                SQLiteAnchorRepository(path, self.keyring)


if __name__ == "__main__":
    unittest.main()


class SQLiteAnchorFailurePathTests(unittest.TestCase):
    def setUp(self) -> None:
        private = bytes(range(32))
        public = Ed25519PrivateKey.from_private_bytes(private).public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )
        self.private = private
        self.keyring = AnchorKeyring([
            AnchorKey("root-key", public, AnchorKeyStatus.ACTIVE, BASE_TIME)
        ])

    def issue(self, *, sequence=1, previous=GENESIS_ANCHOR_HASH, issued_at=None):
        return RootCheckpoint.issue(
            anchor_sequence=sequence,
            ledger_sequence=sequence,
            ledger_root_hash=ROOT_A,
            ledger_head_hash=HEAD_A,
            previous_anchor_hash=previous,
            key_id="root-key",
            issued_at=issued_at or BASE_TIME + timedelta(seconds=sequence),
            signing_private_key=self.private,
        )

    def test_bad_integrity_result_and_unsupported_schema_recheck_are_rejected(self) -> None:
        repository = SQLiteAnchorRepository(":memory:", self.keyring)
        real_connection = repository._connection

        class BadIntegrityConnection:
            @staticmethod
            def execute(sql, parameters=()):
                if sql == "PRAGMA integrity_check":
                    return type(
                        "Cursor", (),
                        {
                            "fetchone": staticmethod(lambda: ("corrupt",)),
                            "fetchall": staticmethod(lambda: [("corrupt",)]),
                        },
                    )()
                return real_connection.execute(sql, parameters)

        repository._connection = BadIntegrityConnection()  # type: ignore[assignment]
        try:
            with self.assertRaisesRegex(AnchorRegistryIntegrityError, "integrity_check"):
                repository._initialize_schema()
        finally:
            repository._connection = real_connection
            repository.close()

        second = SQLiteAnchorRepository(":memory:", self.keyring)
        try:
            second._connection.execute("PRAGMA user_version = 0")
            with self.assertRaises(AnchorSchemaVersionError):
                second._verify_schema()
        finally:
            second.close()

    def test_schema_initialization_rolls_back_partial_ddl_on_trigger_creation_failure(self) -> None:
        real_connect = sqlite3.connect

        class FailTriggerConnection(sqlite3.Connection):
            fail_without_rollback = False

            def execute(self, sql, parameters=(), /):
                if "CREATE TRIGGER root_checkpoints_no_update" in sql:
                    if not self.fail_without_rollback and self.in_transaction:
                        super().execute("ROLLBACK")
                    raise sqlite3.OperationalError("simulated DDL failure")
                return super().execute(sql, parameters)

        for auto_rollback in (False, True):
            with self.subTest(auto_rollback=auto_rollback), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "ddl-failure.sqlite3"
                def connect_with_failure(*args, **kwargs):
                    kwargs["factory"] = FailTriggerConnection
                    connection = real_connect(*args, **kwargs)
                    connection.fail_without_rollback = auto_rollback
                    return connection
                with patch.object(sqlite_transparency_module.sqlite3, "connect", side_effect=connect_with_failure):
                    with self.assertRaisesRegex(sqlite3.OperationalError, "simulated DDL failure"):
                        SQLiteAnchorRepository(path, self.keyring)
                connection = real_connect(path)
                try:
                    self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 0)
                    self.assertIsNone(connection.execute(
                        "SELECT 1 FROM sqlite_schema WHERE name='root_checkpoints'"
                    ).fetchone())
                finally:
                    connection.close()

    def test_malformed_json_and_identity_mismatch_are_detected_during_reopen(self) -> None:
        for payload_mode in ("invalid_json", "wrong_identity"):
            with self.subTest(payload_mode=payload_mode), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "bad-payload.sqlite3"
                checkpoint = self.issue()
                with SQLiteAnchorRepository(path, self.keyring) as repository:
                    repository.append(checkpoint)
                connection = sqlite3.connect(path)
                try:
                    connection.execute("DROP TRIGGER root_checkpoints_no_update")
                    if payload_mode == "invalid_json":
                        payload = "{"
                    else:
                        altered = self.issue(sequence=2, previous=GENESIS_ANCHOR_HASH)
                        import json
                        payload = json.dumps(altered.to_dict(), sort_keys=True, separators=(",", ":"))
                    connection.execute(
                        "UPDATE root_checkpoints SET checkpoint_json = ? WHERE anchor_sequence = 1",
                        (payload,),
                    )
                    connection.execute(
                        "CREATE TRIGGER root_checkpoints_no_update BEFORE UPDATE ON root_checkpoints "
                        "BEGIN SELECT RAISE(ABORT, 'root checkpoint registry is append-only'); END"
                    )
                    connection.commit()
                finally:
                    connection.close()
                expected = "JSON is invalid" if payload_mode == "invalid_json" else "identity or hash"
                with self.assertRaisesRegex(AnchorRegistryIntegrityError, expected):
                    SQLiteAnchorRepository(path, self.keyring)

    def test_validly_signed_broken_chain_is_rejected_after_reload(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broken-chain.sqlite3"
            bad = self.issue(previous="e" * 64)
            with SQLiteAnchorRepository(path, self.keyring):
                pass
            connection = sqlite3.connect(path)
            try:
                import json
                connection.execute("INSERT INTO root_checkpoints VALUES (?, ?, ?)", (
                    bad.anchor_sequence,
                    bad.checkpoint_hash,
                    json.dumps(bad.to_dict(), sort_keys=True, separators=(",", ":")),
                ))
                connection.commit()
            finally:
                connection.close()
            with self.assertRaisesRegex(AnchorRegistryIntegrityError, "chain failed verification"):
                SQLiteAnchorRepository(path, self.keyring)

    def test_get_rejects_malformed_checkpoint_json_while_repository_is_open(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "get-bad-json.sqlite3"
            with SQLiteAnchorRepository(path, self.keyring) as repository:
                repository.append(self.issue())
                connection = sqlite3.connect(path)
                try:
                    connection.execute("DROP TRIGGER root_checkpoints_no_update")
                    connection.execute("UPDATE root_checkpoints SET checkpoint_json = '{' WHERE anchor_sequence = 1")
                    connection.execute(
                        "CREATE TRIGGER root_checkpoints_no_update BEFORE UPDATE ON root_checkpoints "
                        "BEGIN SELECT RAISE(ABORT, 'root checkpoint registry is append-only'); END"
                    )
                    connection.commit()
                finally:
                    connection.close()
                with self.assertRaisesRegex(AnchorRegistryIntegrityError, "JSON is invalid"):
                    repository.get(1)

    def test_second_valid_checkpoint_advances_sqlite_registry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with SQLiteAnchorRepository(Path(directory) / "two-roots.sqlite3", self.keyring) as repository:
                first = self.issue()
                repository.append(first)
                second = self.issue(
                    sequence=2,
                    previous=first.checkpoint_hash,
                    issued_at=first.issued_at + timedelta(seconds=1),
                )
                self.assertEqual(repository.append(second), AnchorAppendDisposition.CREATED)
                self.assertEqual(repository.latest(), second)

    def test_append_rolls_back_when_sqlite_aborts_transaction_before_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with SQLiteAnchorRepository(Path(directory) / "auto-rollback.sqlite3", self.keyring) as repository:
                original = repository._connection

                class AutoRollbackProxy:
                    @property
                    def in_transaction(self):
                        return original.in_transaction

                    def execute(self, sql, parameters=()):
                        if sql.startswith("INSERT INTO root_checkpoints"):
                            original.execute("ROLLBACK")
                            raise sqlite3.OperationalError("simulated engine rollback")
                        return original.execute(sql, parameters)

                repository._connection = AutoRollbackProxy()  # type: ignore[assignment]
                try:
                    with self.assertRaisesRegex(sqlite3.OperationalError, "engine rollback"):
                        repository.append(self.issue())
                    self.assertFalse(original.in_transaction)
                finally:
                    repository._connection = original
                self.assertEqual(repository.list_checkpoints(), ())
