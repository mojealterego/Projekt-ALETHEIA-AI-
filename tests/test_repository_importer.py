from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from aletheia.application.ledger import EvidenceLedger
from aletheia.application.ports import AppendDisposition
from aletheia.application.repository_importer import (
    RepositoryImportConflict,
    RepositoryImportIntegrityError,
    RepositoryImportRejected,
    RepositorySnapshotImporter,
)
from aletheia.domain.evidence import ClaimKind, EvidenceRecord, VerificationStatus
from aletheia.infrastructure.filesystem_artifact_store import FilesystemArtifactStore
from aletheia.infrastructure.memory import InMemoryEvidenceRepository
from aletheia.infrastructure.sqlite import SQLiteEvidenceRepository
from test_git_snapshot import snapshot_fixture


IMPORTED_AT = datetime(2026, 12, 28, 6, 0, tzinfo=timezone.utc)


class CorruptingArtifactStore:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put_if_absent(self, sha256_digest: str, content: bytes) -> None:
        self.objects.setdefault(sha256_digest, content)

    def get(self, sha256_digest: str) -> bytes | None:
        content = self.objects.get(sha256_digest)
        if content is None:
            return None
        return b"corrupted bytes"


class RepositorySnapshotImporterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.repository = InMemoryEvidenceRepository()
        self.ledger = EvidenceLedger(self.repository)
        self.store = FilesystemArtifactStore(self.root / "artifacts")
        self.importer = RepositorySnapshotImporter(
            self.ledger,
            self.store,
            allowed_path_prefixes=("README.md", "docs/"),
            max_artifacts=8,
            max_single_artifact_bytes=4096,
            max_total_artifact_bytes=8192,
        )
        self.snapshot = snapshot_fixture()

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_import_registers_only_open_provenance_evidence(self) -> None:
        result = self.importer.import_snapshot(self.snapshot, imported_at=IMPORTED_AT)

        self.assertEqual(result.append_result.disposition, AppendDisposition.CREATED)
        self.assertEqual(result.record.status, VerificationStatus.OPEN)
        self.assertEqual(result.record.kind, ClaimKind.DEFINITION)
        self.assertEqual(result.record.occurred_at, IMPORTED_AT)
        self.assertEqual(len(result.artifacts), 2)
        self.assertEqual(len(self.ledger.events()), 1)
        metadata = json.loads(result.record.metadata_json)["repository_snapshot_import"]
        self.assertTrue(metadata["full_git_tree_verified"])
        self.assertTrue(metadata["hydrated_git_blobs_verified"])
        self.assertFalse(metadata["source_code_executed"])
        self.assertFalse(metadata["trust_status_promoted"])
        self.assertEqual(metadata["tree_entry_count"], 3)
        self.assertEqual(metadata["imported_artifact_count"], 2)

    def test_all_artifacts_are_persisted_by_sha256_and_can_be_read_back(self) -> None:
        result = self.importer.import_snapshot(self.snapshot, imported_at=IMPORTED_AT)
        for imported in result.artifacts:
            content = self.store.get(imported.sha256)
            source_blob = self.snapshot.blob_for(imported.path)
            self.assertIsNotNone(source_blob)
            self.assertEqual(content, source_blob.content)
            self.assertEqual(hashlib.sha256(content).hexdigest(), imported.sha256)

    def test_replay_with_different_timestamp_returns_original_event(self) -> None:
        first = self.importer.import_snapshot(self.snapshot, imported_at=IMPORTED_AT)
        replay = self.importer.import_snapshot(
            self.snapshot,
            imported_at=IMPORTED_AT + timedelta(hours=12),
        )
        self.assertEqual(first.append_result.disposition, AppendDisposition.CREATED)
        self.assertEqual(replay.append_result.disposition, AppendDisposition.REPLAYED)
        self.assertEqual(replay.record, first.record)
        self.assertEqual(replay.record.occurred_at, IMPORTED_AT)
        self.assertEqual(replay.append_result.event_hash, first.append_result.event_hash)
        self.assertEqual(len(self.ledger.events()), 1)

    def test_import_is_durable_across_sqlite_repository_close_and_reopen(self) -> None:
        database_path = self.root / "repository-import.sqlite3"
        with SQLiteEvidenceRepository(database_path) as repository:
            first = RepositorySnapshotImporter(
                EvidenceLedger(repository),
                self.store,
                allowed_path_prefixes=("README.md", "docs/"),
                max_artifacts=8,
            ).import_snapshot(self.snapshot, imported_at=IMPORTED_AT)
            self.assertEqual(first.append_result.disposition, AppendDisposition.CREATED)

        with SQLiteEvidenceRepository(database_path) as repository:
            ledger = EvidenceLedger(repository)
            importer = RepositorySnapshotImporter(
                ledger,
                self.store,
                allowed_path_prefixes=("README.md", "docs/"),
                max_artifacts=8,
            )
            replay = importer.import_snapshot(
                self.snapshot,
                imported_at=IMPORTED_AT + timedelta(days=1),
            )
            self.assertEqual(replay.append_result.disposition, AppendDisposition.REPLAYED)
            self.assertEqual(replay.record.occurred_at, IMPORTED_AT)
            self.assertEqual(len(ledger.events()), 1)

    def test_concurrent_identical_imports_converge_on_one_ledger_event(self) -> None:
        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(
                lambda offset: self.importer.import_snapshot(
                    self.snapshot,
                    imported_at=IMPORTED_AT + timedelta(seconds=offset),
                ),
                range(8),
            ))
        self.assertEqual(len(self.ledger.events()), 1)
        self.assertEqual(
            sum(result.append_result.disposition == AppendDisposition.CREATED for result in results),
            1,
        )
        self.assertEqual(
            sum(result.append_result.disposition == AppendDisposition.REPLAYED for result in results),
            7,
        )
        self.assertEqual(len({result.append_result.event_hash for result in results}), 1)

    def test_artifact_outside_explicit_path_allowlist_is_rejected(self) -> None:
        importer = RepositorySnapshotImporter(
            self.ledger,
            self.store,
            allowed_path_prefixes=("README.md",),
        )
        with self.assertRaisesRegex(RepositoryImportRejected, "outside the configured allowlist"):
            importer.import_snapshot(self.snapshot, imported_at=IMPORTED_AT)
        self.assertEqual(len(self.ledger.events()), 0)

    def test_empty_hydrated_selection_is_rejected(self) -> None:
        empty_snapshot = type(self.snapshot)(
            repository_url=self.snapshot.repository_url,
            owner=self.snapshot.owner,
            repository=self.snapshot.repository,
            ref=self.snapshot.ref,
            commit_sha=self.snapshot.commit_sha,
            tree_sha=self.snapshot.tree_sha,
            entries=self.snapshot.entries,
            hydrated_blobs=(),
        )
        with self.assertRaisesRegex(RepositoryImportRejected, "at least one"):
            self.importer.import_snapshot(empty_snapshot, imported_at=IMPORTED_AT)
        self.assertEqual(len(self.ledger.events()), 0)

    def test_per_artifact_and_aggregate_byte_limits_are_enforced(self) -> None:
        too_small = RepositorySnapshotImporter(
            self.ledger,
            self.store,
            allowed_path_prefixes=("README.md", "docs/"),
            max_single_artifact_bytes=4,
            max_total_artifact_bytes=8,
        )
        with self.assertRaisesRegex(RepositoryImportRejected, "per-file byte limit"):
            too_small.import_snapshot(self.snapshot, imported_at=IMPORTED_AT)

        aggregate = RepositorySnapshotImporter(
            self.ledger,
            self.store,
            allowed_path_prefixes=("README.md", "docs/"),
            max_single_artifact_bytes=4096,
            max_total_artifact_bytes=10,
        )
        with self.assertRaisesRegex(RepositoryImportRejected, "aggregate byte limit"):
            aggregate.import_snapshot(self.snapshot, imported_at=IMPORTED_AT)
        self.assertEqual(len(self.ledger.events()), 0)

    def test_corrupt_artifact_store_fails_before_ledger_append(self) -> None:
        importer = RepositorySnapshotImporter(
            self.ledger,
            CorruptingArtifactStore(),
            allowed_path_prefixes=("README.md", "docs/"),
        )
        with self.assertRaises(RepositoryImportIntegrityError):
            importer.import_snapshot(self.snapshot, imported_at=IMPORTED_AT)
        self.assertEqual(len(self.ledger.events()), 0)

    def test_foreign_event_collision_is_rejected(self) -> None:
        key = self.importer._idempotency_key(self.snapshot)
        foreign = EvidenceRecord(
            claim_id="foreign.event",
            statement="Unrelated evidence event",
            kind=ClaimKind.CONJECTURE,
            status=VerificationStatus.OPEN,
            producer="collision-test",
            occurred_at=IMPORTED_AT,
        )
        self.ledger.append(foreign, key)
        with self.assertRaises(RepositoryImportConflict):
            self.importer.import_snapshot(self.snapshot, imported_at=IMPORTED_AT)
        self.assertEqual(len(self.ledger.events()), 1)

    def test_invalid_timestamp_or_unverified_snapshot_argument_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            self.importer.import_snapshot(
                self.snapshot,
                imported_at=datetime(2026, 12, 28),
            )
        with self.assertRaisesRegex(TypeError, "GitRepositorySnapshot"):
            self.importer.import_snapshot(object())  # type: ignore[arg-type]
        self.assertEqual(len(self.ledger.events()), 0)

    def test_different_selected_blob_set_has_a_different_import_identity(self) -> None:
        only_docs = type(self.snapshot)(
            repository_url=self.snapshot.repository_url,
            owner=self.snapshot.owner,
            repository=self.snapshot.repository,
            ref=self.snapshot.ref,
            commit_sha=self.snapshot.commit_sha,
            tree_sha=self.snapshot.tree_sha,
            entries=self.snapshot.entries,
            hydrated_blobs=(self.snapshot.blob_for("docs/spec.txt"),),
        )
        first = self.importer.import_snapshot(self.snapshot, imported_at=IMPORTED_AT)
        second = self.importer.import_snapshot(
            only_docs,
            imported_at=IMPORTED_AT + timedelta(minutes=1),
        )
        self.assertNotEqual(first.idempotency_key, second.idempotency_key)
        self.assertEqual(len(self.ledger.events()), 2)


if __name__ == "__main__":
    unittest.main()
