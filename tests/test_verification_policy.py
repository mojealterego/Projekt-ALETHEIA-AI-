from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from aletheia.application.ledger import EvidenceLedger
from aletheia.application.ports import AppendDisposition
from aletheia.application.verification_policy import (
    TrustedVerifier,
    VerificationPolicy,
    VerificationRejected,
)
from aletheia.domain.attestation import VerificationAttestation, VerificationResult
from aletheia.domain.evidence import ClaimKind, EvidenceRecord, VerificationStatus
from aletheia.infrastructure.memory import InMemoryEvidenceRepository
from aletheia.infrastructure.sqlite import SQLiteEvidenceRepository


FORMAL_PRIVATE = b"F" * 32
SECOND_PRIVATE = b"S" * 32
ADVERSARIAL_PRIVATE = b"A" * 32


def public_key(private_key: bytes) -> bytes:
    return Ed25519PrivateKey.from_private_bytes(private_key).public_key().public_bytes(
        Encoding.Raw, PublicFormat.Raw
    )


FORMAL_PUBLIC = public_key(FORMAL_PRIVATE)
SECOND_PUBLIC = public_key(SECOND_PRIVATE)
ADVERSARIAL_PUBLIC = public_key(ADVERSARIAL_PRIVATE)
BUILD_FORMAL = "1" * 64
BUILD_SECOND = "2" * 64
BUILD_ADVERSARIAL = "3" * 64
INPUT_HASH = "4" * 64
ARTIFACT_HASH = "5" * 64


