from dataclasses import replace
from datetime import datetime, timezone
import unittest
from unittest.mock import patch

from aletheia.application.ledger import EvidenceLedger
from aletheia.application.ports import AppendDisposition, ClaimConcurrencyConflict, IdempotencyConflict
from aletheia.application.transitions import (
    ClaimAlreadyExists,
    ConcurrentClaimUpdate,
    ClaimIdentityChanged,
    ClaimLifecycle,
    ClaimNotFound,
    InvalidClaimTransition,
)
from aletheia.application.verification_policy import (
    TrustedVerifier,
    VerificationPolicy,
    VerificationRejected,
)
from aletheia.domain.attestation import VerificationAttestation, VerificationResult
from aletheia.domain.evidence import ClaimKind, EvidenceRecord, VerificationStatus
from aletheia.infrastructure.memory import InMemoryEvidenceRepository
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


class ClaimLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repository = InMemoryEvidenceRepository()
        self.ledger = EvidenceLedger(self.repository)
        self.lifecycle = ClaimLifecycle(self.ledger)
        self.record = self.make_record()

    @staticmethod
    def make_record(
        status: VerificationStatus = VerificationStatus.OPEN,
        statement: str = "Every even integer is divisible by two",
        claim_id: str = "integer.even.divisible-by-two",
    ) -> EvidenceRecord:
        return EvidenceRecord(
            claim_id=claim_id,
            statement=statement,
            kind=ClaimKind.THEOREM,
            status=status,
            producer="lifecycle-test",
            occurred_at=datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc),
            assumptions=("integer domain",),
            source_refs=("urn:definition:even",),
        )

    def test_create_claim_records_initial_open_state(self) -> None:
        result = self.lifecycle.create(self.record, "create-1")
        self.assertEqual(result.disposition, AppendDisposition.CREATED)
        self.assertEqual(self.ledger.records()[0].status, VerificationStatus.OPEN)

    def test_create_accepts_initial_blocked_and_conditional_states(self) -> None:
        for status in (VerificationStatus.BLOCKED, VerificationStatus.CONDITIONAL):
            with self.subTest(status=status):
                record = self.make_record(status, claim_id=f"claim-{status.value}")
                self.lifecycle.create(record, f"create-{status.value}")
        self.assertEqual(len(self.ledger.records()), 2)

    def test_create_rejects_elevated_or_refuted_initial_state(self) -> None:
        for status in (
            VerificationStatus.FORMALLY_CHECKED,
            VerificationStatus.INDEPENDENTLY_CHECKED,
            VerificationStatus.REFUTED,
        ):
            with self.subTest(status=status), self.assertRaises(InvalidClaimTransition):
                self.lifecycle.create(self.make_record(status), f"create-{status.value}")

    def test_duplicate_claim_id_requires_a_new_identity(self) -> None:
        self.lifecycle.create(self.record, "create-1")
        with self.assertRaises(ClaimAlreadyExists):
            self.lifecycle.create(self.make_record(statement="Different proposition"), "create-2")

    def test_create_replay_is_idempotent(self) -> None:
        first = self.lifecycle.create(self.record, "create-1")
        replay = self.lifecycle.create(self.record, "create-1")
        self.assertEqual(first.sequence, replay.sequence)
        self.assertEqual(replay.disposition, AppendDisposition.REPLAYED)

    def test_create_retry_with_changed_payload_is_conflict(self) -> None:
        self.lifecycle.create(self.record, "create-1")
        changed = replace(self.record, producer="different-producer")
        with self.assertRaises(IdempotencyConflict):
            self.lifecycle.create(changed, "create-1")

    def test_unknown_claim_cannot_be_transitioned(self) -> None:
        with self.assertRaises(ClaimNotFound):
            self.lifecycle.transition(
                self.make_record(VerificationStatus.CONDITIONAL), "missing-claim"
            )

    def test_open_to_conditional_to_open_is_allowed(self) -> None:
        self.lifecycle.create(self.record, "create-1")
        conditional = self.make_record(VerificationStatus.CONDITIONAL)
        self.lifecycle.transition(conditional, "conditional-1")
        reopened = self.make_record(VerificationStatus.OPEN)
        self.lifecycle.transition(reopened, "reopen-1")
        statuses = [record.status for record in self.ledger.records()]
        self.assertEqual(
            statuses,
            [VerificationStatus.OPEN, VerificationStatus.CONDITIONAL, VerificationStatus.OPEN],
        )

    def test_blocked_claim_must_be_reopened_before_formal_verification(self) -> None:
        blocked = self.make_record(VerificationStatus.BLOCKED)
        self.lifecycle.create(blocked, "create-blocked")
        with self.assertRaises(InvalidClaimTransition):
            self.lifecycle.transition(self.make_record(VerificationStatus.FORMALLY_CHECKED), "formal-too-soon")
        self.lifecycle.transition(self.make_record(VerificationStatus.OPEN), "unblock")

    def test_claim_identity_cannot_change_during_transition(self) -> None:
        self.lifecycle.create(self.record, "create-1")
        changed = self.make_record(VerificationStatus.CONDITIONAL, statement="A different theorem")
        with self.assertRaises(ClaimIdentityChanged):
            self.lifecycle.transition(changed, "changed-claim")

    def test_refuted_state_is_terminal(self) -> None:
        private_key = b"A" * 32
        public_key = Ed25519PrivateKey.from_private_bytes(private_key).public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        build_hash = "3" * 64
        verifier = TrustedVerifier(
            verifier_id="adversarial-test",
            version="1.0.0",
            family="adversarial",
            build_hash=build_hash,
            dependency_ids=("counterexample-engine",),
            public_key=public_key,
        )
        self.ledger = EvidenceLedger(self.repository, VerificationPolicy((verifier,)))
        self.lifecycle = ClaimLifecycle(self.ledger)
        self.lifecycle.create(self.record, "create-1")
        refuted = self.make_record(VerificationStatus.REFUTED)
        attestation = VerificationAttestation.issue(
            claim_hash=refuted.claim_hash,
            input_hash="4" * 64,
            artifact_hash="5" * 64,
            verifier_id=verifier.verifier_id,
            verifier_version=verifier.version,
            verifier_build_hash=verifier.build_hash,
            result=VerificationResult.REFUTED,
            issued_at=datetime(2026, 12, 11, 12, 1, tzinfo=timezone.utc),
            signing_private_key=private_key,
        )
        self.lifecycle.transition(refuted, "refute-1", (attestation,))
        for status in (VerificationStatus.OPEN, VerificationStatus.CONDITIONAL):
            with self.subTest(status=status), self.assertRaises(InvalidClaimTransition):
                self.lifecycle.transition(self.make_record(status), f"after-refuted-{status.value}")

    def test_formal_status_still_requires_signed_verifier_attestation(self) -> None:
        self.lifecycle.create(self.record, "create-1")
        with self.assertRaisesRegex(VerificationRejected, "requires signed attestations"):
            self.lifecycle.transition(
                self.make_record(VerificationStatus.FORMALLY_CHECKED), "unsigned-formal"
            )

    def test_same_status_and_forbidden_regressions_are_rejected(self) -> None:
        private_key = b"F" * 32
        public_key = Ed25519PrivateKey.from_private_bytes(private_key).public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        verifier = TrustedVerifier(
            verifier_id="formal-test",
            version="1.0.0",
            family="formal",
            build_hash="1" * 64,
            dependency_ids=("formal-kernel-test",),
            public_key=public_key,
        )
        self.ledger = EvidenceLedger(self.repository, VerificationPolicy((verifier,)))
        self.lifecycle = ClaimLifecycle(self.ledger)
        self.lifecycle.create(self.record, "create-1")
        with self.assertRaises(InvalidClaimTransition):
            self.lifecycle.transition(self.make_record(VerificationStatus.OPEN), "same-open")
        formal = self.make_record(VerificationStatus.FORMALLY_CHECKED)
        attestation = VerificationAttestation.issue(
            claim_hash=formal.claim_hash,
            input_hash="2" * 64,
            artifact_hash="3" * 64,
            verifier_id=verifier.verifier_id,
            verifier_version=verifier.version,
            verifier_build_hash=verifier.build_hash,
            result=VerificationResult.ACCEPTED,
            issued_at=datetime(2026, 12, 11, 12, 1, tzinfo=timezone.utc),
            signing_private_key=private_key,
        )
        self.lifecycle.transition(formal, "formal", (attestation,))
        with self.assertRaises(InvalidClaimTransition):
            self.lifecycle.transition(self.make_record(VerificationStatus.CONDITIONAL), "regress")

    def test_transition_replay_is_idempotent_and_payload_conflict_is_rejected(self) -> None:
        self.lifecycle.create(self.record, "create-1")
        conditional = self.make_record(VerificationStatus.CONDITIONAL)
        first = self.lifecycle.transition(conditional, "conditional-1")
        replay = self.lifecycle.transition(conditional, "conditional-1")
        self.assertEqual(first.sequence, replay.sequence)
        self.assertEqual(replay.disposition, AppendDisposition.REPLAYED)
        altered = replace(conditional, producer="other-producer")
        with self.assertRaises(IdempotencyConflict):
            self.lifecycle.transition(altered, "conditional-1")

    def test_create_maps_repository_cas_conflict_to_duplicate_claim(self) -> None:
        with patch.object(self.ledger, "append_if_current", side_effect=ClaimConcurrencyConflict("race")):
            with self.assertRaises(ClaimAlreadyExists):
                self.lifecycle.create(self.record, "concurrent-create")

    def test_transition_maps_repository_cas_conflict_to_concurrent_update(self) -> None:
        self.lifecycle.create(self.record, "create-before-race")
        conditional = self.make_record(VerificationStatus.CONDITIONAL)
        with patch.object(self.ledger, "append_if_current", side_effect=ClaimConcurrencyConflict("race")):
            with self.assertRaises(ConcurrentClaimUpdate):
                self.lifecycle.transition(conditional, "concurrent-transition")

    def test_invalid_key_and_record_arguments_are_rejected(self) -> None:
        with self.assertRaisesRegex(TypeError, "EvidenceRecord"):
            self.lifecycle.create(object(), "key")  # type: ignore[arg-type]
        with self.assertRaisesRegex(TypeError, "EvidenceRecord"):
            self.lifecycle.transition(object(), "key")  # type: ignore[arg-type]
        for key in (None, "", "  ", "bad\x00key"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.lifecycle.create(self.record, key)  # type: ignore[arg-type]

    def test_lifecycle_rejects_invalid_ledger_argument(self) -> None:
        with self.assertRaisesRegex(TypeError, "EvidenceLedger"):
            ClaimLifecycle(object())  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
