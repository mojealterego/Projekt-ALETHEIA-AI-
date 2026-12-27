from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from aletheia.domain.transparency import (
    AnchorKey,
    AnchorKeyring,
    AnchorKeyStatus,
    GENESIS_ANCHOR_HASH,
    RootCheckpoint,
)
from aletheia.domain.witness import (
    MERKLE_EMPTY_ROOT,
    WitnessConsistencyProofError,
    WitnessInclusionProofError,
    WitnessReceipt,
    WitnessReceiptError,
    WitnessSignatureError,
    WitnessTrustRegistry,
    UnknownWitness,
    verify_merkle_consistency,
    verify_merkle_inclusion,
)


NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
WITNESS_ID = "witness-primary"
WITNESS_KEY_ID = "witness-key-1"
CHECKPOINT_PRIVATE = bytes(range(1, 33))
WITNESS_PRIVATE = bytes(range(33, 65))


def public_key(private_key: bytes) -> bytes:
    return Ed25519PrivateKey.from_private_bytes(private_key).public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


def hash_bytes(value: bytes) -> bytes:
    return hashlib.sha256(value).digest()


def merkle_hash(entries: list[bytes]) -> bytes:
    if not entries:
        return hash_bytes(b"")
    if len(entries) == 1:
        return hash_bytes(b"\x00" + entries[0])
    split = 1 << ((len(entries) - 1).bit_length() - 1)
    return hash_bytes(b"\x01" + merkle_hash(entries[:split]) + merkle_hash(entries[split:]))


def inclusion_path(entries: list[bytes], index: int) -> tuple[str, ...]:
    if len(entries) == 1:
        return ()
    split = 1 << ((len(entries) - 1).bit_length() - 1)
    if index < split:
        path = inclusion_path(entries[:split], index) + (merkle_hash(entries[split:]).hex(),)
    else:
        path = inclusion_path(entries[split:], index - split) + (merkle_hash(entries[:split]).hex(),)
    return path


def consistency_path(old_size: int, entries: list[bytes], complete: bool = True) -> tuple[str, ...]:
    new_size = len(entries)
    if old_size == 0 or old_size == new_size:
        return ()
    if old_size < 0 or old_size > new_size:
        raise ValueError("invalid consistency proof sizes")
    split = 1 << ((new_size - 1).bit_length() - 1)
    if old_size <= split:
        return consistency_path(old_size, entries[:split], complete) + (merkle_hash(entries[split:]).hex(),)
    return consistency_path(old_size - split, entries[split:], False) + (merkle_hash(entries[:split]).hex(),)


class WitnessReceiptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.witness_keyring = AnchorKeyring([
            AnchorKey(
                WITNESS_KEY_ID,
                public_key(WITNESS_PRIVATE),
                AnchorKeyStatus.ACTIVE,
                NOW - timedelta(days=1),
            )
        ])
        self.trust = WitnessTrustRegistry({WITNESS_ID: self.witness_keyring})
        self.checkpoint = RootCheckpoint.issue(
            anchor_sequence=1,
            ledger_sequence=1,
            ledger_root_hash="a" * 64,
            ledger_head_hash="b" * 64,
            previous_anchor_hash=GENESIS_ANCHOR_HASH,
            key_id="ledger-key",
            issued_at=NOW - timedelta(seconds=1),
            signing_private_key=CHECKPOINT_PRIVATE,
        )

    def make_receipt(
        self,
        *,
        old_size: int = 0,
        tree_size: int = 3,
        leaf_index: int = 2,
        old_entries: list[bytes] | None = None,
        inclusion_override: tuple[str, ...] | None = None,
        consistency_override: tuple[str, ...] | None = None,
    ) -> tuple[WitnessReceipt, bytes]:
        entries = list(old_entries or [])
        if len(entries) != old_size:
            raise ValueError("old_entries length must equal old_size")
        while len(entries) < tree_size:
            entries.append(hashlib.sha256(f"entry-{len(entries)}".encode()).digest())
        entries[leaf_index] = bytes.fromhex(self.checkpoint.checkpoint_hash)
        root = merkle_hash(entries).hex()
        previous_root = merkle_hash(entries[:old_size]).hex() if old_size else MERKLE_EMPTY_ROOT
        inclusion = inclusion_override if inclusion_override is not None else inclusion_path(entries, leaf_index)
        consistency = (
            consistency_override
            if consistency_override is not None
            else consistency_path(old_size, entries)
        )
        receipt = WitnessReceipt.issue(
            witness_id=WITNESS_ID,
            checkpoint_hash=self.checkpoint.checkpoint_hash,
            tree_size=tree_size,
            leaf_index=leaf_index,
            tree_root_hash=root,
            issued_at=NOW,
            key_id=WITNESS_KEY_ID,
            inclusion_path=inclusion,
            previous_tree_size=old_size,
            previous_tree_root_hash=previous_root,
            consistency_path=consistency,
            signing_private_key=WITNESS_PRIVATE,
        )
        return receipt, bytes.fromhex(root)

    def test_inclusion_proofs_cover_every_leaf_in_non_power_of_two_trees(self) -> None:
        for size in range(1, 34):
            entries = [hashlib.sha256(f"{size}:{index}".encode()).digest() for index in range(size)]
            root = merkle_hash(entries).hex()
            for index in range(size):
                with self.subTest(size=size, index=index):
                    self.assertTrue(
                        verify_merkle_inclusion(
                            entries[index],
                            index,
                            size,
                            inclusion_path(entries, index),
                            root,
                        )
                    )

    def test_consistency_proofs_cover_all_prefix_sizes_and_tree_growth(self) -> None:
        for size in range(1, 34):
            entries = [hashlib.sha256(f"tree:{size}:{index}".encode()).digest() for index in range(size)]
            new_root = merkle_hash(entries).hex()
            for old_size in range(size + 1):
                old_root = merkle_hash(entries[:old_size]).hex()
                path = consistency_path(old_size, entries)
                with self.subTest(old_size=old_size, new_size=size):
                    self.assertTrue(
                        verify_merkle_consistency(
                            old_size,
                            size,
                            old_root,
                            new_root,
                            path,
                        )
                    )

    def test_receipt_is_signed_and_binds_the_exact_checkpoint(self) -> None:
        receipt, _ = self.make_receipt()
        parsed = WitnessReceipt.from_dict(receipt.to_dict())
        self.assertEqual(parsed, receipt)
        parsed.verify(self.checkpoint, self.trust)
        self.assertEqual(receipt.to_dict()["format"], "aletheia-witness-receipt")

    def test_growing_tree_receipt_requires_consistency_with_pinned_previous_head(self) -> None:
        old_entries = [
            hashlib.sha256(b"prefix-0").digest(),
            hashlib.sha256(b"prefix-1").digest(),
            hashlib.sha256(b"prefix-2").digest(),
        ]
        receipt, _ = self.make_receipt(
            old_size=3,
            tree_size=7,
            leaf_index=6,
            old_entries=old_entries,
        )
        old_root = merkle_hash(old_entries).hex()
        receipt.verify(
            self.checkpoint,
            self.trust,
            known_tree_size=3,
            known_tree_root_hash=old_root,
        )

    def test_exact_receipt_retry_is_idempotent_against_current_tree_head(self) -> None:
        receipt, root = self.make_receipt()
        receipt.verify(
            self.checkpoint,
            self.trust,
            known_tree_size=receipt.tree_size,
            known_tree_root_hash=root.hex(),
        )

    def test_receipt_without_known_tree_head_must_start_at_empty_tree(self) -> None:
        old_entries = [hashlib.sha256(b"old").digest()]
        receipt, _ = self.make_receipt(
            old_size=1,
            tree_size=3,
            leaf_index=2,
            old_entries=old_entries,
        )
        with self.assertRaises(WitnessConsistencyProofError):
            receipt.verify(self.checkpoint, self.trust)

    def test_pinned_tree_size_must_match_the_receipt_previous_head(self) -> None:
        receipt, _ = self.make_receipt()
        with self.assertRaisesRegex(WitnessConsistencyProofError, "pinned tree size"):
            receipt.verify(
                self.checkpoint,
                self.trust,
                known_tree_size=1,
                known_tree_root_hash=MERKLE_EMPTY_ROOT,
            )

    def test_receipt_rejects_tree_rollback_or_same_size_root_change(self) -> None:
        receipt, _ = self.make_receipt()
        with self.assertRaisesRegex(WitnessConsistencyProofError, "moved backwards"):
            receipt.verify(
                self.checkpoint,
                self.trust,
                known_tree_size=receipt.tree_size + 1,
                known_tree_root_hash="c" * 64,
            )
        with self.assertRaisesRegex(WitnessConsistencyProofError, "different root"):
            receipt.verify(
                self.checkpoint,
                self.trust,
                known_tree_size=receipt.tree_size,
                known_tree_root_hash="c" * 64,
            )

    def test_tampered_inclusion_path_is_rejected_even_with_valid_witness_signature(self) -> None:
        invalid_path = ("f" * 64,)
        receipt, _ = self.make_receipt(inclusion_override=invalid_path)
        with self.assertRaises(WitnessInclusionProofError):
            receipt.verify(self.checkpoint, self.trust)

    def test_tampered_consistency_path_is_rejected_even_with_valid_signature(self) -> None:
        old_entries = [
            hashlib.sha256(b"old-0").digest(),
            hashlib.sha256(b"old-1").digest(),
            hashlib.sha256(b"old-2").digest(),
        ]
        receipt, _ = self.make_receipt(
            old_size=3,
            tree_size=7,
            leaf_index=6,
            old_entries=old_entries,
            consistency_override=("f" * 64,),
        )
        with self.assertRaises(WitnessConsistencyProofError):
            receipt.verify(
                self.checkpoint,
                self.trust,
                known_tree_size=3,
                known_tree_root_hash=merkle_hash(old_entries).hex(),
            )

    def test_wrong_checkpoint_and_unknown_witness_are_rejected(self) -> None:
        receipt, _ = self.make_receipt()
        wrong_checkpoint = replace(self.checkpoint, ledger_root_hash="c" * 64)
        with self.assertRaises(WitnessInclusionProofError):
            receipt.verify(wrong_checkpoint, self.trust)
        with self.assertRaises(UnknownWitness):
            receipt.verify(self.checkpoint, WitnessTrustRegistry({}))

    def test_bad_signature_and_revoked_witness_key_fail_closed(self) -> None:
        receipt, _ = self.make_receipt()
        with self.assertRaises(WitnessSignatureError):
            replace(receipt, signature="0" * 128).verify(self.checkpoint, self.trust)
        self.witness_keyring.revoke(WITNESS_KEY_ID, NOW + timedelta(seconds=1))
        with self.assertRaises(WitnessSignatureError):
            receipt.verify(self.checkpoint, self.trust)

    def test_receipt_parser_rejects_extra_fields_bad_version_and_bad_paths(self) -> None:
        payload = self.make_receipt()[0].to_dict()
        with self.assertRaisesRegex(ValueError, "unexpected schema"):
            WitnessReceipt.from_dict({**payload, "extra": True})
        with self.assertRaisesRegex(ValueError, "version"):
            WitnessReceipt.from_dict({**payload, "version": True})
        with self.assertRaisesRegex(ValueError, "signature algorithm"):
            WitnessReceipt.from_dict({**payload, "signature_algorithm": "RSA"})
        with self.assertRaisesRegex(ValueError, "arrays"):
            WitnessReceipt.from_dict({**payload, "inclusion_path": None})

    def test_receipt_parser_rejects_invalid_timestamp_and_format(self) -> None:
        payload = self.make_receipt()[0].to_dict()
        with self.assertRaisesRegex(ValueError, "format"):
            WitnessReceipt.from_dict({**payload, "format": "wrong"})
        with self.assertRaisesRegex(ValueError, "UTC timestamp"):
            WitnessReceipt.from_dict({**payload, "issued_at": "2026-12-27T12:00:00+01:00"})
        with self.assertRaisesRegex(ValueError, "invalid"):
            WitnessReceipt.from_dict({**payload, "issued_at": "bad-dateZ"})

    def test_registry_rejects_non_mapping_and_non_keyring_entries(self) -> None:
        with self.assertRaises(TypeError):
            WitnessTrustRegistry([])  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            WitnessTrustRegistry({WITNESS_ID: object()})  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            WitnessTrustRegistry({" witness ": self.witness_keyring, "witness": self.witness_keyring})

    def test_verifier_argument_and_known_tree_head_pair_validation(self) -> None:
        receipt, _ = self.make_receipt()
        with self.assertRaises(TypeError):
            receipt.verify(object(), self.trust)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            receipt.verify(self.checkpoint, object())  # type: ignore[arg-type]
        with self.assertRaisesRegex(ValueError, "provided together"):
            receipt.verify(self.checkpoint, self.trust, known_tree_size=0)
        with self.assertRaisesRegex(ValueError, "supported range"):
            receipt.verify(
                self.checkpoint,
                self.trust,
                known_tree_size=True,
                known_tree_root_hash=MERKLE_EMPTY_ROOT,
            )

    def test_merkle_helpers_reject_invalid_types_ranges_and_proof_lengths(self) -> None:
        with self.assertRaises(TypeError):
            verify_merkle_inclusion("not-bytes", 0, 1, (), "a" * 64)  # type: ignore[arg-type]
        for size in (0, True, 1 << 64):
            with self.subTest(size=size), self.assertRaises(ValueError):
                verify_merkle_inclusion(b"leaf", 0, size, (), "a" * 64)
        for index in (-1, True, 1):
            with self.subTest(index=index), self.assertRaises(ValueError):
                verify_merkle_inclusion(b"leaf", index, 1, (), "a" * 64)
        with self.assertRaises(ValueError):
            verify_merkle_inclusion(b"leaf", 0, 1, [], "a" * 64)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            verify_merkle_inclusion(b"leaf", 0, 1, ("a" * 64,) * 65, "a" * 64)
        with self.assertRaises(ValueError):
            verify_merkle_inclusion(b"leaf", 0, 1, (), "bad")
        with self.assertRaises(ValueError):
            verify_merkle_consistency(-1, 1, "a" * 64, "b" * 64, ())
        with self.assertRaises(ValueError):
            verify_merkle_consistency(0, 1, "a" * 64, "b" * 64, ())
        self.assertFalse(verify_merkle_consistency(2, 1, "a" * 64, "b" * 64, ()))
        self.assertFalse(verify_merkle_consistency(0, 2, MERKLE_EMPTY_ROOT, "b" * 64, ("a" * 64,)))
        self.assertFalse(verify_merkle_consistency(1, 2, "a" * 64, "b" * 64, ()))
        with self.assertRaises(ValueError):
            verify_merkle_consistency(1, 2, "a" * 64, "b" * 64, [])
        with self.assertRaises(ValueError):
            verify_merkle_consistency(1, 2, "a" * 64, "b" * 64, ("a" * 64,) * 65)

    def test_invalid_key_or_receipt_time_is_rejected(self) -> None:
        receipt, _ = self.make_receipt()
        later_ring = AnchorKeyring([
            AnchorKey(
                WITNESS_KEY_ID,
                public_key(WITNESS_PRIVATE),
                AnchorKeyStatus.ACTIVE,
                NOW + timedelta(days=1),
            )
        ])
        with self.assertRaises(WitnessSignatureError):
            receipt.verify(self.checkpoint, WitnessTrustRegistry({WITNESS_ID: later_ring}))
        early = WitnessReceipt.issue(
            witness_id=WITNESS_ID,
            checkpoint_hash=self.checkpoint.checkpoint_hash,
            tree_size=1,
            leaf_index=0,
            tree_root_hash=hashlib.sha256(b"\x00" + bytes.fromhex(self.checkpoint.checkpoint_hash)).hexdigest(),
            issued_at=self.checkpoint.issued_at - timedelta(seconds=1),
            key_id=WITNESS_KEY_ID,
            inclusion_path=(),
            previous_tree_size=0,
            previous_tree_root_hash=MERKLE_EMPTY_ROOT,
            consistency_path=(),
            signing_private_key=WITNESS_PRIVATE,
        )
        with self.assertRaisesRegex(WitnessReceiptError, "predates"):
            early.verify(self.checkpoint, self.trust)


if __name__ == "__main__":
    unittest.main()
