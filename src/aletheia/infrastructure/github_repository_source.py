from __future__ import annotations

import base64
import binascii
import json
import math
import os
import re
import ssl
from typing import Any, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.request import (
    HTTPRedirectHandler,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
)

from aletheia.domain.git_snapshot import GitRepositorySnapshot, GitTreeEntry


_GITHUB_API = "https://api.github.com"
_GITHUB_API_VERSION = "2022-11-28"
_OWNER_OR_REPO = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
_GIT_SHA1 = re.compile(r"^[0-9a-f]{40}$")
_DEFAULT_MAX_TREE_ENTRIES = 10_000
_DEFAULT_TIMEOUT_SECONDS = 15.0
_DEFAULT_MAX_METADATA_BYTES = 5 * 1024 * 1024
_DEFAULT_MAX_BLOB_BYTES = 2 * 1024 * 1024
_DEFAULT_MAX_SELECTED_BLOBS = 64
_DEFAULT_MAX_TOTAL_BLOB_BYTES = 8 * 1024 * 1024
_BLOB_JSON_OVERHEAD_BYTES = 64 * 1024
_READ_CHUNK_BYTES = 64 * 1024


class GitHubSourceError(RuntimeError):
    """A safe, sanitized GitHub source adapter failure."""


class GitHubSourceConfigurationError(GitHubSourceError):
    """GitHub authentication or adapter configuration is invalid."""


class GitHubSourceHTTPError(GitHubSourceError):
    """GitHub returned a non-success HTTP status."""

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        self.retryable = status_code in {408, 425, 429, 500, 502, 503, 504}
        super().__init__(f"GitHub API returned HTTP {status_code}")


class GitHubSourceTransportError(GitHubSourceError):
    """A timeout, TLS, DNS, socket or redirect failure occurred."""


class GitHubSourcePayloadError(GitHubSourceError):
    """A GitHub API response exceeded limits or violated its JSON contract."""


class _RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, request: Request, response: Any, code: int, message: str, headers: Any, new_url: str):
        return None


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"duplicate JSON key {key!r}")
        value[key] = item
    return value


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON constant {value!r}")


