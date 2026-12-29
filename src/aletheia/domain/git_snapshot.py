from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any, Mapping
from urllib.parse import urlsplit


_GIT_SHA1 = re.compile(r"^[0-9a-f]{40}$")
_OWNER_OR_REPO = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
_TREE_MODES = frozenset({"040000", "40000"})
_BLOB_MODES = frozenset({"100644", "100755", "120000"})
MAX_TREE_ENTRIES = 200_000
MAX_PATH_LENGTH = 1024
MAX_PATH_DEPTH = 128


class RepositorySnapshotError(ValueError):
    """A pinned Git repository snapshot or one of its objects is invalid."""


def _error(code: str, message: str) -> None:
    raise RepositorySnapshotError(f"{message} [{code}]")


def _sha1(value: bytes) -> str:
    return hashlib.sha1(value, usedforsecurity=False).hexdigest()


def _validate_sha1(value: Any, field: str) -> str:
    if not isinstance(value, str) or _GIT_SHA1.fullmatch(value) is None:
        _error("INVALID_GIT_SHA", f"{field} must be a lowercase 40-character Git SHA-1")
    return value


def _validate_path(value: Any, field: str = "path") -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_PATH_LENGTH:
        _error("INVALID_PATH", f"{field} must be a non-empty path of at most {MAX_PATH_LENGTH} characters")
    if value.startswith("/") or "\\" in value or "\x00" in value:
        _error("UNSAFE_PATH", f"{field} must be a relative POSIX path without backslashes or NUL")
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        _error("UNSAFE_PATH", f"{field} must not contain control characters")
    segments = value.split("/")
    if len(segments) > MAX_PATH_DEPTH:
        _error("PATH_DEPTH_LIMIT", f"{field} exceeds the maximum depth of {MAX_PATH_DEPTH} segments")
    if any(segment in {"", ".", ".."} for segment in segments):
        _error("UNSAFE_PATH", f"{field} contains an empty, current, or parent segment")
    if any(segment.endswith((" ", ".")) for segment in segments):
        _error("UNSAFE_PATH", f"{field} contains a Windows-ambiguous segment")
    if re.match(r"^[A-Za-z]:", segments[0]):
        _error("UNSAFE_PATH", f"{field} must not be a Windows drive path")
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise RepositorySnapshotError(f"{field} contains invalid Unicode [INVALID_UNICODE]") from exc
    return value


def git_blob_sha(content: bytes) -> str:
    """Return the Git object SHA-1 for a blob, including its type/size header."""
    if not isinstance(content, bytes):
        raise TypeError("Git blob content must be bytes")
    header = b"blob " + str(len(content)).encode("ascii") + b"\x00"
    return _sha1(header + content)


@dataclass(frozen=True, slots=True)
class GitTreeEntry:
    """One path/object from a complete recursive Git tree response."""

    path: str
    mode: str
    object_type: str
    sha: str
    size: int | None

    def __post_init__(self) -> None:
        _validate_path(self.path)
        _validate_sha1(self.sha, f"{self.path}.sha")
        if self.object_type == "tree":
            if self.mode not in _TREE_MODES:
                _error("INVALID_TREE_MODE", f"{self.path} has an unsupported Git tree mode")
            if self.size is not None:
                _error("INVALID_TREE_SIZE", f"{self.path} tree entry must not have a size")
        elif self.object_type == "blob":
            if self.mode not in _BLOB_MODES:
                _error("INVALID_BLOB_MODE", f"{self.path} has an unsupported Git blob mode")
            if type(self.size) is not int or self.size < 0:
                _error("INVALID_BLOB_SIZE", f"{self.path} must have a non-negative integer size")
        else:
            _error("UNSUPPORTED_GIT_OBJECT", f"{self.path} uses unsupported Git object type {self.object_type!r}")


@dataclass(frozen=True, slots=True)
class HydratedGitBlob:
    """Raw bytes for a selected blob; the caller must fetch it at the pinned commit."""

    path: str
    content: bytes

    def __post_init__(self) -> None:
        _validate_path(self.path)
        if not isinstance(self.content, bytes):
            raise TypeError("hydrated Git blob content must be bytes")


