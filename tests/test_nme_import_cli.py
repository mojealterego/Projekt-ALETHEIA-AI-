from __future__ import annotations

from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aletheia.application.nme_import_cli import (
    main,
    parse_aware_datetime,
)
from aletheia.domain.git_snapshot import GitRepositorySnapshot
from test_git_snapshot import snapshot_fixture


COMMIT = "a" * 40
REGISTERED_AT = datetime(2026, 12, 28, 7, 0, tzinfo=timezone.utc)
TEST_TOKEN = "private-cli-test-token"


class FakeSnapshotSource:
    def __init__(self, snapshot: GitRepositorySnapshot) -> None:
        self.snapshot = snapshot
        self.calls: list[tuple[str, str, str, tuple[str, ...]]] = []

    def fetch_snapshot(self, owner, repository, commit_sha, include_paths):
        self.calls.append((owner, repository, commit_sha, tuple(include_paths)))
        return self.snapshot


def pinned_readme_snapshot() -> GitRepositorySnapshot:
    original = snapshot_fixture()
    return GitRepositorySnapshot(
        repository_url=original.repository_url,
        owner=original.owner,
        repository=original.repository,
        ref=f"commit:{COMMIT}",
        commit_sha=COMMIT,
        tree_sha=original.tree_sha,
        entries=original.entries,
        hydrated_blobs=(original.blob_for("README.md"),),
    )


class NewMathEngineImportCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.snapshot = pinned_readme_snapshot()
        self.source = FakeSnapshotSource(self.snapshot)
        self.base_args = [
            "--owner", self.snapshot.owner,
            "--repository", self.snapshot.repository,
            "--commit", COMMIT,
            "--include", "README.md",
            "--database", str(self.root / "ledger.sqlite3"),
            "--artifact-store", str(self.root / "artifacts"),
            "--imported-at", REGISTERED_AT.isoformat(),
        ]

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_cli_imports_pinned_commit_and_emits_open_result(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()
        code = main(
            self.base_args,
            source_factory=lambda: self.source,
            stdout=stdout,
            stderr=stderr,
        )
        result = json.loads(stdout.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(result["state"], "Success")
        self.assertEqual(result["claim_status"], "OPEN")
        self.assertEqual(result["commit_sha"], COMMIT)
        self.assertFalse(result["source_code_executed"])
        self.assertFalse(result["trust_status_promoted"])
        self.assertEqual(result["selected_artifacts"][0]["path"], "README.md")
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(self.source.calls[0][2], COMMIT)

    def test_cli_repeat_returns_replayed_original_event(self) -> None:
        first_output = io.StringIO()
        second_output = io.StringIO()
        first_code = main(
            self.base_args,
            source_factory=lambda: self.source,
            stdout=first_output,
            stderr=io.StringIO(),
        )
        second_code = main(
            self.base_args,
            source_factory=lambda: self.source,
            stdout=second_output,
            stderr=io.StringIO(),
        )
        first = json.loads(first_output.getvalue())
        second = json.loads(second_output.getvalue())
        self.assertEqual(first_code, 0)
        self.assertEqual(second_code, 0)
        self.assertEqual(second["state"], "Replayed")
        self.assertEqual(second["event_hash"], first["event_hash"])
        self.assertEqual(second["ledger_sequence"], first["ledger_sequence"])

    def test_cli_redacts_token_from_unexpected_adapter_errors(self) -> None:
        def broken_source():
            raise RuntimeError(f"remote failure contained {TEST_TOKEN}")

        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.dict(os.environ, {"GITHUB_TOKEN": TEST_TOKEN}, clear=True):
            code = main(
                self.base_args,
                source_factory=broken_source,
                stdout=stdout,
                stderr=stderr,
            )
        error = json.loads(stderr.getvalue())
        self.assertEqual(code, 1)
        self.assertEqual(error["state"], "Error")
        self.assertNotIn(TEST_TOKEN, stderr.getvalue())
        self.assertIn("[REDACTED]", error["message"])
        self.assertEqual(stdout.getvalue(), "")

    def test_cli_rejects_branch_name_before_source_access(self) -> None:
        args = list(self.base_args)
        args[args.index(COMMIT)] = "main"
        stdout = io.StringIO()
        stderr = io.StringIO()
        code = main(
            args,
            source_factory=lambda: self.source,
            stdout=stdout,
            stderr=stderr,
        )
        error = json.loads(stderr.getvalue())
        self.assertEqual(code, 1)
        self.assertEqual(error["error_type"], "ValueError")
        self.assertEqual(self.source.calls, [])

    def test_cli_requires_full_owner_repository_and_include_arguments(self) -> None:
        with self.assertRaises(SystemExit) as raised:
            main(
                ["--owner", self.snapshot.owner, "--repository", self.snapshot.repository],
                source_factory=lambda: self.source,
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )
        self.assertEqual(raised.exception.code, 2)
        self.assertEqual(self.source.calls, [])

    def test_timestamp_parser_requires_timezone_and_normalizes_zulu(self) -> None:
        parsed = parse_aware_datetime("2026-12-28T07:00:00Z")
        self.assertEqual(parsed.utcoffset().total_seconds(), 0)
        with self.assertRaisesRegex(Exception, "timezone"):
            parse_aware_datetime("2026-12-28T07:00:00")


if __name__ == "__main__":
    unittest.main()