class GitHubRepositorySourceAdapter:
    """Read-only authenticated GitHub adapter for complete pinned repository snapshots."""

    def __init__(
        self,
        token: str,
        *,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
        max_metadata_bytes: int = _DEFAULT_MAX_METADATA_BYTES,
        max_blob_bytes: int = _DEFAULT_MAX_BLOB_BYTES,
        max_selected_blobs: int = _DEFAULT_MAX_SELECTED_BLOBS,
        max_total_blob_bytes: int = _DEFAULT_MAX_TOTAL_BLOB_BYTES,
        max_tree_entries: int = _DEFAULT_MAX_TREE_ENTRIES,
        opener: Any | None = None,
    ) -> None:
        if not isinstance(token, str) or not token or token != token.strip():
            raise GitHubSourceConfigurationError("GitHub token must be non-empty text without surrounding whitespace")
        if any(ord(character) < 33 or ord(character) == 127 for character in token):
            raise GitHubSourceConfigurationError("GitHub token contains invalid control or whitespace characters")
        if (
            not isinstance(timeout_seconds, (int, float))
            or isinstance(timeout_seconds, bool)
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
            or timeout_seconds > 120
        ):
            raise ValueError("timeout_seconds must be finite and between 0 and 120")
        if type(max_metadata_bytes) is not int or not 1 <= max_metadata_bytes <= 32 * 1024 * 1024:
            raise ValueError("max_metadata_bytes must be between 1 byte and 32 MiB")
        if type(max_blob_bytes) is not int or not 1 <= max_blob_bytes <= 64 * 1024 * 1024:
            raise ValueError("max_blob_bytes must be between 1 byte and 64 MiB")
        if type(max_selected_blobs) is not int or not 1 <= max_selected_blobs <= 1024:
            raise ValueError("max_selected_blobs must be between 1 and 1024")
        if type(max_total_blob_bytes) is not int or not 1 <= max_total_blob_bytes <= 256 * 1024 * 1024:
            raise ValueError("max_total_blob_bytes must be between 1 byte and 256 MiB")
        if type(max_tree_entries) is not int or not 1 <= max_tree_entries <= 200_000:
            raise ValueError("max_tree_entries must be between 1 and 200000")
        required_json_bytes = (max_blob_bytes * 4 + 2) // 3 + _BLOB_JSON_OVERHEAD_BYTES
        if required_json_bytes > max_metadata_bytes:
            raise ValueError("max_metadata_bytes must accommodate base64 encoding of max_blob_bytes")

        self._token = token
        self._timeout_seconds = float(timeout_seconds)
        self._max_metadata_bytes = max_metadata_bytes
        self._max_blob_bytes = max_blob_bytes
        self._max_selected_blobs = max_selected_blobs
        self._max_total_blob_bytes = max_total_blob_bytes
        self._max_tree_entries = max_tree_entries
        if opener is None:
            context = ssl.create_default_context()
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            self._opener = build_opener(
                ProxyHandler({}),
                _RejectRedirects(),
                HTTPSHandler(context=context),
            )
        else:
            self._opener = opener

    @classmethod
    def from_environment(cls, **kwargs: Any) -> GitHubRepositorySourceAdapter:
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if token is None:
            raise GitHubSourceConfigurationError(
                "set GITHUB_TOKEN or GH_TOKEN in the local process environment"
            )
        return cls(token, **kwargs)

    @staticmethod
    def _validate_repository_id(owner: str, repository: str) -> None:
        if not isinstance(owner, str) or _OWNER_OR_REPO.fullmatch(owner) is None or owner in {".", ".."}:
            raise ValueError("owner must be a valid GitHub owner identifier")
        if not isinstance(repository, str) or _OWNER_OR_REPO.fullmatch(repository) is None or repository in {".", ".."}:
            raise ValueError("repository must be a valid GitHub repository identifier")

    @staticmethod
    def _validate_commit_sha(commit_sha: str) -> None:
        if not isinstance(commit_sha, str) or _GIT_SHA1.fullmatch(commit_sha) is None:
            raise ValueError("commit_sha must be a pinned lowercase 40-character Git SHA-1")

    def _request_bytes(self, url: str, maximum: int) -> bytes:
        request = Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self._token}",
                "X-GitHub-Api-Version": _GITHUB_API_VERSION,
                "User-Agent": "ALETHEIA-repository-snapshot-importer/1.0",
            },
            method="GET",
        )
        try:
            response = self._opener.open(request, timeout=self._timeout_seconds)
        except HTTPError as exc:
            status_code = int(exc.code)
            try:
                exc.close()
            except OSError:
                pass
            raise GitHubSourceHTTPError(status_code) from None
        except (URLError, TimeoutError, OSError, ssl.SSLError) as exc:
            raise GitHubSourceTransportError(
                f"GitHub API transport failed ({type(exc).__name__})"
            ) from None

        try:
            status = response.getcode() if callable(getattr(response, "getcode", None)) else getattr(response, "status", 200)
            if status != 200:
                raise GitHubSourceHTTPError(int(status))
            parts: list[bytes] = []
            total = 0
            while True:
                chunk = response.read(min(_READ_CHUNK_BYTES, maximum - total + 1))
                if not chunk:
                    break
                if not isinstance(chunk, bytes):
                    raise GitHubSourcePayloadError("GitHub API response stream returned non-byte data")
                total += len(chunk)
                if total > maximum:
                    raise GitHubSourcePayloadError("GitHub API response exceeded its configured byte limit")
                parts.append(chunk)
            return b"".join(parts)
        except GitHubSourceError:
            raise
        except (OSError, ssl.SSLError) as exc:
            raise GitHubSourceTransportError(
                f"GitHub API response stream failed ({type(exc).__name__})"
            ) from None
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()

    def _request_json(self, url: str) -> dict[str, Any]:
        payload = self._request_bytes(url, self._max_metadata_bytes)
        try:
            value = json.loads(
                payload.decode("utf-8", errors="strict"),
                object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
            raise GitHubSourcePayloadError("GitHub API returned invalid or non-canonical JSON input") from None
        if not isinstance(value, dict):
            raise GitHubSourcePayloadError("GitHub API JSON response must be an object")
        return value

    def _request_blob(self, owner: str, repository: str, blob_sha: str, expected_size: int) -> bytes:
        if type(expected_size) is not int or expected_size < 0 or expected_size > self._max_blob_bytes:
            raise GitHubSourcePayloadError("selected Git blob exceeds the configured per-blob byte limit")
        url = f"{_GITHUB_API}/repos/{owner}/{repository}/git/blobs/{blob_sha}"
        payload = self._request_json(url)
        if payload.get("sha") != blob_sha:
            raise GitHubSourcePayloadError("GitHub blob response SHA does not match the pinned tree")
        if payload.get("encoding") != "base64" or type(payload.get("size")) is not int:
            raise GitHubSourcePayloadError("GitHub blob response has an unsupported encoding or size field")
        if payload["size"] != expected_size:
            raise GitHubSourcePayloadError("GitHub blob response size does not match the pinned tree")
        encoded = payload.get("content")
        if not isinstance(encoded, str):
            raise GitHubSourcePayloadError("GitHub blob response does not contain base64 content")
        compact = "".join(encoded.split())
        try:
            content = base64.b64decode(compact, validate=True)
        except (ValueError, binascii.Error):
            raise GitHubSourcePayloadError("GitHub blob response contains malformed base64") from None
        if len(content) != expected_size:
            raise GitHubSourcePayloadError("decoded GitHub blob size does not match the pinned tree")
        return content

    def fetch_snapshot(
        self,
        owner: str,
        repository: str,
        commit_sha: str,
        include_paths: Sequence[str],
    ) -> GitRepositorySnapshot:
        self._validate_repository_id(owner, repository)
        self._validate_commit_sha(commit_sha)
        if not isinstance(include_paths, (tuple, list)) or not include_paths:
            raise ValueError("include_paths must be a non-empty tuple or list")
        if len(include_paths) > self._max_selected_blobs:
            raise ValueError("include_paths exceeds the configured selected-blob count limit")
        normalized_paths: list[str] = []
        for path in include_paths:
            if not isinstance(path, str) or not path or "\x00" in path:
                raise ValueError("include_paths must contain non-empty paths without NUL")
            if (
                path.startswith("/")
                or "\\" in path
                or any(segment in {"", ".", ".."} for segment in path.split("/"))
                or any(ord(character) < 32 or ord(character) == 127 for character in path)
            ):
                raise ValueError("include_paths must contain safe relative POSIX paths")
            if path in normalized_paths:
                raise ValueError("include_paths must not contain duplicates")
            normalized_paths.append(path)

        base = f"{_GITHUB_API}/repos/{owner}/{repository}"
        commit_data = self._request_json(f"{base}/commits/{commit_sha}")
        if commit_data.get("sha") != commit_sha:
            raise GitHubSourcePayloadError("GitHub commit response does not match the requested pinned commit")
        commit_object = commit_data.get("commit")
        if not isinstance(commit_object, Mapping):
            raise GitHubSourcePayloadError("GitHub commit response is missing commit metadata")
        tree_object = commit_object.get("tree")
        if not isinstance(tree_object, Mapping):
            raise GitHubSourcePayloadError("GitHub commit response is missing its tree identity")
        tree_sha = tree_object.get("sha")
        if not isinstance(tree_sha, str) or _GIT_SHA1.fullmatch(tree_sha) is None:
            raise GitHubSourcePayloadError("GitHub commit response contains an invalid tree SHA")

        tree_payload = self._request_json(f"{base}/git/trees/{tree_sha}?recursive=1")
        if tree_payload.get("sha") != tree_sha:
            raise GitHubSourcePayloadError("GitHub recursive tree response does not match the pinned commit tree")
        if tree_payload.get("truncated") is not False:
            raise GitHubSourcePayloadError("GitHub recursive tree response is truncated; refusing partial import")
        raw_entries = tree_payload.get("tree")
        if not isinstance(raw_entries, list):
            raise GitHubSourcePayloadError("GitHub recursive tree response has no tree array")
        if len(raw_entries) > self._max_tree_entries:
            raise GitHubSourcePayloadError("GitHub recursive tree exceeds the configured entry limit")

        indexed: dict[str, GitTreeEntry] = {}
        for index, raw in enumerate(raw_entries):
            if not isinstance(raw, Mapping):
                raise GitHubSourcePayloadError(f"GitHub tree entry {index} is not an object")
            entry = GitTreeEntry(
                path=raw.get("path"),
                mode=raw.get("mode"),
                object_type=raw.get("type"),
                sha=raw.get("sha"),
                size=raw.get("size"),
            )
            if entry.path in indexed:
                raise GitHubSourcePayloadError(f"GitHub recursive tree contains duplicate path {entry.path!r}")
            indexed[entry.path] = entry

        selected: dict[str, bytes] = {}
        total_selected_bytes = 0
        for path in normalized_paths:
            entry = indexed.get(path)
            if entry is None:
                raise GitHubSourcePayloadError(f"selected path is not present in the pinned Git tree: {path}")
            if entry.object_type != "blob" or entry.mode == "120000":
                raise GitHubSourcePayloadError(f"selected path is not a regular Git blob: {path}")
            if entry.size is None or entry.size > self._max_blob_bytes:
                raise GitHubSourcePayloadError(f"selected path exceeds the configured blob limit: {path}")
            total_selected_bytes += entry.size
            if total_selected_bytes > self._max_total_blob_bytes:
                raise GitHubSourcePayloadError("selected blobs exceed the configured aggregate byte limit")
            selected[path] = self._request_blob(owner, repository, entry.sha, entry.size)

        repository_url = f"https://github.com/{owner}/{repository}"
        try:
            return GitRepositorySnapshot.from_github_payload(
                repository_url=repository_url,
                owner=owner,
                repository=repository,
                ref=f"commit:{commit_sha}",
                commit_sha=commit_sha,
                commit_tree_sha=tree_sha,
                tree_payload=tree_payload,
                hydrated_blobs=selected,
            )
        except (RepositorySnapshotError, TypeError, ValueError) as exc:
            raise GitHubSourcePayloadError(
                "GitHub repository snapshot failed local Git tree or blob verification"
            ) from exc