@dataclass(frozen=True, slots=True)
class GitRepositorySnapshot:
    """A full Git tree index plus selected hydrated blobs verified against one commit."""

    repository_url: str
    owner: str
    repository: str
    ref: str
    commit_sha: str
    tree_sha: str
    entries: tuple[GitTreeEntry, ...]
    hydrated_blobs: tuple[HydratedGitBlob, ...]

    def __post_init__(self) -> None:
        for field, value in (("owner", self.owner), ("repository", self.repository)):
            if not isinstance(value, str) or value in {".", ".."} or _OWNER_OR_REPO.fullmatch(value) is None:
                _error("INVALID_REPOSITORY_ID", f"{field} is not a valid GitHub owner/repository identifier")
        if not isinstance(self.repository_url, str):
            _error("INVALID_REPOSITORY_URL", "repository_url must be text")
        try:
            parsed = urlsplit(self.repository_url)
            parsed_port = parsed.port
        except ValueError as exc:
            raise RepositorySnapshotError("repository_url contains an invalid port [INVALID_REPOSITORY_URL]") from exc
        if (
            parsed.scheme != "https"
            or parsed.hostname != "github.com"
            or parsed.username is not None
            or parsed.password is not None
            or parsed_port not in (None, 443)
            or parsed.query
            or parsed.fragment
            or parsed.path.rstrip("/") != f"/{self.owner}/{self.repository}"
        ):
            _error("INVALID_REPOSITORY_URL", "repository_url must identify the exact HTTPS GitHub owner/repository")
        if not isinstance(self.ref, str) or not self.ref.strip() or "\x00" in self.ref or len(self.ref) > 256:
            _error("INVALID_REF", "ref must be non-empty text without NUL and at most 256 characters")
        _validate_sha1(self.commit_sha, "commit_sha")
        _validate_sha1(self.tree_sha, "tree_sha")
        if not isinstance(self.entries, (tuple, list)) or not self.entries:
            _error("EMPTY_TREE", "a repository snapshot requires a non-empty recursive Git tree")
        if len(self.entries) > MAX_TREE_ENTRIES:
            _error("TREE_TOO_LARGE", f"Git tree exceeds {MAX_TREE_ENTRIES} entries")
        if not isinstance(self.hydrated_blobs, (tuple, list)):
            raise TypeError("hydrated_blobs must be a tuple or list")

        entries: dict[str, GitTreeEntry] = {}
        for entry in self.entries:
            if not isinstance(entry, GitTreeEntry):
                raise TypeError("entries must contain GitTreeEntry values")
            if entry.path in entries:
                _error("DUPLICATE_TREE_PATH", f"Git tree contains duplicate path {entry.path!r}")
            entries[entry.path] = entry

        children_by_parent: dict[str, list[GitTreeEntry]] = {}
        for entry in self.entries:
            parent = entry.path.rpartition("/")[0]
            children_by_parent.setdefault(parent, []).append(entry)
            if parent:
                parent_entry = entries.get(parent)
                if parent_entry is None:
                    _error("MISSING_TREE_PARENT", f"{entry.path} has no Git tree parent {parent!r}")
                if parent_entry.object_type != "tree":
                    if parent_entry.object_type == "blob":
                        _error("BLOB_PATH_IS_PARENT", f"blob {parent!r} cannot also be a directory")
                    _error("MISSING_TREE_PARENT", f"{entry.path} has an invalid Git tree parent {parent!r}")

        computed_trees: dict[str, str] = {}

        def compute_tree(prefix: str) -> str:
            cached = computed_trees.get(prefix)
            if cached is not None:
                return cached
            children = children_by_parent.get(prefix, [])
            if not children:
                _error("EMPTY_TRACKED_TREE", f"Git tree {prefix or '<root>'!r} has no tracked children")
            serialized: list[tuple[bytes, bytes]] = []
            for child in children:
                name = child.path.rpartition("/")[2]
                if child.object_type == "tree":
                    object_sha = compute_tree(child.path)
                    if object_sha != child.sha:
                        _error("TREE_OBJECT_SHA_MISMATCH", f"computed tree SHA does not match {child.path}")
                    mode = "40000"
                    sort_suffix = b"/"
                else:
                    object_sha = child.sha
                    mode = child.mode
                    sort_suffix = b"\x00"
                name_bytes = name.encode("utf-8")
                sort_key = name_bytes + sort_suffix
                raw_entry = mode.encode("ascii") + b" " + name_bytes + b"\x00" + bytes.fromhex(object_sha)
                serialized.append((sort_key, raw_entry))
            serialized.sort(key=lambda item: item[0])
            tree_body = b"".join(raw for _, raw in serialized)
            digest = _sha1(b"tree " + str(len(tree_body)).encode("ascii") + b"\x00" + tree_body)
            computed_trees[prefix] = digest
            return digest

        computed_root = compute_tree("")
        if computed_root != self.tree_sha:
            _error(
                "ROOT_TREE_SHA_MISMATCH",
                f"recomputed Git tree SHA {computed_root} does not match pinned tree SHA {self.tree_sha}",
            )

        hydrated_paths: set[str] = set()
        for hydrated in self.hydrated_blobs:
            if not isinstance(hydrated, HydratedGitBlob):
                raise TypeError("hydrated_blobs must contain HydratedGitBlob values")
            if hydrated.path in hydrated_paths:
                _error("DUPLICATE_HYDRATED_BLOB", f"blob {hydrated.path!r} was provided more than once")
            hydrated_paths.add(hydrated.path)
            entry = entries.get(hydrated.path)
            if entry is None or entry.object_type != "blob":
                _error("BLOB_NOT_IN_TREE", f"hydrated path {hydrated.path!r} is not a blob in the pinned tree")
            if entry.mode == "120000":
                _error("SYMLINK_IMPORT_FORBIDDEN", f"symlink {hydrated.path!r} cannot be imported as a regular artifact")
            if len(hydrated.content) != entry.size:
                _error("BLOB_SIZE_MISMATCH", f"hydrated content size does not match Git tree for {hydrated.path}")
            actual_sha = git_blob_sha(hydrated.content)
            if actual_sha != entry.sha:
                _error("BLOB_SHA_MISMATCH", f"hydrated content Git SHA does not match pinned tree for {hydrated.path}")

        object.__setattr__(self, "entries", tuple(self.entries))
        object.__setattr__(self, "hydrated_blobs", tuple(self.hydrated_blobs))

    @classmethod
    def from_github_payload(
        cls,
        *,
        repository_url: str,
        owner: str,
        repository: str,
        ref: str,
        commit_sha: str,
        commit_tree_sha: str,
        tree_payload: Mapping[str, Any],
        hydrated_blobs: Mapping[str, bytes],
    ) -> GitRepositorySnapshot:
        """Adapt GitHub's recursive Git-tree JSON response without performing network I/O."""
        if not isinstance(tree_payload, Mapping):
            raise TypeError("tree_payload must be a mapping")
        if tree_payload.get("truncated") is not False:
            _error("TRUNCATED_TREE", "GitHub recursive tree response must explicitly report truncated=false")
        tree_sha = _validate_sha1(tree_payload.get("sha"), "tree_payload.sha")
        if tree_sha != commit_tree_sha:
            _error("COMMIT_TREE_MISMATCH", "recursive tree SHA does not match the pinned commit's tree SHA")
        raw_entries = tree_payload.get("tree")
        if not isinstance(raw_entries, list) or not raw_entries:
            _error("INVALID_TREE_PAYLOAD", "tree payload must contain a non-empty tree array")
        entries: list[GitTreeEntry] = []
        for index, item in enumerate(raw_entries):
            if not isinstance(item, Mapping):
                _error("INVALID_TREE_ENTRY", f"tree[{index}] must be an object")
            entries.append(
                GitTreeEntry(
                    path=item.get("path"),
                    mode=item.get("mode"),
                    object_type=item.get("type"),
                    sha=item.get("sha"),
                    size=item.get("size"),
                )
            )
        if not isinstance(hydrated_blobs, Mapping):
            raise TypeError("hydrated_blobs must be a mapping")
        blobs = tuple(
            HydratedGitBlob(path=path, content=content)
            for path, content in hydrated_blobs.items()
        )
        return cls(
            repository_url=repository_url,
            owner=owner,
            repository=repository,
            ref=ref,
            commit_sha=commit_sha,
            tree_sha=tree_sha,
            entries=tuple(entries),
            hydrated_blobs=blobs,
        )

    @property
    def blob_count(self) -> int:
        return sum(entry.object_type == "blob" for entry in self.entries)

    @property
    def tree_count(self) -> int:
        return sum(entry.object_type == "tree" for entry in self.entries)

    @property
    def total_file_bytes(self) -> int:
        return sum(entry.size or 0 for entry in self.entries if entry.object_type == "blob")

    @property
    def snapshot_sha256(self) -> str:
        payload = {
            "schema_version": 1,
            "repository_url": self.repository_url,
            "owner": self.owner,
            "repository": self.repository,
            "ref": self.ref,
            "commit_sha": self.commit_sha,
            "tree_sha": self.tree_sha,
            "entries": [
                {
                    "path": entry.path,
                    "mode": entry.mode,
                    "type": entry.object_type,
                    "sha": entry.sha,
                    "size": entry.size,
                }
                for entry in sorted(self.entries, key=lambda item: item.path)
            ],
            "hydrated_blobs": [
                {
                    "path": blob.path,
                    "git_blob_sha": git_blob_sha(blob.content),
                    "size": len(blob.content),
                    "sha256": hashlib.sha256(blob.content).hexdigest(),
                }
                for blob in sorted(self.hydrated_blobs, key=lambda item: item.path)
            ],
        }
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def entry_for(self, path: str) -> GitTreeEntry | None:
        for entry in self.entries:
            if entry.path == path:
                return entry
        return None

    def blob_for(self, path: str) -> HydratedGitBlob | None:
        for blob in self.hydrated_blobs:
            if blob.path == path:
                return blob
        return None
