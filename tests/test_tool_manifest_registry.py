from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from aletheia.application.ledger import EvidenceLedger
from aletheia.application.ports import AppendDisposition, IdempotencyConflict
from aletheia.application.tool_manifest_registry import (
    ManifestRegistrationConflict,
    ManifestRegistrationIntegrityError,
    MathematicalToolManifestRegistry,
)
from aletheia.domain.evidence import ClaimKind, VerificationStatus
from aletheia.domain.tool_manifest import (
    ManifestValidationError,
    ValidatedMathematicalToolManifest,
)
from aletheia.infrastructure.memory import InMemoryEvidenceRepository
from aletheia.infrastructure.sqlite import SQLiteEvidenceRepository


REGISTERED_AT = datetime(2026, 12, 28, 5, 0, tzinfo=timezone.utc)


def manifest_mapping(version: str = "4.12.0") -> dict[str, object]:
    return {
        "manifest_version": 1,
        "tool": {
            "id": "lean4.kernel",
            "name": "Lean 4 Kernel",
            "category": "formal_kernel",
            "version": version,
        },
        "source": {
            "repository_url": "https://github.com/leanprover/lean4",
            "owner": "leanprover",
            "repository": "lean4",
            "origin": "upstream",
            "ref": f"v{version}",
            "snapshot_complete": False,
        },
        "capabilities": {
            "mathematical_domains": ["logic", "type_theory"],
            "input_formats": ["lean"],
            "output_artifacts": ["formal_proof", "kernel_trace"],
            "supports_deterministic_replay": True,
            "requires_network": False,
        },
        "execution": {
            "runtime": "lean",
            "runtime_version": version,
            "command_argv": ["lake", "env", "lean", "Main.lean"],
            "configuration_sha256": "a" * 64,
            "environment_sha256": "b" * 64,
            "timeout_seconds": 120,
            "memory_limit_mb": 2048,
            "network_mode": "disabled",
            "deterministic": True,
            "seed": 0,
        },
        "trust": {
            "declared_class": "formal_kernel",
            "verification_mode": "replay",
            "verifier_id": "lean4-kernel",
            "verifier_build_sha256": "c" * 64,
            "dependencies_fingerprint_sha256": "d" * 64,
            "status_promotion_allowed": False,
            "trust_registry_reference": "formal-kernels/lean4",
        },
        "licensing": {
            "spdx_expression": "Apache-2.0",
            "license_evidence_url": "https://github.com/leanprover/lean4/blob/master/LICENSE",
            "redistribution_reviewed": True,
        },
    }


class MathematicalToolManifestRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repository = InMemoryEvidenceRepository()
        self.ledger = EvidenceLedger(self.repository)
        self.registry = MathematicalToolManifestRegistry(self.ledger)
        self.manifest = ValidatedMathematicalToolManifest.from_mapping(manifest_mapping())

    def test_register_creates_open_evidence_with_complete_manifest_metadata(self) -> None:
        result = self.registry.register(self.manifest, registered_at=REGISTERED_AT)

        self.assertEqual(result.append_result.disposition, AppendDisposition.CREATED)
        self.assertEqual(result.record.status, VerificationStatus.OPEN)
        self.assertEqual(result.record.kind, ClaimKind.DEFINITION)
        self.assertEqual(result.record.occurred_at, REGISTERED_AT)
        self.assertEqual(result.record.source_refs, (self.manifest.repository_url,))
        self.assertEqual(result.record.evidence_refs, (f"sha256:{self.manifest.sha256}",))
        metadata = json.loads(result.record.metadata_json)["manifest_registration"]
        self.assertEqual(metadata["manifest_sha256"], self.manifest.sha256)
        self.assertEqual(metadata["manifest"], self.manifest.to_dict())
        self.assertFalse(metadata["trust_status_promoted"])
        self.assertIn("does not establish tool correctness", metadata["trust_boundary"])
        self.assertEqual(len(self.ledger.events()), 1)

    def test_register_json_validates_before_ledger_append(self) -> None:
        raw = json.dumps(manifest_mapping(), ensure_ascii=False)
        result = self.registry.register_json(raw, registered_at=REGISTERED_AT)
        self.assertEqual(result.manifest.sha256, self.manifest.sha256)
        self.assertEqual(len(self.ledger.records()), 1)

        with self.assertRaises(ManifestValidationError):
            self.registry.register_json('{"manifest_version":1,"manifest_version":1}')
        self.assertEqual(len(self.ledger.records()), 1)

    def test_registration_replay_uses_original_event_even_with_new_request_time(self) -> None:
        first = self.registry.register(self.manifest, registered_at=REGISTERED_AT)
        replay = self.registry.register(
            self.manifest,
            registered_at=REGISTERED_AT + timedelta(hours=5),
        )
        self.assertEqual(first.append_result.disposition, AppendDisposition.CREATED)
        self.assertEqual(replay.append_result.disposition, AppendDisposition.REPLAYED)
        self.assertEqual(first.append_result.sequence, replay.append_result.sequence)
        self.assertEqual(first.record, replay.record)
        self.assertEqual(replay.record.occurred_at, REGISTERED_AT)
        self.assertEqual(first.idempotency_key, replay.idempotency_key)
        self.assertEqual(len(self.ledger.events()), 1)

    def test_different_manifest_version_has_a_separate_event_identity(self) -> None:
        first = self.registry.register(self.manifest, registered_at=REGISTERED_AT)
        second_manifest = ValidatedMathematicalToolManifest.from_mapping(manifest_mapping("4.13.0"))
        second = self.registry.register(
            second_manifest,
            registered_at=REGISTERED_AT + timedelta(minutes=1),
        )
        self.assertNotEqual(first.manifest.sha256, second.manifest.sha256)
        self.assertNotEqual(first.record.claim_id, second.record.claim_id)
        self.assertNotEqual(first.idempotency_key, second.idempotency_key)
        self.assertEqual(second.append_result.disposition, AppendDisposition.CREATED)
        self.assertEqual(len(self.ledger.events()), 2)

    def test_registration_never_accepts_raw_mapping_or_unvalidated_object(self) -> None:
        with self.assertRaisesRegex(TypeError, "ValidatedMathematicalToolManifest"):
            self.registry.register(manifest_mapping(), registered_at=REGISTERED_AT)  # type: ignore[arg-type]
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            self.registry.register(self.manifest, registered_at=datetime(2026, 12, 28))
        self.assertEqual(len(self.ledger.events()), 0)

    def test_collision_with_non_manifest_event_is_rejected(self) -> None:
        key = self.registry.idempotency_key(self.manifest)
        from aletheia.domain.evidence import EvidenceRecord

        unrelated = EvidenceRecord(
            claim_id="unrelated.claim",
            statement="Unrelated evidence",
            kind=ClaimKind.CONJECTURE,
            status=VerificationStatus.OPEN,
            producer="test",
            occurred_at=REGISTERED_AT,
        )
        self.ledger.append(unrelated, key)
        with self.assertRaises(ManifestRegistrationConflict):
            self.registry.register(self.manifest, registered_at=REGISTERED_AT)
        self.assertEqual(len(self.ledger.events()), 1)

    def test_malformed_manifest_registration_metadata_is_a_conflict_not_an_attribute_error(self) -> None:
        key = self.registry.idempotency_key(self.manifest)
        from aletheia.domain.evidence import EvidenceRecord

        unrelated = EvidenceRecord(
            claim_id="malformed.registration",
            statement="Malformed registration metadata",
            kind=ClaimKind.CONJECTURE,
            status=VerificationStatus.OPEN,
            producer="test",
            occurred_at=REGISTERED_AT,
            metadata_json='{"manifest_registration":"not-an-object"}',
        )
        self.ledger.append(unrelated, key)
        with self.assertRaises(ManifestRegistrationConflict):
            self.registry.register(self.manifest, registered_at=REGISTERED_AT)

    def test_concurrent_identical_registration_appends_exactly_one_event(self) -> None:
        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(
                lambda offset: self.registry.register(
                    self.manifest,
                    registered_at=REGISTERED_AT + timedelta(seconds=offset),
                ),
                range(8),
            ))
        self.assertEqual(len(self.ledger.events()), 1)
        self.assertEqual(sum(r.append_result.disposition == AppendDisposition.CREATED for r in results), 1)
        self.assertEqual(sum(r.append_result.disposition == AppendDisposition.REPLAYED for r in results), 7)
        self.assertEqual(len({r.append_result.event_hash for r in results}), 1)

    def test_registration_survives_sqlite_close_and_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "manifest-registry.sqlite3"
            with SQLiteEvidenceRepository(database_path) as repository:
                ledger = EvidenceLedger(repository)
                first = MathematicalToolManifestRegistry(ledger).register(
                    self.manifest,
                    registered_at=REGISTERED_AT,
                )
                self.assertEqual(first.append_result.disposition, AppendDisposition.CREATED)

            with SQLiteEvidenceRepository(database_path) as repository:
                ledger = EvidenceLedger(repository)
                replay = MathematicalToolManifestRegistry(ledger).register(
                    self.manifest,
                    registered_at=REGISTERED_AT + timedelta(days=1),
                )
                self.assertEqual(replay.append_result.disposition, AppendDisposition.REPLAYED)
                self.assertEqual(replay.record.occurred_at, REGISTERED_AT)
                self.assertEqual(len(ledger.events()), 1)

    def test_registry_rejects_invalid_ledger_dependency(self) -> None:
        with self.assertRaisesRegex(TypeError, "EvidenceLedger"):
            MathematicalToolManifestRegistry(object())  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
