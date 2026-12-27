from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from aletheia.application.witness import (
    WitnessPublicationService,
    WitnessPublicationState,
    WitnessTransportError,
    WitnessCheckpointIntegrityError,
)
from aletheia.domain.transparency import (
    AnchorKey,
    AnchorKeyStatus,
    AnchorKeyring,
    GENESIS_ANCHOR_HASH,
    RootCheckpoint,
)
from aletheia.domain.witness import (
    MERKLE_EMPTY_ROOT,
    WitnessReceipt,
    WitnessTrustRegistry,
)
from aletheia.infrastructure.sqlite_witness_outbox import (
    SQLiteWitnessOutbox,
    WitnessOutboxConflict,
    WitnessOutboxLeaseError,
    WitnessOutboxSchemaError,
)


NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
WITNESS_ID = "witness-one"
LEDGER_PRIVATE = bytes(range(1, 33))
WITNESS_PRIVATE = bytes(range(33, 65))


def raw_public_key(private_key: bytes) -> bytes:
    return Ed25519PrivateKey.from_private_bytes(private_key).public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


def leaf_hash(data: bytes) -> bytes:
    return hashlib.sha256(b"\x00" + data).digest()


def node_hash(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(b"\x01" + left + right).digest()


def largest_power_of_two_less_than(value: int) -> int:
    return 1 << ((value - 1).bit_length() - 1)


def merkle_hash(entries: list[bytes]) -> bytes:
    if not entries:
        return hashlib.sha256(b"").digest()
    if len(entries) == 1:
        return leaf_hash(entries[0])
    split = largest_power_of_two_less_than(len(entries))
    return node_hash(merkle_hash(entries[:split]), merkle_hash(entries[split:]))


def inclusion_path(entries: list[bytes], index: int) -> tuple[str, ...]:
    if len(entries) == 1:
        return ()
    split = largest_power_of_two_less_than(len(entries))
    if index < split:
        return inclusion_path(entries[:split], index) + (merkle_hash(entries[split:]).hex(),)
    return inclusion_path(entries[split:], index - split) + (merkle_hash(entries[:split]).hex(),)


def consistency_path(old_size: int, entries: list[bytes], complete: bool = True) -> tuple[str, ...]:
    new_size = len(entries)
    if old_size == 0 or old_size == new_size:
        return ()
    split = largest_power_of_two_less_than(new_size)
    if old_size <= split:
        return consistency_path(old_size, entries[:split], complete) + (merkle_hash(entries[split:]).hex(),)
    return consistency_path(old_size - split, entries[split:], False) + (merkle_hash(entries[:split]).hex(),)


def make_checkpoint(sequence: int, previous_anchor_hash: str | None = None) -> RootCheckpoint:
    previous_hash = (
        GENESIS_ANCHOR_HASH
        if sequence == 1 and previous_anchor_hash is None
        else previous_anchor_hash or "f" * 64
    )
    return RootCheckpoint.issue(
        anchor_sequence=sequence,
        ledger_sequence=sequence,
        ledger_root_hash=hashlib.sha256(f"ledger-root-{sequence}".encode()).hexdigest(),
        ledger_head_hash=hashlib.sha256(f"ledger-head-{sequence}".encode()).hexdigest(),
        previous_anchor_hash=previous_hash,
        key_id="ledger-key",
        issued_at=NOW + timedelta(seconds=sequence),
        signing_private_key=LEDGER_PRIVATE,
    )


def make_receipt(
    checkpoint: RootCheckpoint,
    witness_entries: list[bytes],
    previous_entries: list[bytes],
    *,
    issued_at: datetime | None = None,
) -> WitnessReceipt:
    all_entries = witness_entries + [bytes.fromhex(checkpoint.checkpoint_hash)]
    index = len(witness_entries)
    return WitnessReceipt.issue(
        witness_id=WITNESS_ID,
        checkpoint_hash=checkpoint.checkpoint_hash,
        tree_size=len(all_entries),
        leaf_index=index,
        tree_root_hash=merkle_hash(all_entries).hex(),
        issued_at=issued_at or NOW + timedelta(seconds=checkpoint.anchor_sequence + 10),
        key_id="witness-key",
        inclusion_path=inclusion_path(all_entries, index),
        previous_tree_size=len(previous_entries),
        previous_tree_root_hash=merkle_hash(previous_entries).hex() if previous_entries else MERKLE_EMPTY_ROOT,
        consistency_path=consistency_path(len(previous_entries), all_entries),
        signing_private_key=WITNESS_PRIVATE,
    )


class FakeWitnessTransport:
    def __init__(self, outcomes: list[object]) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[dict[str, object]] = []

    def submit(
        self,
        checkpoint: RootCheckpoint,
        *,
        idempotency_key: str,
        previous_tree_size: int,
        previous_tree_root_hash: str,
        timeout_seconds: float,
    ) -> WitnessReceipt:
        self.calls.append(
            {
                "checkpoint_hash": checkpoint.checkpoint_hash,
                "idempotency_key": idempotency_key,
                "previous_tree_size": previous_tree_size,
                "previous_tree_root_hash": previous_tree_root_hash,
                "timeout_seconds": timeout_seconds,
            }
        )
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome  # type: ignore[return-value]


class WitnessPublicationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.witness_keys = AnchorKeyring([
            AnchorKey(
                "witness-key",
                raw_public_key(WITNESS_PRIVATE),
                AnchorKeyStatus.ACTIVE,
                NOW - timedelta(days=1),
            )
        ])
        self.trust = WitnessTrustRegistry({WITNESS_ID: self.witness_keys})
        self.checkpoint_keyring = AnchorKeyring([
            AnchorKey(
                "ledger-key",
                raw_public_key(LEDGER_PRIVATE),
                AnchorKeyStatus.ACTIVE,
                NOW - timedelta(days=1),
            )
        ])

    def test_enqueue_rejects_checkpoint_with_invalid_ledger_signature(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = RootCheckpoint.issue(
                anchor_sequence=1,
                ledger_sequence=1,
                ledger_root_hash="a" * 64,
                ledger_head_hash="b" * 64,
                previous_anchor_hash=GENESIS_ANCHOR_HASH,
                key_id="ledger-key",
                issued_at=NOW,
                signing_private_key=bytes(range(65, 97)),
            )
            with SQLiteWitnessOutbox(Path(directory) / "invalid-ledger-signature.sqlite3") as outbox:
                service = WitnessPublicationService(
                    outbox,
                    FakeWitnessTransport([]),
                    self.trust,
                    self.checkpoint_keyring,
                )
                key = WitnessPublicationService.idempotency_key(WITNESS_ID, checkpoint)
                with self.assertRaises(WitnessCheckpointIntegrityError):
                    service.enqueue(WITNESS_ID, checkpoint, created_at=NOW)
                self.assertIsNone(outbox.get_state(WITNESS_ID, key))

    def test_outbox_enqueue_is_idempotent_and_rejects_key_reuse(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = make_checkpoint(1)
            transport = FakeWitnessTransport([])
            with SQLiteWitnessOutbox(Path(directory) / "outbox.sqlite3") as outbox:
                service = WitnessPublicationService(outbox, transport, self.trust, self.checkpoint_keyring)
                key = service.enqueue(WITNESS_ID, checkpoint, created_at=NOW)
                self.assertEqual(service.enqueue(WITNESS_ID, checkpoint, created_at=NOW), key)
                self.assertEqual(outbox.get_state(WITNESS_ID, key), "PENDING")
                changed = make_checkpoint(2)
                with self.assertRaises(WitnessOutboxConflict):
                    outbox.enqueue(WITNESS_ID, changed, key, NOW)

    def test_outbox_retry_uses_explicit_clock_and_lease_token(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = make_checkpoint(1)
            with SQLiteWitnessOutbox(Path(directory) / "retry.sqlite3") as outbox:
                service = WitnessPublicationService(outbox, FakeWitnessTransport([]), self.trust, self.checkpoint_keyring)
                key = service.enqueue(WITNESS_ID, checkpoint, created_at=NOW)
                first = outbox.claim_next(WITNESS_ID, NOW, lease_seconds=1)
                self.assertIsNotNone(first)
                self.assertEqual(first.attempts, 1)
                outbox.schedule_retry(first, NOW + timedelta(seconds=5), "NETWORK", NOW)
                self.assertEqual(outbox.get_state(WITNESS_ID, key), "PENDING")
                self.assertIsNone(outbox.claim_next(WITNESS_ID, NOW + timedelta(seconds=4), 30))
                second = outbox.claim_next(WITNESS_ID, NOW + timedelta(seconds=5), 30)
                self.assertIsNotNone(second)
                self.assertEqual(second.attempts, 2)
                with self.assertRaises(WitnessOutboxLeaseError):
                    outbox.mark_failed(first, "STALE_LEASE", NOW + timedelta(seconds=5))
                outbox.mark_failed(second, "PERMANENT", NOW + timedelta(seconds=5))
                self.assertEqual(outbox.get_state(WITNESS_ID, key), "FAILED")

    def test_fifo_uses_enqueue_order_not_caller_timestamps_or_hash_order(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkpoint_one = make_checkpoint(1)
            checkpoint_two = make_checkpoint(2, checkpoint_one.checkpoint_hash)
            with SQLiteWitnessOutbox(Path(directory) / "fifo-rowid.sqlite3") as outbox:
                service = WitnessPublicationService(outbox, FakeWitnessTransport([]), self.trust, self.checkpoint_keyring)
                service.enqueue(
                    WITNESS_ID,
                    checkpoint_one,
                    created_at=NOW + timedelta(seconds=60),
                )
                service.enqueue(
                    WITNESS_ID,
                    checkpoint_two,
                    created_at=NOW,
                )
                first = outbox.claim_next(WITNESS_ID, NOW + timedelta(seconds=60), 30)
                self.assertIsNotNone(first)
                self.assertEqual(first.checkpoint, checkpoint_one)
                self.assertIsNone(
                    outbox.claim_next(WITNESS_ID, NOW + timedelta(seconds=60), 30)
                )

    def test_one_active_lease_per_witness_prevents_parallel_publication(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkpoint_one = make_checkpoint(1)
            checkpoint_two = make_checkpoint(2)
            with SQLiteWitnessOutbox(Path(directory) / "single-flight.sqlite3") as outbox:
                service = WitnessPublicationService(outbox, FakeWitnessTransport([]), self.trust, self.checkpoint_keyring)
                service.enqueue(WITNESS_ID, checkpoint_one, created_at=NOW)
                service.enqueue(WITNESS_ID, checkpoint_two, created_at=NOW + timedelta(seconds=1))
                first = outbox.claim_next(WITNESS_ID, NOW + timedelta(seconds=2), 30)
                self.assertEqual(first.checkpoint, checkpoint_one)
                self.assertIsNone(
                    outbox.claim_next(WITNESS_ID, NOW + timedelta(seconds=3), 30)
                )

    def test_due_later_item_cannot_bypass_head_item_waiting_for_retry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkpoint_one = make_checkpoint(1)
            checkpoint_two = make_checkpoint(2)
            with SQLiteWitnessOutbox(Path(directory) / "fifo-retry.sqlite3") as outbox:
                service = WitnessPublicationService(outbox, FakeWitnessTransport([]), self.trust, self.checkpoint_keyring)
                key_one = service.enqueue(WITNESS_ID, checkpoint_one, created_at=NOW)
                service.enqueue(WITNESS_ID, checkpoint_two, created_at=NOW + timedelta(seconds=1))
                first = outbox.claim_next(WITNESS_ID, NOW + timedelta(seconds=2), 30)
                outbox.schedule_retry(
                    first,
                    NOW + timedelta(seconds=20),
                    "NETWORK",
                    NOW + timedelta(seconds=2),
                )
                self.assertEqual(outbox.get_state(WITNESS_ID, key_one), "PENDING")
                self.assertIsNone(
                    outbox.claim_next(WITNESS_ID, NOW + timedelta(seconds=10), 30)
                )
                retried = outbox.claim_next(WITNESS_ID, NOW + timedelta(seconds=20), 30)
                self.assertEqual(retried.checkpoint, checkpoint_one)
                self.assertEqual(retried.attempts, 2)

    def test_outbox_releases_expired_lease_to_a_new_worker(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = make_checkpoint(1)
            with SQLiteWitnessOutbox(Path(directory) / "lease.sqlite3") as outbox:
                outbox.enqueue(
                    WITNESS_ID,
                    checkpoint,
                    WitnessPublicationService.idempotency_key(WITNESS_ID, checkpoint),
                    NOW,
                )
                first = outbox.claim_next(WITNESS_ID, NOW, 2)
                second = outbox.claim_next(WITNESS_ID, NOW + timedelta(seconds=3), 2)
                self.assertIsNotNone(first)
                self.assertIsNotNone(second)
                self.assertNotEqual(first.lease_token, second.lease_token)
                with self.assertRaises(WitnessOutboxLeaseError):
                    outbox.schedule_retry(
                        first,
                        NOW + timedelta(seconds=10),
                        "STALE",
                        NOW + timedelta(seconds=3),
                    )

    def test_signed_receipt_is_persisted_with_checkpoint_and_reloaded(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "persist.sqlite3"
            checkpoint = make_checkpoint(1)
            receipt = make_receipt(checkpoint, [], [])
            with SQLiteWitnessOutbox(path) as outbox:
                service = WitnessPublicationService(outbox, FakeWitnessTransport([receipt]), self.trust, self.checkpoint_keyring)
                key = service.enqueue(WITNESS_ID, checkpoint, created_at=NOW)
                result = service.process_one(WITNESS_ID, now=NOW + timedelta(seconds=1))
                self.assertEqual(result.state, WitnessPublicationState.DELIVERED)
                self.assertEqual(outbox.get_state(WITNESS_ID, key), "DELIVERED")
                head = outbox.get_tree_head(WITNESS_ID)
                self.assertEqual(head.checkpoint, checkpoint)
                self.assertEqual(head.receipt, receipt)
                self.assertEqual(outbox.list_tree_heads(WITNESS_ID), (head,))
            with SQLiteWitnessOutbox(path) as reopened:
                head = reopened.get_tree_head(WITNESS_ID)
                self.assertEqual(head.checkpoint.checkpoint_hash, checkpoint.checkpoint_hash)
                self.assertEqual(reopened.list_tree_heads(WITNESS_ID), (head,))

    def test_service_publishes_sequential_checkpoints_and_revalidates_history(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.sqlite3"
            checkpoint_one = make_checkpoint(1)
            checkpoint_two = make_checkpoint(2, checkpoint_one.checkpoint_hash)
            receipt_one = make_receipt(checkpoint_one, [], [])
            first_leaf = bytes.fromhex(checkpoint_one.checkpoint_hash)
            receipt_two = make_receipt(checkpoint_two, [first_leaf], [first_leaf])
            transport = FakeWitnessTransport([receipt_one, receipt_two])
            with SQLiteWitnessOutbox(path) as outbox:
                service = WitnessPublicationService(outbox, transport, self.trust, self.checkpoint_keyring)
                key_one = service.enqueue(WITNESS_ID, checkpoint_one, created_at=NOW)
                key_two = service.enqueue(WITNESS_ID, checkpoint_two, created_at=NOW + timedelta(seconds=1))
                first = service.process_one(WITNESS_ID, now=NOW + timedelta(seconds=2))
                second = service.process_one(WITNESS_ID, now=NOW + timedelta(seconds=3))
                self.assertEqual(first.state, WitnessPublicationState.DELIVERED)
                self.assertEqual(second.state, WitnessPublicationState.DELIVERED)
                self.assertEqual(outbox.get_state(WITNESS_ID, key_one), "DELIVERED")
                self.assertEqual(outbox.get_state(WITNESS_ID, key_two), "DELIVERED")
                self.assertEqual(len(outbox.list_tree_heads(WITNESS_ID)), 2)
                self.assertEqual(transport.calls[1]["previous_tree_size"], 1)

    def test_retry_reuses_same_idempotency_key_and_schedules_bounded_backoff(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = make_checkpoint(1)
            receipt = make_receipt(checkpoint, [], [])
            transport = FakeWitnessTransport([
                WitnessTransportError("NETWORK", retryable=True),
                receipt,
            ])
            with SQLiteWitnessOutbox(Path(directory) / "retry-service.sqlite3") as outbox:
                service = WitnessPublicationService(outbox, transport, self.trust, self.checkpoint_keyring)
                key = service.enqueue(WITNESS_ID, checkpoint, created_at=NOW)
                retry = service.process_one(WITNESS_ID, now=NOW + timedelta(seconds=1))
                self.assertEqual(retry.state, WitnessPublicationState.RETRY_SCHEDULED)
                self.assertEqual(retry.next_attempt_at, NOW + timedelta(seconds=3))
                self.assertEqual(outbox.get_state(WITNESS_ID, key), "PENDING")
                delivered = service.process_one(WITNESS_ID, now=NOW + timedelta(seconds=3))
                self.assertEqual(delivered.state, WitnessPublicationState.DELIVERED)
                self.assertEqual(transport.calls[0]["idempotency_key"], transport.calls[1]["idempotency_key"])

    def test_permanent_transport_failure_and_invalid_receipt_are_terminal(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = make_checkpoint(1)
            second_witness = "witness-two"
            second_trust = WitnessTrustRegistry({
                WITNESS_ID: self.witness_keys,
                second_witness: self.witness_keys,
            })
            transport = FakeWitnessTransport([
                WitnessTransportError("UNAUTHORIZED", retryable=False),
                object(),
            ])
            with SQLiteWitnessOutbox(Path(directory) / "terminal.sqlite3") as outbox:
                service = WitnessPublicationService(outbox, transport, second_trust, self.checkpoint_keyring)
                key_one = service.enqueue(WITNESS_ID, checkpoint, created_at=NOW)
                key_two = service.enqueue(second_witness, checkpoint, created_at=NOW)
                first = service.process_one(WITNESS_ID, now=NOW + timedelta(seconds=1))
                second = service.process_one(second_witness, now=NOW + timedelta(seconds=2))
                self.assertEqual(first.state, WitnessPublicationState.FAILED)
                self.assertEqual(first.error_code, "UNAUTHORIZED")
                self.assertEqual(second.state, WitnessPublicationState.FAILED)
                self.assertEqual(second.error_code, "INVALID_RECEIPT")
                self.assertEqual(outbox.get_state(WITNESS_ID, key_one), "FAILED")
                self.assertEqual(outbox.get_state(second_witness, key_two), "FAILED")

    def test_operator_retry_failed_reuses_same_checkpoint_and_idempotency_key(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = make_checkpoint(1)
            receipt = make_receipt(checkpoint, [], [])
            transport = FakeWitnessTransport([
                WitnessTransportError("UNAUTHORIZED", retryable=False),
                receipt,
            ])
            with SQLiteWitnessOutbox(Path(directory) / "operator-retry.sqlite3") as outbox:
                service = WitnessPublicationService(outbox, transport, self.trust, self.checkpoint_keyring)
                key = service.enqueue(WITNESS_ID, checkpoint, created_at=NOW)
                failed = service.process_one(WITNESS_ID, now=NOW + timedelta(seconds=1))
                self.assertEqual(failed.state, WitnessPublicationState.FAILED)
                self.assertEqual(outbox.get_state(WITNESS_ID, key), "FAILED")
                self.assertTrue(service.retry_failed(
                    WITNESS_ID,
                    key,
                    now=NOW + timedelta(seconds=2),
                ))
                self.assertFalse(service.retry_failed(
                    WITNESS_ID,
                    key,
                    now=NOW + timedelta(seconds=3),
                ))
                delivered = service.process_one(WITNESS_ID, now=NOW + timedelta(seconds=2))
                self.assertEqual(delivered.state, WitnessPublicationState.DELIVERED)
                self.assertEqual(delivered.attempts, 2)
                self.assertEqual(transport.calls[0]["idempotency_key"], transport.calls[1]["idempotency_key"])
                self.assertEqual(outbox.get_state(WITNESS_ID, key), "DELIVERED")

    def test_invalid_stored_history_blocks_next_publication(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tampered-history.sqlite3"
            checkpoint_one = make_checkpoint(1)
            checkpoint_two = make_checkpoint(2)
            receipt_one = make_receipt(checkpoint_one, [], [])
            with SQLiteWitnessOutbox(path) as outbox:
                service = WitnessPublicationService(outbox, FakeWitnessTransport([receipt_one]), self.trust, self.checkpoint_keyring)
                service.enqueue(WITNESS_ID, checkpoint_one, created_at=NOW)
                self.assertEqual(
                    service.process_one(WITNESS_ID, now=NOW + timedelta(seconds=1)).state,
                    WitnessPublicationState.DELIVERED,
                )
                service.enqueue(WITNESS_ID, checkpoint_two, created_at=NOW + timedelta(seconds=2))
                connection = outbox._connection
                connection.execute(
                    "UPDATE witness_tree_heads SET root_hash = ? WHERE witness_id = ?",
                    ("f" * 64, WITNESS_ID),
                )
                transport = FakeWitnessTransport([make_receipt(checkpoint_two, [bytes.fromhex(checkpoint_one.checkpoint_hash)], [bytes.fromhex(checkpoint_one.checkpoint_hash)])])
                service = WitnessPublicationService(outbox, transport, self.trust, self.checkpoint_keyring)
                result = service.process_one(WITNESS_ID, now=NOW + timedelta(seconds=3))
                self.assertEqual(result.state, WitnessPublicationState.FAILED)
                self.assertEqual(result.error_code, "LOCAL_HISTORY_INVALID")
                self.assertEqual(transport.calls, [])

    def test_corrupted_persisted_receipt_signature_is_local_history_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "corrupted-receipt-signature.sqlite3"
            checkpoint_one = make_checkpoint(1)
            checkpoint_two = make_checkpoint(2, checkpoint_one.checkpoint_hash)
            receipt_one = make_receipt(checkpoint_one, [], [])
            with SQLiteWitnessOutbox(path) as outbox:
                service = WitnessPublicationService(
                    outbox,
                    FakeWitnessTransport([receipt_one]),
                    self.trust,
                    self.checkpoint_keyring,
                )
                service.enqueue(WITNESS_ID, checkpoint_one, created_at=NOW)
                delivered = service.process_one(
                    WITNESS_ID,
                    now=NOW + timedelta(seconds=1),
                )
                self.assertEqual(delivered.state, WitnessPublicationState.DELIVERED)
                service.enqueue(
                    WITNESS_ID,
                    checkpoint_two,
                    created_at=NOW + timedelta(seconds=2),
                )

                corrupted = receipt_one.to_dict()
                corrupted["signature"] = "f" * 128
                outbox._connection.execute(
                    """UPDATE witness_publication_outbox
                       SET receipt_json = ?
                       WHERE witness_id = ? AND checkpoint_hash = ?""",
                    (
                        json.dumps(corrupted, sort_keys=True, separators=(",", ":")),
                        WITNESS_ID,
                        checkpoint_one.checkpoint_hash,
                    ),
                )
                transport = FakeWitnessTransport([
                    make_receipt(
                        checkpoint_two,
                        [bytes.fromhex(checkpoint_one.checkpoint_hash)],
                        [bytes.fromhex(checkpoint_one.checkpoint_hash)],
                    )
                ])
                service = WitnessPublicationService(
                    outbox,
                    transport,
                    self.trust,
                    self.checkpoint_keyring,
                )
                result = service.process_one(
                    WITNESS_ID,
                    now=NOW + timedelta(seconds=3),
                )
                self.assertEqual(result.state, WitnessPublicationState.FAILED)
                self.assertEqual(result.error_code, "LOCAL_HISTORY_INVALID")
                self.assertEqual(transport.calls, [])

    def test_v1_migration_backfills_checkpoint_for_existing_delivered_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy-v1.sqlite3"
            checkpoint = make_checkpoint(1)
            receipt = make_receipt(checkpoint, [], [])
            key = WitnessPublicationService.idempotency_key(WITNESS_ID, checkpoint)
            timestamp = NOW.isoformat(timespec="microseconds").replace("+00:00", "Z")
            checkpoint_json = json.dumps(checkpoint.to_dict(), sort_keys=True, separators=(",", ":"))
            receipt_json = json.dumps(receipt.to_dict(), sort_keys=True, separators=(",", ":"))
            connection = sqlite3.connect(path)
            try:
                connection.execute(
                    """CREATE TABLE witness_publication_outbox (
                        witness_id TEXT NOT NULL,
                        idempotency_key TEXT NOT NULL,
                        checkpoint_hash TEXT NOT NULL,
                        checkpoint_json TEXT NOT NULL,
                        state TEXT NOT NULL,
                        attempts INTEGER NOT NULL,
                        next_attempt_at TEXT NOT NULL,
                        lease_token TEXT,
                        lease_until TEXT,
                        receipt_json TEXT,
                        error_code TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY(witness_id, idempotency_key),
                        UNIQUE(witness_id, checkpoint_hash)
                    )"""
                )
                connection.execute(
                    """CREATE INDEX witness_outbox_ready_idx
                       ON witness_publication_outbox(witness_id, state, next_attempt_at, created_at)"""
                )
                connection.execute(
                    """CREATE TABLE witness_tree_heads (
                        witness_id TEXT PRIMARY KEY,
                        tree_size INTEGER NOT NULL,
                        root_hash TEXT NOT NULL,
                        receipt_json TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )"""
                )
                connection.execute(
                    """INSERT INTO witness_publication_outbox VALUES
                       (?, ?, ?, ?, 'DELIVERED', 1, ?, NULL, NULL, ?, NULL, ?, ?)""",
                    (
                        WITNESS_ID, key, checkpoint.checkpoint_hash, checkpoint_json,
                        timestamp, receipt_json, timestamp, timestamp,
                    ),
                )
                connection.execute(
                    "INSERT INTO witness_tree_heads VALUES (?, ?, ?, ?, ?)",
                    (WITNESS_ID, receipt.tree_size, receipt.tree_root_hash, receipt_json, timestamp),
                )
                connection.execute("PRAGMA user_version = 1")
                connection.commit()
            finally:
                connection.close()

            with SQLiteWitnessOutbox(path) as migrated:
                head = migrated.get_tree_head(WITNESS_ID)
                self.assertEqual(head.checkpoint, checkpoint)
                self.assertEqual(head.receipt, receipt)
                self.assertEqual(migrated.list_tree_heads(WITNESS_ID), (head,))
            connection = sqlite3.connect(path)
            try:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 2)
                self.assertIn(
                    "checkpoint_json",
                    {row[1] for row in connection.execute("PRAGMA table_info(witness_tree_heads)")},
                )
            finally:
                connection.close()

    def test_v1_migration_fails_closed_when_delivered_checkpoint_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "incomplete-v1.sqlite3"
            checkpoint = make_checkpoint(1)
            receipt = make_receipt(checkpoint, [], [])
            timestamp = NOW.isoformat(timespec="microseconds").replace("+00:00", "Z")
            receipt_json = json.dumps(receipt.to_dict(), sort_keys=True, separators=(",", ":"))
            connection = sqlite3.connect(path)
            try:
                connection.execute(
                    """CREATE TABLE witness_publication_outbox (
                        witness_id TEXT NOT NULL,
                        idempotency_key TEXT NOT NULL,
                        checkpoint_hash TEXT NOT NULL,
                        checkpoint_json TEXT NOT NULL,
                        state TEXT NOT NULL,
                        attempts INTEGER NOT NULL,
                        next_attempt_at TEXT NOT NULL,
                        lease_token TEXT,
                        lease_until TEXT,
                        receipt_json TEXT,
                        error_code TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY(witness_id, idempotency_key),
                        UNIQUE(witness_id, checkpoint_hash)
                    )"""
                )
                connection.execute(
                    """CREATE INDEX witness_outbox_ready_idx
                       ON witness_publication_outbox(witness_id, state, next_attempt_at, created_at)"""
                )
                connection.execute(
                    """CREATE TABLE witness_tree_heads (
                        witness_id TEXT PRIMARY KEY,
                        tree_size INTEGER NOT NULL,
                        root_hash TEXT NOT NULL,
                        receipt_json TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )"""
                )
                connection.execute(
                    "INSERT INTO witness_tree_heads VALUES (?, ?, ?, ?, ?)",
                    (WITNESS_ID, receipt.tree_size, receipt.tree_root_hash, receipt_json, timestamp),
                )
                connection.execute("PRAGMA user_version = 1")
                connection.commit()
            finally:
                connection.close()

            with self.assertRaises(WitnessOutboxSchemaError):
                SQLiteWitnessOutbox(path)
            connection = sqlite3.connect(path)
            try:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
                self.assertNotIn(
                    "checkpoint_json",
                    {row[1] for row in connection.execute("PRAGMA table_info(witness_tree_heads)")},
                )
            finally:
                connection.close()

    def test_two_independent_sqlite_connections_cannot_claim_same_witness_in_parallel(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "multi-connection-lease.sqlite3"
            checkpoint = make_checkpoint(1)
            first = SQLiteWitnessOutbox(path)
            second = SQLiteWitnessOutbox(path)
            try:
                first.enqueue(
                    WITNESS_ID,
                    checkpoint,
                    WitnessPublicationService.idempotency_key(WITNESS_ID, checkpoint),
                    NOW,
                )
                with ThreadPoolExecutor(max_workers=2) as executor:
                    results = list(executor.map(
                        lambda outbox: outbox.claim_next(WITNESS_ID, NOW + timedelta(seconds=1), 30),
                        (first, second),
                    ))
                claimed = [item for item in results if item is not None]
                self.assertEqual(len(claimed), 1)
                self.assertEqual(claimed[0].checkpoint.checkpoint_hash, checkpoint.checkpoint_hash)
            finally:
                first.close()
                second.close()

    def test_checkpoint_chain_gap_fails_before_network_transport(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            invalid_checkpoint = make_checkpoint(2, "f" * 64)
            transport = FakeWitnessTransport([make_receipt(invalid_checkpoint, [], [])])
            with SQLiteWitnessOutbox(Path(directory) / "chain-gap.sqlite3") as outbox:
                service = WitnessPublicationService(outbox, transport, self.trust, self.checkpoint_keyring)
                key = service.enqueue(WITNESS_ID, invalid_checkpoint, created_at=NOW)
                result = service.process_one(WITNESS_ID, now=NOW + timedelta(seconds=1))
                self.assertEqual(result.state, WitnessPublicationState.FAILED)
                self.assertEqual(result.error_code, "CHECKPOINT_CHAIN_CONFLICT")
                self.assertEqual(outbox.get_state(WITNESS_ID, key), "FAILED")
                self.assertEqual(transport.calls, [])

    def test_invalid_constructor_and_closed_outbox_states(self) -> None:
        for path in ("", " "):
            with self.subTest(path=path), self.assertRaises(ValueError):
                SQLiteWitnessOutbox(path)
        for timeout in (0, -1, True, 121):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                SQLiteWitnessOutbox(":memory:", timeout=timeout)
        outbox = SQLiteWitnessOutbox(":memory:")
        outbox.close()
        outbox.close()
        with self.assertRaises(Exception):
            outbox.get_tree_head(WITNESS_ID)


if __name__ == "__main__":
    unittest.main()
