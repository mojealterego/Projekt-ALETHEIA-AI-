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
    create_new_math_engine_importer,
)
from aletheia.application.ports import AppendDisposition
from aletheia.application.repository_importer import RepositoryImportRejected
from aletheia.domain.evidence import VerificationStatus
from aletheia.infrastructure.filesystem_artifact_store import FilesystemArtifactStore
from aletheia.infrastructure.memory import InMemoryEvidenceRepository
from test_git_snapshot import snapshot_fixture


IMPORTED_AT = datetime(2026, 12, 28, 6, 30, tzinfo=timezone.utc)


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

    def test_profile_allowlist_is_limited_to_release_and_msc_source_paths(self) -> None:
        self.assertIn("README.md", NEW_MATH_ENGINE_ALLOWED_PATH_PREFIXES)
        self.assertIn("releases/v64/", NEW_MATH_ENGINE_ALLOWED_PATH_PREFIXES)
        self.assertIn("releases/v65/", NEW_MATH_ENGINE_ALLOWED_PATH_PREFIXES)
        self.assertIn("src/msc2020-00a05/", NEW_MATH_ENGINE_ALLOWED_PATH_PREFIXES)
        self.assertNotIn("integrations/", NEW_MATH_ENGINE_ALLOWED_PATH_PREFIXES)
        self.assertFalse(self.importer._path_is_allowed("integrations/omega-mcp/server.py"))
        self.assertTrue(self.importer._path_is_allowed("releases/v64/release.json"))
        self.assertTrue(self.importer._path_is_allowed("src/msc2020-00a05/verify.py"))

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

    def test_non_profile_documentation_path_is_rejected(self) -> None:
        with self.assertRaisesRegex(RepositoryImportRejected, "outside the configured allowlist"):
            self.importer.import_snapshot(self.snapshot, imported_at=IMPORTED_AT)
        self.assertEqual(len(self.ledger.events()), 0)


if __name__ == "__main__":
    unittest.main()
