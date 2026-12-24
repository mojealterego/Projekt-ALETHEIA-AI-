from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest
from concurrent.futures import ThreadPoolExecutor

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from aletheia.application.transparency import (
    AnchorAppendDisposition,
    TransparencyAnchoringService,
)
from aletheia.domain.transparency import (
    ANCHOR_FORMAT,
    AnchorKey,
    AnchorKeyLifecycleError,
    AnchorKeyring,
    AnchorKeyStatus,
    GENESIS_ANCHOR_HASH,
    RevokedAnchorKey,
    RootCheckpoint,
    UnknownAnchorKey,
    verify_root_chain,
)
from aletheia.infrastructure.transparency import (
    AnchorChainConflict,
    AnchorLedgerRegression,
    AnchorReplayConflict,
    AnchorSequenceGap,
    InMemoryAnchorRepository,
    InvalidRootCheckpointSignature,
)


BASE_TIME = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
ROOT_A = "a" * 64
HEAD_A = "b" * 64
ROOT_B = "c" * 64
HEAD_B = "d" * 64


def key_material(seed: int) -> tuple[bytes, bytes]:
    private = bytes((seed + index) % 256 for index in range(32))
    public = Ed25519PrivateKey.from_private_bytes(private).public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return private, public


class TransparencyAnchorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.private_1, self.public_1 = key_material(10)
        self.private_2, self.public_2 = key_material(70)
        self.keyring = AnchorKeyring(
            [AnchorKey("root-key-1", self.public_1, AnchorKeyStatus.ACTIVE, BASE_TIME)]
        )
        self.repository = InMemoryAnchorRepository(self.keyring)
        self.service = TransparencyAnchoringService(self.repository)

    def publish_first(self) -> RootCheckpoint:
        return self.service.publish(
            ledger_sequence=1,
            ledger_root_hash=ROOT_A,
            ledger_head_hash=HEAD_A,
            key_id="root-key-1",
            issued_at=BASE_TIME + timedelta(seconds=1),
            signing_private_key=self.private_1,
        ).checkpoint

    def test_signed_checkpoint_round_trip_and_domain_separated_hash(self) -> None:
        checkpoint = self.publish_first()
        restored = RootCheckpoint.from_dict(checkpoint.to_dict())
        self.assertEqual(restored, checkpoint)
        self.assertEqual(restored.checkpoint_hash, checkpoint.checkpoint_hash)
        self.assertTrue(restored.verify(self.keyring))
        self.assertEqual(checkpoint.to_dict()["format"], ANCHOR_FORMAT)
        self.assertNotEqual(checkpoint.checkpoint_hash, checkpoint.ledger_root_hash)

    def test_tampered_checkpoint_payload_fails_signature_verification(self) -> None:
        checkpoint = self.publish_first()
        changed = replace(checkpoint, ledger_root_hash=ROOT_B)
        self.assertFalse(changed.verify(self.keyring))
        with self.assertRaises(InvalidRootCheckpointSignature):
            self.repository.append(changed)

    def test_checkpoint_rejects_invalid_sequence_hash_key_and_signature(self) -> None:
        common = {
            "ledger_sequence": 0,
            "ledger_root_hash": ROOT_A,
            "ledger_head_hash": HEAD_A,
            "previous_anchor_hash": GENESIS_ANCHOR_HASH,
            "key_id": "root-key-1",
            "issued_at": BASE_TIME,
            "signing_private_key": self.private_1,
        }
        with self.assertRaisesRegex(ValueError, "anchor_sequence"):
            RootCheckpoint.issue(anchor_sequence=0, **common)
        with self.assertRaisesRegex(ValueError, "ledger_root_hash"):
            RootCheckpoint.issue(anchor_sequence=1, **{**common, "ledger_root_hash": "BAD"})
        with self.assertRaisesRegex(ValueError, "private key"):
            RootCheckpoint.issue(anchor_sequence=1, **{**common, "signing_private_key": b"short"})
        checkpoint = self.publish_first()
        with self.assertRaisesRegex(ValueError, "signature"):
            replace(checkpoint, signature="bad")

    def test_checkpoint_parser_rejects_unexpected_format_and_fields(self) -> None:
        payload = self.publish_first().to_dict()
        with self.assertRaisesRegex(ValueError, "unexpected schema"):
            RootCheckpoint.from_dict({**payload, "extra": True})
        with self.assertRaisesRegex(ValueError, "format or version"):
            RootCheckpoint.from_dict({**payload, "version": True})
        with self.assertRaisesRegex(ValueError, "signature algorithm"):
            RootCheckpoint.from_dict({**payload, "signature_algorithm": "RSA"})
        with self.assertRaisesRegex(ValueError, "UTC timestamp"):
            RootCheckpoint.from_dict({**payload, "issued_at": "2026-12-13T10:00:00+01:00"})
        with self.assertRaisesRegex(ValueError, "invalid"):
            RootCheckpoint.from_dict({**payload, "issued_at": "not-a-dateZ"})

    def test_unknown_signing_key_is_rejected(self) -> None:
        checkpoint = RootCheckpoint.issue(
            anchor_sequence=1,
            ledger_sequence=1,
            ledger_root_hash=ROOT_A,
            ledger_head_hash=HEAD_A,
            previous_anchor_hash=GENESIS_ANCHOR_HASH,
            key_id="unknown",
            issued_at=BASE_TIME + timedelta(seconds=1),
            signing_private_key=self.private_1,
        )
        with self.assertRaises(UnknownAnchorKey):
            checkpoint.verify(self.keyring)

    def test_anchor_chain_is_contiguous_and_idempotent_retry_replays(self) -> None:
        first = self.publish_first()
        replay = self.service.append_existing(first)
        self.assertEqual(replay.disposition, AnchorAppendDisposition.REPLAYED)
        second = self.service.publish(
            ledger_sequence=2,
            ledger_root_hash=ROOT_B,
            ledger_head_hash=HEAD_B,
            key_id="root-key-1",
            issued_at=BASE_TIME + timedelta(seconds=2),
            signing_private_key=self.private_1,
        ).checkpoint
        self.assertEqual(second.anchor_sequence, 2)
        self.assertEqual(second.previous_anchor_hash, first.checkpoint_hash)
        self.assertEqual(self.repository.get(2), second)
        self.assertEqual(verify_root_chain(self.repository.list_checkpoints(), self.keyring), second.checkpoint_hash)
        self.assertEqual(self.repository.verify_all(), second.checkpoint_hash)

    def test_conflicting_replay_sequence_gap_and_ledger_regression_are_rejected(self) -> None:
        first = self.publish_first()
        different = RootCheckpoint.issue(
            anchor_sequence=1,
            ledger_sequence=1,
            ledger_root_hash=ROOT_B,
            ledger_head_hash=HEAD_B,
            previous_anchor_hash=GENESIS_ANCHOR_HASH,
            key_id="root-key-1",
            issued_at=BASE_TIME + timedelta(seconds=2),
            signing_private_key=self.private_1,
        )
        with self.assertRaises(AnchorReplayConflict):
            self.repository.append(different)
        gap = RootCheckpoint.issue(
            anchor_sequence=3,
            ledger_sequence=3,
            ledger_root_hash=ROOT_B,
            ledger_head_hash=HEAD_B,
            previous_anchor_hash=first.checkpoint_hash,
            key_id="root-key-1",
            issued_at=BASE_TIME + timedelta(seconds=3),
            signing_private_key=self.private_1,
        )
        with self.assertRaises(AnchorSequenceGap):
            self.repository.append(gap)
        regressed = RootCheckpoint.issue(
            anchor_sequence=2,
            ledger_sequence=0,
            ledger_root_hash=ROOT_B,
            ledger_head_hash=HEAD_B,
            previous_anchor_hash=first.checkpoint_hash,
            key_id="root-key-1",
            issued_at=BASE_TIME + timedelta(seconds=3),
            signing_private_key=self.private_1,
        )
        with self.assertRaises(AnchorLedgerRegression):
            self.repository.append(regressed)

    def test_previous_anchor_mismatch_and_non_increasing_time_are_rejected(self) -> None:
        first = self.publish_first()
        wrong_previous = RootCheckpoint.issue(
            anchor_sequence=2,
            ledger_sequence=2,
            ledger_root_hash=ROOT_B,
            ledger_head_hash=HEAD_B,
            previous_anchor_hash=GENESIS_ANCHOR_HASH,
            key_id="root-key-1",
            issued_at=BASE_TIME + timedelta(seconds=2),
            signing_private_key=self.private_1,
        )
        with self.assertRaises(AnchorChainConflict):
            self.repository.append(wrong_previous)
        same_time = RootCheckpoint.issue(
            anchor_sequence=2,
            ledger_sequence=2,
            ledger_root_hash=ROOT_B,
            ledger_head_hash=HEAD_B,
            previous_anchor_hash=first.checkpoint_hash,
            key_id="root-key-1",
            issued_at=first.issued_at,
            signing_private_key=self.private_1,
        )
        with self.assertRaisesRegex(AnchorChainConflict, "timestamp"):
            self.repository.append(same_time)

    def test_key_rotation_keeps_retired_key_for_historical_checkpoints(self) -> None:
        first = self.publish_first()
        rotate_at = BASE_TIME + timedelta(seconds=2)
        self.keyring.rotate("root-key-2", self.public_2, rotate_at)
        second = self.service.publish(
            ledger_sequence=2,
            ledger_root_hash=ROOT_B,
            ledger_head_hash=HEAD_B,
            key_id="root-key-2",
            issued_at=BASE_TIME + timedelta(seconds=3),
            signing_private_key=self.private_2,
        ).checkpoint
        self.assertEqual(self.keyring.get("root-key-1").status, AnchorKeyStatus.RETIRED)
        self.assertEqual(self.keyring.get("root-key-2").status, AnchorKeyStatus.ACTIVE)
        self.assertTrue(first.verify(self.keyring))
        self.assertTrue(second.verify(self.keyring))
        self.assertEqual(verify_root_chain((first, second), self.keyring), second.checkpoint_hash)

    def test_key_rotation_rejects_checkpoint_after_retirement(self) -> None:
        self.publish_first()
        rotate_at = BASE_TIME + timedelta(seconds=2)
        self.keyring.rotate("root-key-2", self.public_2, rotate_at)
        post_retirement = RootCheckpoint.issue(
            anchor_sequence=2,
            ledger_sequence=2,
            ledger_root_hash=ROOT_B,
            ledger_head_hash=HEAD_B,
            previous_anchor_hash=self.repository.latest().checkpoint_hash,
            key_id="root-key-1",
            issued_at=BASE_TIME + timedelta(seconds=3),
            signing_private_key=self.private_1,
        )
        with self.assertRaises(AnchorKeyLifecycleError):
            post_retirement.verify(self.keyring)

    def test_revoked_key_and_duplicate_lifecycle_transitions_fail_closed(self) -> None:
        self.publish_first()
        self.keyring.rotate("root-key-2", self.public_2, BASE_TIME + timedelta(seconds=2))
        self.keyring.revoke("root-key-1", BASE_TIME + timedelta(seconds=3))
        with self.assertRaises(RevokedAnchorKey):
            self.repository.latest().verify(self.keyring)
        with self.assertRaises(AnchorKeyLifecycleError):
            self.keyring.revoke("root-key-1", BASE_TIME + timedelta(seconds=4))
        with self.assertRaises(AnchorKeyLifecycleError):
            self.keyring.rotate("root-key-3", self.public_1, BASE_TIME + timedelta(seconds=2))

    def test_keyring_rejects_duplicate_ids_and_multiple_active_keys(self) -> None:
        with self.assertRaises(AnchorKeyLifecycleError):
            AnchorKeyring([
                AnchorKey("one", self.public_1, AnchorKeyStatus.ACTIVE, BASE_TIME),
                AnchorKey("two", self.public_2, AnchorKeyStatus.ACTIVE, BASE_TIME),
            ])
        with self.assertRaises(ValueError):
            self.keyring.add(AnchorKey("root-key-1", self.public_1, AnchorKeyStatus.RETIRED, BASE_TIME, retired_at=BASE_TIME))
        with self.assertRaises(AnchorKeyLifecycleError):
            AnchorKeyring().active_key_id()
        retired_only = AnchorKeyring([
            AnchorKey("retired-only", self.public_1, AnchorKeyStatus.RETIRED,
                      BASE_TIME, retired_at=BASE_TIME + timedelta(seconds=1))
        ])
        with self.assertRaises(AnchorKeyLifecycleError):
            retired_only.active_key_id()

    def test_in_memory_repository_rejects_invalid_inputs_and_concurrent_duplicate_append(self) -> None:
        with self.assertRaises(TypeError):
            InMemoryAnchorRepository(object())  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            self.repository.append(object())  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            self.repository.get(0)
        checkpoint = self.publish_first()
        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(lambda _: self.repository.append(checkpoint), range(8)))
        self.assertEqual(results.count(AnchorAppendDisposition.REPLAYED), 8)
        self.assertEqual(len(self.repository.list_checkpoints()), 1)

    def test_service_rejects_repository_without_required_port(self) -> None:
        with self.assertRaisesRegex(TypeError, "repository"):
            TransparencyAnchoringService(object())  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()

class TransparencyValidationEdgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.private_1, self.public_1 = key_material(10)
        self.private_2, self.public_2 = key_material(70)

    def make_keyring(self) -> AnchorKeyring:
        return AnchorKeyring([
            AnchorKey("key-one", self.public_1, AnchorKeyStatus.ACTIVE, BASE_TIME)
        ])

    def checkpoint(
        self,
        key_id: str = "key-one",
        issued_at: datetime = BASE_TIME + timedelta(seconds=1),
        private_key: bytes | None = None,
        sequence: int = 1,
        ledger_sequence: int = 1,
        previous_hash: str = GENESIS_ANCHOR_HASH,
    ) -> RootCheckpoint:
        return RootCheckpoint.issue(
            anchor_sequence=sequence,
            ledger_sequence=ledger_sequence,
            ledger_root_hash=ROOT_A,
            ledger_head_hash=HEAD_A,
            previous_anchor_hash=previous_hash,
            key_id=key_id,
            issued_at=issued_at,
            signing_private_key=private_key or self.private_1,
        )

    def test_key_and_timestamp_validation_rejects_all_invalid_shapes(self) -> None:
        for candidate in (None, "", "  ", "bad\x00key"):
            with self.subTest(key_id=candidate), self.assertRaises(ValueError):
                AnchorKey(candidate, self.public_1, AnchorKeyStatus.ACTIVE, BASE_TIME)
        for public_key in (None, b"short"):
            with self.subTest(public_key=public_key), self.assertRaises(ValueError):
                AnchorKey("key", public_key, AnchorKeyStatus.ACTIVE, BASE_TIME)
        for status in ("invalid", None):
            with self.subTest(status=status), self.assertRaises(ValueError):
                AnchorKey("key", self.public_1, status, BASE_TIME)
        for timestamp in (None, "2026-12-13T10:00:00Z", datetime(2026, 12, 13)):
            with self.subTest(timestamp=timestamp), self.assertRaises(ValueError):
                AnchorKey("key", self.public_1, AnchorKeyStatus.ACTIVE, timestamp)

    def test_key_lifecycle_timestamp_and_state_invariants(self) -> None:
        after = BASE_TIME + timedelta(seconds=2)
        before = BASE_TIME - timedelta(seconds=1)
        invalid = (
            (AnchorKeyStatus.ACTIVE, before, None),
            (AnchorKeyStatus.ACTIVE, None, after),
            (AnchorKeyStatus.RETIRED, None, None),
            (AnchorKeyStatus.RETIRED, after, after),
            (AnchorKeyStatus.REVOKED, None, None),
        )
        for status, retired_at, revoked_at in invalid:
            with self.subTest(status=status, retired_at=retired_at, revoked_at=revoked_at), self.assertRaises(ValueError):
                AnchorKey("key", self.public_1, status, BASE_TIME, retired_at, revoked_at)
        with self.assertRaisesRegex(ValueError, "retired_at cannot precede"):
            AnchorKey("key", self.public_1, AnchorKeyStatus.RETIRED, BASE_TIME, retired_at=before)
        with self.assertRaisesRegex(ValueError, "revoked_at cannot precede activated"):
            AnchorKey("key", self.public_1, AnchorKeyStatus.REVOKED, BASE_TIME, revoked_at=before)
        with self.assertRaisesRegex(ValueError, "revoked_at cannot precede retired"):
            AnchorKey(
                "key", self.public_1, AnchorKeyStatus.REVOKED, BASE_TIME,
                retired_at=after, revoked_at=BASE_TIME + timedelta(seconds=1),
            )

    def test_keyring_add_rotate_revoke_and_lookup_error_paths(self) -> None:
        keyring = self.make_keyring()
        self.assertEqual(keyring.active_key_id(), "key-one")
        with self.assertRaises(TypeError):
            keyring.add(object())  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            keyring.rotate("key-one", self.public_2, BASE_TIME + timedelta(seconds=2))
        with self.assertRaises(AnchorKeyLifecycleError):
            AnchorKeyring().rotate("key-two", self.public_2, BASE_TIME)
        with self.assertRaises(AnchorKeyLifecycleError):
            keyring.rotate("key-two", self.public_2, BASE_TIME)
        with self.assertRaises(UnknownAnchorKey):
            keyring.get("missing")
        with self.assertRaises(UnknownAnchorKey):
            keyring.revoke("missing", BASE_TIME)
        with self.assertRaises(AnchorKeyLifecycleError):
            keyring.revoke("key-one", BASE_TIME - timedelta(seconds=1))
        keyring.rotate("key-two", self.public_2, BASE_TIME + timedelta(seconds=2))
        with self.assertRaises(AnchorKeyLifecycleError):
            keyring.revoke("key-one", BASE_TIME + timedelta(seconds=1))
        with self.assertRaises(AnchorKeyLifecycleError):
            keyring.verification_key("key-one", BASE_TIME - timedelta(seconds=1))
        with self.assertRaises(AnchorKeyLifecycleError):
            keyring.verification_key("key-one", BASE_TIME + timedelta(seconds=3))
        with self.assertRaises(UnknownAnchorKey):
            keyring.verification_key("missing", BASE_TIME)

    def test_recovery_key_restores_signing_after_active_key_revocation(self) -> None:
        keyring = self.make_keyring()
        revoked_at = BASE_TIME + timedelta(seconds=2)
        keyring.revoke("key-one", revoked_at)
        with self.assertRaises(AnchorKeyLifecycleError):
            keyring.activate_recovery_key(
                "recovery-key",
                self.public_2,
                BASE_TIME + timedelta(seconds=1),
            )
        keyring.activate_recovery_key(
            "recovery-key",
            self.public_2,
            BASE_TIME + timedelta(seconds=3),
        )
        self.assertEqual(keyring.active_key_id(), "recovery-key")
        checkpoint = RootCheckpoint.issue(
            anchor_sequence=1,
            ledger_sequence=1,
            ledger_root_hash=ROOT_B,
            ledger_head_hash=HEAD_B,
            previous_anchor_hash=GENESIS_ANCHOR_HASH,
            key_id="recovery-key",
            issued_at=BASE_TIME + timedelta(seconds=4),
            signing_private_key=self.private_2,
        )
        self.assertTrue(checkpoint.verify(keyring))

    def test_recovery_key_cannot_be_activated_while_an_active_key_exists(self) -> None:
        keyring = self.make_keyring()
        with self.assertRaises(AnchorKeyLifecycleError):
            keyring.activate_recovery_key(
                "recovery-key",
                self.public_2,
                BASE_TIME + timedelta(seconds=1),
            )

    def test_root_checkpoint_type_validation_and_signature_rejection(self) -> None:
        valid = self.checkpoint()
        with self.assertRaises(TypeError):
            valid.verify(object())  # type: ignore[arg-type]
        self.assertFalse(replace(valid, signature="0" * 128).verify(self.make_keyring()))
        with self.assertRaisesRegex(ValueError, "non-negative integer"):
            replace(valid, ledger_sequence=True)
        with self.assertRaisesRegex(TypeError, "checkpoints must contain"):
            verify_root_chain((object(),), self.make_keyring())  # type: ignore[arg-type]

    def test_root_chain_directly_rejects_sequence_link_time_and_signature(self) -> None:
        ring = self.make_keyring()
        first = self.checkpoint()
        second = self.checkpoint(
            sequence=2,
            ledger_sequence=2,
            issued_at=BASE_TIME + timedelta(seconds=2),
            previous_hash=first.checkpoint_hash,
        )
        self.assertEqual(verify_root_chain((), ring), GENESIS_ANCHOR_HASH)
        for chain, error in (
            ((second,), "sequence is not contiguous"),
            ((first, replace(second, previous_anchor_hash=GENESIS_ANCHOR_HASH)), "previous hash mismatch"),
            ((first, replace(second, issued_at=first.issued_at)), "timestamps must increase"),
            ((first, replace(second, ledger_sequence=0)), "ledger sequence moved backwards"),
            ((first, replace(second, signature="0" * 128)), "signature is invalid"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                verify_root_chain(chain, ring)

    def test_checkpoint_parser_and_keyring_reject_non_string_inputs(self) -> None:
        with self.assertRaisesRegex(ValueError, "unexpected schema"):
            RootCheckpoint.from_dict(None)  # type: ignore[arg-type]
        ring = self.make_keyring()
        for key_id, timestamp in ((None, BASE_TIME), ("key-one", "invalid")):
            with self.subTest(key_id=key_id, timestamp=timestamp), self.assertRaises(ValueError):
                ring.verification_key(key_id, timestamp)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            ring.revoke(None, BASE_TIME)  # type: ignore[arg-type]

    def test_anchor_service_rejects_invalid_retry_object(self) -> None:
        repository = InMemoryAnchorRepository(self.make_keyring())
        service = TransparencyAnchoringService(repository)
        with self.assertRaisesRegex(TypeError, "RootCheckpoint"):
            service.append_existing(object())  # type: ignore[arg-type]

    def test_repository_returns_none_for_unknown_sequence_and_verifies_empty_log(self) -> None:
        repository = InMemoryAnchorRepository(self.make_keyring())
        self.assertIsNone(repository.latest())
        self.assertIsNone(repository.get(10))
        self.assertEqual(repository.verify_all(), GENESIS_ANCHOR_HASH)