class VerificationPolicyTests(unittest.TestCase):
    @staticmethod
    def make_record(
        status: VerificationStatus = VerificationStatus.FORMALLY_CHECKED,
        metadata_json: str = "{}",
    ) -> EvidenceRecord:
        return EvidenceRecord(
            claim_id="verification.claim.1",
            statement="Every even integer is divisible by two",
            kind=ClaimKind.THEOREM,
            status=status,
            producer="test-producer",
            occurred_at=datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc),
            assumptions=("integer domain",),
            source_refs=("urn:source:definition-even",),
            metadata_json=metadata_json,
        )

    @staticmethod
    def formal_verifier(
        *, family: str = "formal", build_hash: str = BUILD_FORMAL,
        dependencies: tuple[str, ...] = ("lean-kernel", "lean-stdlib"),
        verifier_public_key: bytes = FORMAL_PUBLIC,
    ) -> TrustedVerifier:
        return TrustedVerifier(
            verifier_id="lean-main", version="1.2.0", family=family,
            build_hash=build_hash, dependency_ids=dependencies, public_key=verifier_public_key,
        )

    @staticmethod
    def second_verifier(
        *, family: str = "rocq-formal", build_hash: str = BUILD_SECOND,
        dependencies: tuple[str, ...] = ("rocq-kernel", "rocq-stdlib"),
        verifier_public_key: bytes = SECOND_PUBLIC,
    ) -> TrustedVerifier:
        return TrustedVerifier(
            verifier_id="rocq-independent", version="9.1.0", family=family,
            build_hash=build_hash, dependency_ids=dependencies, public_key=verifier_public_key,
        )

    @staticmethod
    def adversarial_verifier() -> TrustedVerifier:
        return TrustedVerifier(
            verifier_id="counterexample-search", version="2.0.0", family="adversarial",
            build_hash=BUILD_ADVERSARIAL, dependency_ids=("search-core", "constraint-solver"),
            public_key=ADVERSARIAL_PUBLIC,
        )

    def make_attestation(
        self,
        record: EvidenceRecord,
        verifier: TrustedVerifier | None = None,
        *,
        result: VerificationResult = VerificationResult.ACCEPTED,
        claim_hash: str | None = None,
        signing_private_key: bytes | None = None,
        version: str | None = None,
        build_hash: str | None = None,
    ) -> VerificationAttestation:
        trusted = verifier or self.formal_verifier()
        private_key = signing_private_key or {
            FORMAL_PUBLIC: FORMAL_PRIVATE,
            SECOND_PUBLIC: SECOND_PRIVATE,
            ADVERSARIAL_PUBLIC: ADVERSARIAL_PRIVATE,
        }[trusted.public_key]
        return VerificationAttestation.issue(
            claim_hash=claim_hash or record.claim_hash, input_hash=INPUT_HASH,
            artifact_hash=ARTIFACT_HASH, verifier_id=trusted.verifier_id,
            verifier_version=version or trusted.version,
            verifier_build_hash=build_hash or trusted.build_hash, result=result,
            issued_at=datetime(2026, 12, 11, 12, 1, tzinfo=timezone.utc),
            signing_private_key=private_key,
        )

    def test_formal_status_is_authorized_and_attestation_is_persisted(self) -> None:
        record = self.make_record()
        verifier = self.formal_verifier()
        repository = InMemoryEvidenceRepository()
        ledger = EvidenceLedger(repository, VerificationPolicy((verifier,)))
        attestation = self.make_attestation(record, verifier)
        result = ledger.append(record, "formal-proof-1", (attestation,))
        stored = repository.list_records()[0]
        metadata = json.loads(stored.metadata_json)
        self.assertEqual(result.disposition, AppendDisposition.CREATED)
        self.assertEqual(metadata["_aletheia_verification"]["schema_version"], 1)
        self.assertEqual(metadata["_aletheia_verification"]["attestations"][0]["signature"], attestation.signature)
        self.assertEqual(ledger.records(), (stored,))

    def test_default_policy_fails_closed_for_elevated_status(self) -> None:
        with self.assertRaisesRegex(VerificationRejected, "requires signed attestations"):
            EvidenceLedger(InMemoryEvidenceRepository()).append(self.make_record(), "untrusted-formal")

    def test_formal_status_requires_attestation(self) -> None:
        with self.assertRaisesRegex(VerificationRejected, "requires signed attestations"):
            VerificationPolicy((self.formal_verifier(),)).authorize_for_append(self.make_record())

    def test_unknown_signer_is_rejected(self) -> None:
        record = self.make_record()
        trusted = self.formal_verifier()
        rogue = replace(trusted, verifier_id="unknown-verifier")
        attestation = self.make_attestation(record, rogue, signing_private_key=FORMAL_PRIVATE)
        with self.assertRaisesRegex(VerificationRejected, "not in the trusted"):
            VerificationPolicy((trusted,)).authorize_for_append(record, (attestation,))

    def test_changed_version_or_build_is_rejected(self) -> None:
        record, verifier = self.make_record(), self.formal_verifier()
        policy = VerificationPolicy((verifier,))
        for attestation in (
            self.make_attestation(record, verifier, version="9.9.9"),
            self.make_attestation(record, verifier, build_hash="9" * 64),
        ):
            with self.assertRaisesRegex(VerificationRejected, "version or build hash"):
                policy.authorize_for_append(record, (attestation,))

    def test_wrong_claim_and_invalid_signature_are_rejected(self) -> None:
        record, verifier = self.make_record(), self.formal_verifier()
        policy = VerificationPolicy((verifier,))
        with self.assertRaisesRegex(VerificationRejected, "does not bind"):
            policy.authorize_for_append(
                record, (self.make_attestation(record, verifier, claim_hash="0" * 64),)
            )
        with self.assertRaisesRegex(VerificationRejected, "signature is invalid"):
            policy.authorize_for_append(
                record, (self.make_attestation(record, verifier, signing_private_key=b"X" * 32),)
            )

    def test_formal_status_requires_formal_accepted_result(self) -> None:
        record = self.make_record()
        numeric = self.formal_verifier(family="numeric")
        rejected = self.make_attestation(
            record, self.formal_verifier(), result=VerificationResult.REFUTED
        )
        with self.assertRaisesRegex(VerificationRejected, "formal verifier"):
            VerificationPolicy((numeric,)).authorize_for_append(
                record, (self.make_attestation(record, numeric),)
            )
        with self.assertRaisesRegex(VerificationRejected, "formal verifier"):
            VerificationPolicy((self.formal_verifier(),)).authorize_for_append(record, (rejected,))

    def test_refuted_status_requires_adversarial_refutation(self) -> None:
        record = self.make_record(VerificationStatus.REFUTED)
        verifier = self.adversarial_verifier()
        policy = VerificationPolicy((verifier,))
        accepted = self.make_attestation(record, verifier)
        refuted = self.make_attestation(record, verifier, result=VerificationResult.REFUTED)
        with self.assertRaisesRegex(VerificationRejected, "refuting adversarial"):
            policy.authorize_for_append(record, (accepted,))
        stored = policy.authorize_for_append(record, (refuted,))
        self.assertIn("_aletheia_verification", json.loads(stored.metadata_json))

    def test_independent_status_requires_two_distinct_disjoint_verifiers(self) -> None:
        record = self.make_record(VerificationStatus.INDEPENDENTLY_CHECKED)
        first, second = self.formal_verifier(), self.second_verifier()
        policy = VerificationPolicy((first, second))
        with self.assertRaisesRegex(VerificationRejected, "at least two"):
            policy.authorize_for_append(record, (self.make_attestation(record, first),))
        authorized = policy.authorize_for_append(
            record, (self.make_attestation(record, first), self.make_attestation(record, second))
        )
        self.assertIn("_aletheia_verification", json.loads(authorized.metadata_json))

    def test_independent_status_rejects_shared_or_undeclared_dependencies(self) -> None:
        record, first = self.make_record(VerificationStatus.INDEPENDENTLY_CHECKED), self.formal_verifier()
        shared = self.second_verifier(dependencies=("rocq-kernel", "lean-kernel"))
        empty = self.second_verifier(dependencies=())
        with self.assertRaisesRegex(VerificationRejected, "disjoint declared dependencies"):
            VerificationPolicy((first, shared)).authorize_for_append(
                record, (self.make_attestation(record, first), self.make_attestation(record, shared))
            )
        with self.assertRaisesRegex(VerificationRejected, "must be declared"):
            VerificationPolicy((first, empty)).authorize_for_append(
                record, (self.make_attestation(record, first), self.make_attestation(record, empty))
            )

    def test_independent_status_requires_dependencies_for_every_verifier(self) -> None:
        record = self.make_record(VerificationStatus.INDEPENDENTLY_CHECKED)
        first, second = self.formal_verifier(dependencies=()), self.second_verifier()
        with self.assertRaisesRegex(VerificationRejected, "dependencies must be declared"):
            VerificationPolicy((first, second)).authorize_for_append(
                record, (self.make_attestation(record, first), self.make_attestation(record, second))
            )

    def test_independent_status_rejects_same_family_build_or_negative_result(self) -> None:
        record, first = self.make_record(VerificationStatus.INDEPENDENTLY_CHECKED), self.formal_verifier()
        same_family = replace(self.second_verifier(family="formal"), verifier_id="rocq-same-family")
        same_build = replace(self.second_verifier(build_hash=BUILD_FORMAL), verifier_id="rocq-same-build")
        negative = replace(self.second_verifier(), verifier_id="rocq-negative")
        policy = VerificationPolicy((first, same_family, same_build, negative))
        for verifier in (same_family, same_build):
            with self.assertRaisesRegex(VerificationRejected, "distinct families and builds"):
                policy.authorize_for_append(
                    record,
                    (self.make_attestation(record, first),
                     self.make_attestation(record, verifier, signing_private_key=SECOND_PRIVATE)),
                )
        with self.assertRaisesRegex(VerificationRejected, "accepted attestations"):
            policy.authorize_for_append(
                record,
                (self.make_attestation(record, first),
                 self.make_attestation(record, negative, result=VerificationResult.REFUTED,
                                       signing_private_key=SECOND_PRIVATE)),
            )

    def test_policy_rejects_non_evidence_record_objects(self) -> None:
        policy = VerificationPolicy()
        with self.assertRaisesRegex(TypeError, "EvidenceRecord"):
            policy.authorize_for_append(object())  # type: ignore[arg-type]
        with self.assertRaisesRegex(TypeError, "EvidenceRecord"):
            policy.verify_persisted_record(object())  # type: ignore[arg-type]

    def test_duplicate_and_invalid_attestation_inputs_are_rejected(self) -> None:
        record, verifier = self.make_record(), self.formal_verifier()
        attestation, policy = self.make_attestation(record, verifier), VerificationPolicy((verifier,))
        with self.assertRaisesRegex(VerificationRejected, "duplicate verifier"):
            policy.authorize_for_append(record, (attestation, attestation))
        with self.assertRaisesRegex(VerificationRejected, "must contain VerificationAttestation"):
            policy.authorize_for_append(record, (object(),))  # type: ignore[arg-type]
        with self.assertRaisesRegex(TypeError, "tuple or list"):
            policy.authorize_for_append(record, "bad")  # type: ignore[arg-type]

    def test_reserved_metadata_cannot_be_forged_and_weak_status_cannot_carry_attestation(self) -> None:
        verifier = self.formal_verifier()
        policy = VerificationPolicy((verifier,))
        forged = self.make_record(
            metadata_json='{"_aletheia_verification":{"schema_version":1,"attestations":[]}}'
        )
        with self.assertRaisesRegex(VerificationRejected, "reserved verification metadata"):
            policy.authorize_for_append(forged)
        weak = self.make_record(VerificationStatus.OPEN)
        with self.assertRaisesRegex(VerificationRejected, "only accepted for elevated"):
            policy.authorize_for_append(weak, (self.make_attestation(weak, verifier),))

    def test_persisted_record_tampering_and_invalid_envelopes_are_rejected(self) -> None:
        repository = InMemoryEvidenceRepository()
        verifier = self.formal_verifier()
        policy = VerificationPolicy((verifier,))
        ledger, record = EvidenceLedger(repository, policy), self.make_record()
        stored = policy.authorize_for_append(record, (self.make_attestation(record, verifier),))
        repository.append(stored, "stored-high-status")
        self.assertEqual(ledger.records(), (stored,))
        tampered_metadata = json.loads(stored.metadata_json)
        tampered_metadata["_aletheia_verification"]["attestations"][0]["artifact_hash"] = "6" * 64
        tampered = replace(stored, metadata_json=json.dumps(tampered_metadata))
        invalid_repository = InMemoryEvidenceRepository()
        invalid_repository.append(tampered, "tampered")
        with self.assertRaisesRegex(VerificationRejected, "signature is invalid"):
            EvidenceLedger(invalid_repository, policy).records()
        malformed = self.make_record(
            metadata_json='{"_aletheia_verification":{"schema_version":99,"attestations":[]}}'
        )
        another_repository = InMemoryEvidenceRepository()
        another_repository.append(malformed, "malformed")
        with self.assertRaisesRegex(VerificationRejected, "reserved verification metadata"):
            ledger._verification_policy.authorize_for_append(malformed)
        with self.assertRaisesRegex(VerificationRejected, "unsupported"):
            EvidenceLedger(another_repository, policy).records()

    def test_missing_or_malformed_persisted_attestation_is_rejected(self) -> None:
        policy = VerificationPolicy((self.formal_verifier(),))
        with self.assertRaisesRegex(VerificationRejected, "requires a valid verification envelope"):
            policy.verify_persisted_record(self.make_record())
        malformed = self.make_record(
            metadata_json='{"_aletheia_verification":{"schema_version":1,"attestations":[null]}}'
        )
        with self.assertRaisesRegex(VerificationRejected, "invalid attestation"):
            policy.verify_persisted_record(malformed)
        weak = self.make_record(
            VerificationStatus.OPEN,
            '{"_aletheia_verification":{"schema_version":1,"attestations":[]}}',
        )
        with self.assertRaisesRegex(VerificationRejected, "non-elevated"):
            policy.verify_persisted_record(weak)

    def test_trust_registry_rejects_invalid_entries_and_duplicate_ids(self) -> None:
        valid = self.formal_verifier()
        with self.assertRaisesRegex(ValueError, "unique"):
            VerificationPolicy((valid, valid))
        with self.assertRaisesRegex(TypeError, "TrustedVerifier"):
            VerificationPolicy((object(),))  # type: ignore[arg-type]
        with self.assertRaisesRegex(ValueError, "tuple or list"):
            VerificationPolicy("invalid")  # type: ignore[arg-type]

    def test_trusted_verifier_rejects_invalid_configuration(self) -> None:
        verifier = self.formal_verifier()
        for field, value, message in (
            ("build_hash", "bad", "build_hash"),
            ("public_key", b"short", "32 raw bytes"),
            ("dependency_ids", "bad", "dependency_ids"),
            ("dependency_ids", ("shared", "shared"), "must be unique"),
            ("verifier_id", " ", "non-empty"),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, message):
                replace(verifier, **{field: value})

    def test_low_trust_statuses_remain_available_without_a_registry(self) -> None:
        ledger = EvidenceLedger(InMemoryEvidenceRepository())
        for status in (VerificationStatus.OPEN, VerificationStatus.BLOCKED, VerificationStatus.CONDITIONAL):
            with self.subTest(status=status):
                ledger.append(self.make_record(status), status.value)
        self.assertEqual(len(ledger.records()), 3)

    def test_signed_status_survives_sqlite_reopen_and_reverification(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "attested.sqlite3"
            record, verifier = self.make_record(), self.formal_verifier()
            policy = VerificationPolicy((verifier,))
            attestation = self.make_attestation(record, verifier)
            with SQLiteEvidenceRepository(database) as repository:
                EvidenceLedger(repository, policy).append(record, "sqlite-formal", (attestation,))
            with SQLiteEvidenceRepository(database) as reopened:
                restored = EvidenceLedger(reopened, policy).records()
                self.assertEqual(len(restored), 1)
                self.assertEqual(restored[0].claim_hash, record.claim_hash)
                signature = json.loads(restored[0].metadata_json)["_aletheia_verification"]["attestations"][0]["signature"]
                self.assertEqual(signature, attestation.signature)


class VerificationAttestationTests(unittest.TestCase):
    def make_attestation(self) -> VerificationAttestation:
        return VerificationAttestation.issue(
            claim_hash="a" * 64, input_hash="b" * 64, artifact_hash="c" * 64,
            verifier_id="lean-main", verifier_version="1.2.0", verifier_build_hash="d" * 64,
            result=VerificationResult.ACCEPTED,
            issued_at=datetime(2026, 12, 11, 12, 0, tzinfo=timezone(timedelta(hours=1))),
            signing_private_key=FORMAL_PRIVATE,
        )

    def test_attestation_sign_verify_round_trip_and_utc_normalization(self) -> None:
        attestation = self.make_attestation()
        restored = VerificationAttestation.from_dict(attestation.to_dict())
        self.assertEqual(restored, attestation)
        self.assertEqual(attestation.issued_at.tzinfo, timezone.utc)
        self.assertTrue(attestation.verify_signature(FORMAL_PUBLIC))
        self.assertFalse(attestation.verify_signature(SECOND_PUBLIC))
        self.assertEqual(attestation.canonical_payload(), restored.canonical_payload())

    def test_attestation_rejects_short_signing_keys(self) -> None:
        with self.assertRaisesRegex(ValueError, "32 raw bytes"):
            VerificationAttestation.issue(
                claim_hash="a" * 64, input_hash="b" * 64, artifact_hash="c" * 64,
                verifier_id="lean-main", verifier_version="1.0", verifier_build_hash="d" * 64,
                result=VerificationResult.ACCEPTED,
                issued_at=datetime(2026, 12, 11, tzinfo=timezone.utc), signing_private_key=b"short",
            )
        with self.assertRaisesRegex(ValueError, "32 raw bytes"):
            self.make_attestation().verify_signature(b"short")

    def test_attestation_rejects_invalid_fields_and_naive_time(self) -> None:
        attestation = self.make_attestation()
        for field, value in (
            ("claim_hash", "bad"), ("input_hash", "bad"), ("artifact_hash", "bad"),
            ("verifier_build_hash", "bad"), ("verifier_id", " "),
            ("verifier_version", "bad\x00version"), ("signature", "bad"),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                replace(attestation, **{field: value})
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            replace(attestation, issued_at=datetime(2026, 12, 11))
        with self.assertRaisesRegex(ValueError, "must be a datetime"):
            replace(attestation, issued_at="2026-12-11T12:00:00Z")
        with self.assertRaisesRegex(ValueError, "supported verification result"):
            replace(attestation, result="UNKNOWN")

    def test_attestation_from_dict_rejects_invalid_schema_and_timestamp(self) -> None:
        attestation = self.make_attestation()
        with self.assertRaisesRegex(ValueError, "unexpected schema"):
            VerificationAttestation.from_dict({**attestation.to_dict(), "extra": "field"})
        with self.assertRaisesRegex(ValueError, "algorithm is unsupported"):
            VerificationAttestation.from_dict({**attestation.to_dict(), "signature_algorithm": "HMAC"})
        with self.assertRaisesRegex(ValueError, "ISO-8601"):
            VerificationAttestation.from_dict({**attestation.to_dict(), "issued_at": 123})
        with self.assertRaisesRegex(ValueError, "invalid"):
            VerificationAttestation.from_dict({**attestation.to_dict(), "issued_at": "not-a-date"})
        with self.assertRaisesRegex(ValueError, "object"):
            VerificationAttestation.from_dict([])  # type: ignore[arg-type]

    def test_attestation_rejects_non_string_hash(self) -> None:
        with self.assertRaisesRegex(ValueError, "claim_hash"):
            replace(self.make_attestation(), claim_hash=None)


if __name__ == "__main__":
    unittest.main()
