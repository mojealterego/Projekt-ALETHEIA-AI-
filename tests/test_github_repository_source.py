from __future__ import annotations

import base64
import io
import json
import os
import unittest
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from unittest.mock import patch
from urllib.request import ProxyHandler

from aletheia.infrastructure.github_repository_source import (
    GitHubRepositorySourceAdapter,
    GitHubSourceConfigurationError,
    GitHubSourceHTTPError,
    GitHubSourcePayloadError,
    GitHubSourceTransportError,
)
from test_git_snapshot import snapshot_fixture, tree_payload_for


OWNER = "example"
REPOSITORY = "math-engine"
TOKEN = "test-token-never-log"
COMMIT = "a" * 40


class FakeResponse(io.BytesIO):
    def __init__(self, content: bytes, status: int = 200) -> None:
        super().__init__(content)
        self.status = status

    def getcode(self) -> int:
        return self.status


class FakeGitHubOpener:
    def __init__(
        self,
        *,
        commit_payload: dict[str, object] | None = None,
        tree_payload: dict[str, object] | None = None,
        blob_payloads: dict[str, dict[str, object]] | None = None,
        failure: Exception | None = None,
    ) -> None:
        self.snapshot = snapshot_fixture()
        self.commit_payload = commit_payload or {
            "sha": COMMIT,
            "commit": {"tree": {"sha": self.snapshot.tree_sha}},
        }
        self.tree_payload = tree_payload or tree_payload_for(self.snapshot)
        self.blob_payloads = blob_payloads or {
            blob.path: {
                "sha": self.snapshot.entry_for(blob.path).sha,
                "size": len(blob.content),
                "encoding": "base64",
                "content": base64.b64encode(blob.content).decode("ascii"),
            }
            for blob in self.snapshot.hydrated_blobs
        }
        self.failure = failure
        self.requests = []

    def open(self, request, timeout: float):
        self.requests.append((request, timeout))
        if self.failure is not None:
            raise self.failure
        parsed = urlsplit(request.full_url)
        if parsed.netloc != "api.github.com":
            raise AssertionError("adapter attempted to contact a non-GitHub host")
        base = f"/repos/{OWNER}/{REPOSITORY}"
        if parsed.path == f"{base}/commits/{COMMIT}":
            payload = self.commit_payload
        elif parsed.path == f"{base}/git/trees/{self.snapshot.tree_sha}":
            payload = self.tree_payload
        elif parsed.path.startswith(f"{base}/git/blobs/"):
            blob_sha = parsed.path.rsplit("/", 1)[-1]
            path = next(
                (
                    blob.path
                    for blob in self.snapshot.hydrated_blobs
                    if self.snapshot.entry_for(blob.path).sha == blob_sha
                ),
                None,
            )
            if path is None:
                raise AssertionError(f"unexpected blob request: {blob_sha}")
            payload = self.blob_payloads[path]
        else:
            raise AssertionError(f"unexpected GitHub API path: {parsed.path}")
        return FakeResponse(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        )


class GitHubRepositorySourceAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.opener = FakeGitHubOpener()
        self.adapter = GitHubRepositorySourceAdapter(
            TOKEN,
            opener=self.opener,
            timeout_seconds=7,
        )

    def test_fetch_snapshot_verifies_commit_tree_and_selected_blobs(self) -> None:
        snapshot = self.adapter.fetch_snapshot(
            OWNER,
            REPOSITORY,
            COMMIT,
            ("README.md", "docs/spec.txt"),
        )
        self.assertEqual(snapshot.commit_sha, COMMIT)
        self.assertEqual(snapshot.tree_sha, self.opener.snapshot.tree_sha)
        self.assertEqual(snapshot.ref, f"commit:{COMMIT}")
        self.assertEqual({blob.path for blob in snapshot.hydrated_blobs}, {"README.md", "docs/spec.txt"})
        self.assertEqual(len(self.opener.requests), 4)

    def test_authentication_header_is_sent_only_to_fixed_api_host(self) -> None:
        self.adapter.fetch_snapshot(OWNER, REPOSITORY, COMMIT, ("README.md",))
        request = self.opener.requests[0][0]
        self.assertEqual(request.get_header("Authorization"), f"Bearer {TOKEN}")
        self.assertEqual(urlsplit(request.full_url).netloc, "api.github.com")
        self.assertTrue(all(urlsplit(item.full_url).netloc == "api.github.com" for item, _ in self.opener.requests))
        self.assertTrue(all(timeout == 7 for _, timeout in self.opener.requests))

    def test_commit_sha_mismatch_is_rejected_before_tree_or_blob_fetch(self) -> None:
        self.opener.commit_payload["sha"] = "f" * 40
        with self.assertRaisesRegex(GitHubSourcePayloadError, "pinned commit"):
            self.adapter.fetch_snapshot(OWNER, REPOSITORY, COMMIT, ("README.md",))
        self.assertEqual(len(self.opener.requests), 1)

    def test_tree_sha_mismatch_is_rejected(self) -> None:
        self.opener.tree_payload["sha"] = "f" * 40
        with self.assertRaisesRegex(GitHubSourcePayloadError, "pinned commit tree"):
            self.adapter.fetch_snapshot(OWNER, REPOSITORY, COMMIT, ("README.md",))
        self.assertEqual(len(self.opener.requests), 2)

    def test_truncated_recursive_tree_is_rejected(self) -> None:
        self.opener.tree_payload["truncated"] = True
        with self.assertRaisesRegex(GitHubSourcePayloadError, "truncated"):
            self.adapter.fetch_snapshot(OWNER, REPOSITORY, COMMIT, ("README.md",))
        self.assertEqual(len(self.opener.requests), 2)

    def test_missing_and_directory_paths_are_rejected_without_blob_download(self) -> None:
        with self.assertRaisesRegex(GitHubSourcePayloadError, "not present"):
            self.adapter.fetch_snapshot(OWNER, REPOSITORY, COMMIT, ("missing.py",))
        self.assertEqual(len(self.opener.requests), 2)

        self.opener.requests.clear()
        with self.assertRaisesRegex(GitHubSourcePayloadError, "regular Git blob"):
            self.adapter.fetch_snapshot(OWNER, REPOSITORY, COMMIT, ("docs",))
        self.assertEqual(len(self.opener.requests), 2)

    def test_duplicate_include_paths_are_rejected_before_network(self) -> None:
        with self.assertRaisesRegex(ValueError, "duplicates"):
            self.adapter.fetch_snapshot(OWNER, REPOSITORY, COMMIT, ("README.md", "README.md"))
        self.assertEqual(len(self.opener.requests), 0)

    def test_blob_response_sha_mismatch_is_rejected(self) -> None:
        self.opener.blob_payloads["README.md"]["sha"] = "f" * 40
        with self.assertRaisesRegex(GitHubSourcePayloadError, "blob response SHA"):
            self.adapter.fetch_snapshot(OWNER, REPOSITORY, COMMIT, ("README.md",))

    def test_malformed_blob_base64_is_rejected(self) -> None:
        self.opener.blob_payloads["README.md"]["content"] = "***not-base64***"
        with self.assertRaisesRegex(GitHubSourcePayloadError, "malformed base64"):
            self.adapter.fetch_snapshot(OWNER, REPOSITORY, COMMIT, ("README.md",))

    def test_tree_entry_limit_is_enforced_before_index_construction_or_blob_fetch(self) -> None:
        limited = GitHubRepositorySourceAdapter(
            TOKEN,
            opener=self.opener,
            max_tree_entries=1,
        )
        with self.assertRaisesRegex(GitHubSourcePayloadError, "tree exceeds the configured entry limit"):
            limited.fetch_snapshot(OWNER, REPOSITORY, COMMIT, ("README.md",))
        self.assertEqual(len(self.opener.requests), 2)

    def test_unsafe_selected_paths_and_dot_repository_ids_are_rejected_before_network(self) -> None:
        for path in ("../secret", "/etc/passwd", r"folder\file", "safe/./path"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "safe relative POSIX"):
                self.adapter.fetch_snapshot(OWNER, REPOSITORY, COMMIT, (path,))
        for owner, repository in ((".", REPOSITORY), ("..", REPOSITORY), (OWNER, "..")):
            with self.subTest(owner=owner, repository=repository), self.assertRaises(ValueError):
                self.adapter.fetch_snapshot(owner, repository, COMMIT, ("README.md",))
        self.assertEqual(len(self.opener.requests), 0)

    def test_selected_blob_count_limit_is_checked_before_network(self) -> None:
        limited = GitHubRepositorySourceAdapter(
            TOKEN,
            opener=self.opener,
            max_selected_blobs=1,
        )
        with self.assertRaisesRegex(ValueError, "selected-blob count limit"):
            limited.fetch_snapshot(OWNER, REPOSITORY, COMMIT, ("README.md", "docs/spec.txt"))
        self.assertEqual(len(self.opener.requests), 0)

    def test_aggregate_blob_bytes_limit_is_checked_before_exceeding_limit(self) -> None:
        limited = GitHubRepositorySourceAdapter(
            TOKEN,
            opener=self.opener,
            max_total_blob_bytes=5,
        )
        with self.assertRaisesRegex(GitHubSourcePayloadError, "aggregate byte limit"):
            limited.fetch_snapshot(OWNER, REPOSITORY, COMMIT, ("README.md", "docs/spec.txt"))
        self.assertEqual(len(self.opener.requests), 2)

    def test_metadata_limit_must_fit_the_maximum_base64_blob_response(self) -> None:
        with self.assertRaisesRegex(ValueError, "accommodate base64"):
            GitHubRepositorySourceAdapter(
                TOKEN,
                max_metadata_bytes=1024,
                max_blob_bytes=2048,
            )

    def test_blob_resource_limit_is_checked_before_blob_download(self) -> None:
        limited = GitHubRepositorySourceAdapter(TOKEN, opener=self.opener, max_blob_bytes=1)
        with self.assertRaisesRegex(GitHubSourcePayloadError, "per-blob byte limit"):
            limited.fetch_snapshot(OWNER, REPOSITORY, COMMIT, ("README.md",))
        self.assertEqual(len(self.opener.requests), 2)

    def test_http_errors_are_sanitized_and_preserve_retryability(self) -> None:
        error = HTTPError(
            "https://api.github.com/repos/example/math-engine/commits/" + COMMIT,
            429,
            "Too Many Requests",
            {},
            io.BytesIO(TOKEN.encode("utf-8")),
        )
        opener = FakeGitHubOpener(failure=error)
        adapter = GitHubRepositorySourceAdapter(TOKEN, opener=opener)
        with self.assertRaises(GitHubSourceHTTPError) as raised:
            adapter.fetch_snapshot(OWNER, REPOSITORY, COMMIT, ("README.md",))
        self.assertEqual(raised.exception.status_code, 429)
        self.assertTrue(raised.exception.retryable)
        self.assertNotIn(TOKEN, str(raised.exception))

    def test_transport_errors_are_sanitized(self) -> None:
        adapter = GitHubRepositorySourceAdapter(
            TOKEN,
            opener=FakeGitHubOpener(failure=URLError(TOKEN)),
        )
        with self.assertRaises(GitHubSourceTransportError) as raised:
            adapter.fetch_snapshot(OWNER, REPOSITORY, COMMIT, ("README.md",))
        self.assertNotIn(TOKEN, str(raised.exception))

    def test_environment_factory_reads_token_without_printing_it(self) -> None:
        with patch.dict(os.environ, {"GITHUB_TOKEN": TOKEN}, clear=True):
            adapter = GitHubRepositorySourceAdapter.from_environment(opener=self.opener)
            self.assertIsInstance(adapter, GitHubRepositorySourceAdapter)
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(GitHubSourceConfigurationError):
                GitHubRepositorySourceAdapter.from_environment(opener=self.opener)

    def test_default_opener_disables_environment_proxies_and_uses_tls_handler(self) -> None:
        captured = []

        def capture(*handlers):
            captured.extend(handlers)
            return self.opener

        with patch("aletheia.infrastructure.github_repository_source.build_opener", side_effect=capture):
            GitHubRepositorySourceAdapter(TOKEN)
        proxies = [handler for handler in captured if isinstance(handler, ProxyHandler)]
        self.assertEqual(len(proxies), 1)
        self.assertEqual(proxies[0].proxies, {})
        self.assertTrue(any(handler.__class__.__name__ == "HTTPSHandler" for handler in captured))

    def test_invalid_repo_ids_and_commit_pin_are_rejected(self) -> None:
        for owner, repository, commit in (
            ("../owner", REPOSITORY, COMMIT),
            (OWNER, "../repo", COMMIT),
            (OWNER, REPOSITORY, "main"),
        ):
            with self.subTest(owner=owner, repository=repository, commit=commit), self.assertRaises(ValueError):
                self.adapter.fetch_snapshot(owner, repository, commit, ("README.md",))
        self.assertEqual(len(self.opener.requests), 0)

    def test_token_and_limits_are_validated(self) -> None:
        for token in ("", " token", "token ", "token\nsecret"):
            with self.subTest(token=token), self.assertRaises(GitHubSourceConfigurationError):
                GitHubRepositorySourceAdapter(token)
        with self.assertRaises(ValueError):
            GitHubRepositorySourceAdapter(TOKEN, timeout_seconds=float("nan"))
        with self.assertRaises(ValueError):
            GitHubRepositorySourceAdapter(TOKEN, max_blob_bytes=0)


if __name__ == "__main__":
    unittest.main()
