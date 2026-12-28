from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from aletheia.application.ledger import EvidenceLedger
from aletheia.application.new_math_engine_profile import (
    NEW_MATH_ENGINE_ALLOWED_PATH_PREFIXES,
    NEW_MATH_ENGINE_MAX_ARTIFACTS,
    NEW_MATH_ENGINE_MAX_SINGLE_ARTIFACT_BYTES,
    NEW_MATH_ENGINE_MAX_TOTAL_ARTIFACT_BYTES,
    NewMathEngineSourceImportService,
    create_new_math_engine_importer,
)
from aletheia.application.ports import AppendDisposition
from aletheia.application.repository_importer import RepositoryImportRejected
from aletheia.domain.evidence import VerificationStatus
from aletheia.infrastructure.filesystem_artifact_store import FilesystemArtifactStore
from aletheia.infrastructure.memory import InMemoryEvidenceRepository
from test_git_snapshot import snapshot_fixture


IMPORTED_AT = datetime(2026, 12, 28, 6, 30, tzinfo=timezone.utc)


class FakeSnapshotSource:
    def __init__(self, snapshot) -> None:
        self.snapshot = snapshot
        self.calls = []

    def fetch_snapshot(self, owner, repository, commit_sha, include_paths):
        self.calls.append((owner, repository, commit_sha, tuple(include_paths)))
        return self.snapshot


class NewMathEngineImportProfileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.ledger = EvidenceLedger(InMemoryEvidenceRepository())
        self.store = FilesystemArtifactStore(self.root / "artifacts")
        self.importer = create_new_math_engine_importer(self.ledger, self.store)
        self.snapshot = snapshot_fixture()

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_profile_uses_generic_release_and_source_prefixes_without_private_layout(self) -> None:
        self.assertEqual(
            NEW_MATH_ENGINE_ALLOWED_PATH_PREFIXES,
            ("README.md", "releases/", "src/"),
        )
        self.assertFalse(self.importer._path_is_allowed("integrations/server.py"))
        self.assertFalse(self.importer._path_is_allowed("docs/internal-notes.md"))
        self.assertTrue(self.importer._path_is_allowed("releases/release.json"))
        self.assertTrue(self.importer._path_is_allowed("src/suite.py"))

    def test_profile_resource_limits_are_bounded(self) -> None:
        self.assertEqual(NEW_MATH_ENGINE_MAX_ARTIFACTS, 64)
        self.assertEqual(NEW_MATH_ENGINE_MAX_SINGLE_ARTIFACT_BYTES, 2 * 1024 * 1024)
        self.assertEqual(NEW_MATH_ENGINE_MAX_TOTAL_ARTIFACT_BYTES, 8 * 1024 * 1024)

    def test_readme_only_import_passes_profile_and_stays_open(self) -> None:
        readme = self.snapshot.blob_for("README.md")
        self.assertIsNotNone(readme)
        selected_snapshot = type(self.snapshot)(
            repository_url=self.snapshot.repository_url,
            owner=self.snapshot.owner,
            repository=self.snapshot.repository,
            ref=self.snapshot.ref,
            commit_sha=self.snapshot.commit_sha,
            tree_sha=self.snapshot.tree_sha,
            entries=self.snapshot.entries,
            hydrated_blobs=(readme,),
        )
        result = self.importer.import_snapshot(selected_snapshot, imported_at=IMPORTED_AT)
        self.assertEqual(result.append_result.disposition, AppendDisposition.CREATED)
        self.assertEqual(result.record.status, VerificationStatus.OPEN)
        self.assertEqual(len(result.artifacts), 1)
        self.assertEqual(result.artifacts[0].path, "README.md")

    def test_profile_allowlist_is_applied_before_source_network_access(self) -> None:
        source = FakeSnapshotSource(self.snapshot)
        service = NewMathEngineSourceImportService(source, self.ledger, self.store)
        with self.assertRaisesRegex(RepositoryImportRejected, "outside the configured allowlist"):
            service.import_at_commit(
                self.snapshot.owner,
                self.snapshot.repository,
                self.snapshot.commit_sha,
                ("docs/internal-notes.md",),
                imported_at=IMPORTED_AT,
            )
        self.assertEqual(source.calls, [])
        self.assertEqual(len(self.ledger.events()), 0)

    def test_duplicate_requested_paths_are_rejected_before_source_network_access(self) -> None:
        source = FakeSnapshotSource(self.snapshot)
        service = NewMathEngineSourceImportService(source, self.ledger, self.store)
        with self.assertRaisesRegex(ValueError, "must be unique"):
            service.import_at_commit(
                self.snapshot.owner,
                self.snapshot.repository,
                self.snapshot.commit_sha,
                ("README.md", "README.md"),
                imported_at=IMPORTED_AT,
            )
        self.assertEqual(source.calls, [])
        self.assertEqual(len(self.ledger.events()), 0)

    def test_end_to_end_source_import_is_pinned_and_creates_open_ledger_event(self) -> None:
        pinned = type(self.snapshot)(
            repository_url=self.snapshot.repository_url,
            owner=self.snapshot.owner,
            repository=self.snapshot.repository,
            ref=f"commit:{self.snapshot.commit_sha}",
            commit_sha=self.snapshot.commit_sha,
            tree_sha=self.snapshot.tree_sha,
            entries=self.snapshot.entries,
            hydrated_blobs=(self.snapshot.blob_for("README.md"),),
        )
        source = FakeSnapshotSource(pinned)
        service = NewMathEngineSourceImportService(source, self.ledger, self.store)
        result = service.import_at_commit(
            pinned.owner,
            pinned.repository,
            pinned.commit_sha,
            ("README.md",),
            imported_at=IMPORTED_AT,
        )
        self.assertEqual(source.calls, [
            (pinned.owner, pinned.repository, pinned.commit_sha, ("README.md",))
        ])
        self.assertEqual(result.record.status, VerificationStatus.OPEN)
        self.assertEqual(result.append_result.disposition, AppendDisposition.CREATED)
        self.assertEqual(self.store.get(result.artifacts[0].sha256), pinned.blob_for("README.md").content)

    def test_end_to_end_import_rejects_source_that_returns_another_commit(self) -> None:
        wrong = type(self.snapshot)(
            repository_url=self.snapshot.repository_url,
            owner=self.snapshot.owner,
            repository=self.snapshot.repository,
            ref=f"commit:{'f' * 40}",
            commit_sha="f" * 40,
            tree_sha=self.snapshot.tree_sha,
            entries=self.snapshot.entries,
            hydrated_blobs=(self.snapshot.blob_for("README.md"),),
        )
        service = NewMathEngineSourceImportService(
            FakeSnapshotSource(wrong),
            self.ledger,
            self.store,
        )
        with self.assertRaisesRegex(RepositoryImportRejected, "does not match the requested"):
            service.import_at_commit(
                self.snapshot.owner,
                self.snapshot.repository,
                self.snapshot.commit_sha,
                ("README.md",),
                imported_at=IMPORTED_AT,
            )
        self.assertEqual(len(self.ledger.events()), 0)

    def test_end_to_end_import_rejects_source_that_returns_unrequested_blobs(self) -> None:
        original = self.snapshot
        pinned_with_extra_blob = type(original)(
            repository_url=original.repository_url,
            owner=original.owner,
            repository=original.repository,
            ref=f"commit:{original.commit_sha}",
            commit_sha=original.commit_sha,
            tree_sha=original.tree_sha,
            entries=original.entries,
            hydrated_blobs=original.hydrated_blobs,
        )
        service = NewMathEngineSourceImportService(
            FakeSnapshotSource(pinned_with_extra_blob),
            self.ledger,
            self.store,
        )
        with self.assertRaisesRegex(RepositoryImportRejected, "blob set different"):
            service.import_at_commit(
                original.owner,
                original.repository,
                original.commit_sha,
                ("README.md",),
                imported_at=IMPORTED_AT,
            )
        self.assertEqual(len(self.ledger.events()), 0)

    def test_end_to_end_import_rejects_missing_requested_blobs(self) -> None:
        original = self.snapshot
        readme_only = type(original)(
            repository_url=original.repository_url,
            owner=original.owner,
            repository=original.repository,
            ref=f"commit:{original.commit_sha}",
            commit_sha=original.commit_sha,
            tree_sha=original.tree_sha,
            entries=original.entries,
            hydrated_blobs=(original.blob_for("README.md"),),
        )
        service = NewMathEngineSourceImportService(
            FakeSnapshotSource(readme_only),
            self.ledger,
            self.store,
        )
        with self.assertRaisesRegex(RepositoryImportRejected, "blob set different"):
            service.import_at_commit(
                original.owner,
                original.repository,
                original.commit_sha,
                ("README.md", "docs/spec.txt"),
                imported_at=IMPORTED_AT,
            )
        self.assertEqual(len(self.ledger.events()), 0)

    def test_end_to_end_import_rejects_unpinned_branch_names_before_source_access(self) -> None:
        source = FakeSnapshotSource(self.snapshot)
        service = NewMathEngineSourceImportService(source, self.ledger, self.store)
        with self.assertRaisesRegex(ValueError, "pinned lowercase"):
            service.import_at_commit(
                self.snapshot.owner,
                self.snapshot.repository,
                "main",
                ("README.md",),
                imported_at=IMPORTED_AT,
            )
        self.assertEqual(source.calls, [])
        self.assertEqual(len(self.ledger.events()), 0)

    def test_non_profile_documentation_path_is_rejected(self) -> None:
        with self.assertRaisesRegex(RepositoryImportRejected, "outside the configured allowlist"):
            self.importer.import_snapshot(self.snapshot, imported_at=IMPORTED_AT)
        self.assertEqual(len(self.ledger.events()), 0)


if __name__ == "__main__":
    unittest.main()
