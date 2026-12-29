from __future__ import annotations

import hashlib
import unittest

from aletheia.domain.git_snapshot import (
    GitRepositorySnapshot,
    GitTreeEntry,
    HydratedGitBlob,
    RepositorySnapshotError,
    git_blob_sha,
)


def tree_object_sha(entries: list[tuple[str, str, str]]) -> str:
    """Build a Git tree SHA from (name, mode, object_sha) child descriptors."""
    serialized: list[tuple[bytes, bytes]] = []
    for name, mode, object_sha in entries:
        is_tree = mode in {"040000", "40000"}
        sort_key = name.encode("utf-8") + (b"/" if is_tree else b"\x00")
        normalized_mode = "40000" if is_tree else mode
        raw = (
            normalized_mode.encode("ascii")
            + b" "
            + name.encode("utf-8")
            + b"\x00"
            + bytes.fromhex(object_sha)
        )
        serialized.append((sort_key, raw))
    serialized.sort(key=lambda item: item[0])
    body = b"".join(raw for _, raw in serialized)
    return hashlib.sha1(b"tree " + str(len(body)).encode("ascii") + b"\x00" + body).hexdigest()


def snapshot_fixture(
    *,
    root_override: str | None = None,
    docs_mode: str = "040000",
    hydrate_readme: bool = True,
    readme_content: bytes = b"ALETHEIA source fixture\n",
) -> GitRepositorySnapshot:
    readme_sha = git_blob_sha(readme_content)
    spec_content = b"formal source metadata\n"
    spec_sha = git_blob_sha(spec_content)
    docs_tree_sha = tree_object_sha([("spec.txt", "100644", spec_sha)])
    root_sha = tree_object_sha([
        ("README.md", "100644", readme_sha),
        ("docs", docs_mode, docs_tree_sha),
    ])
    entries = [
        GitTreeEntry("README.md", "100644", "blob", readme_sha, len(readme_content)),
        GitTreeEntry("docs", docs_mode, "tree", docs_tree_sha, None),
        GitTreeEntry("docs/spec.txt", "100644", "blob", spec_sha, len(spec_content)),
    ]
    hydrated = [HydratedGitBlob("docs/spec.txt", spec_content)]
    if hydrate_readme:
        hydrated.append(HydratedGitBlob("README.md", readme_content))
    return GitRepositorySnapshot(
        repository_url="https://github.com/example/math-engine",
        owner="example",
        repository="math-engine",
        ref="refs/heads/main",
        commit_sha="a" * 40,
        tree_sha=root_override or root_sha,
        entries=tuple(entries),
        hydrated_blobs=tuple(hydrated),
    )


def tree_payload_for(snapshot: GitRepositorySnapshot) -> dict[str, object]:
    return {
        "sha": snapshot.tree_sha,
        "truncated": False,
        "tree": [
            {
                "path": item.path,
                "mode": item.mode,
                "type": item.object_type,
                "sha": item.sha,
                "size": item.size,
            }
            for item in snapshot.entries
        ],
    }


class GitRepositorySnapshotTests(unittest.TestCase):
    def test_valid_snapshot_recomputes_complete_root_tree_and_blob_hashes(self) -> None:
        snapshot = snapshot_fixture()
        self.assertEqual(snapshot.blob_count, 2)
        self.assertEqual(snapshot.tree_count, 1)
        self.assertEqual(len(snapshot.hydrated_blobs), 2)
        self.assertEqual(len(snapshot.tree_sha), 40)
        self.assertEqual(len(snapshot.snapshot_sha256), 64)

    def test_snapshot_identity_is_stable_across_tree_and_blob_input_order(self) -> None:
        snapshot = snapshot_fixture()
        reversed_snapshot = GitRepositorySnapshot(
            repository_url=snapshot.repository_url,
            owner=snapshot.owner,
            repository=snapshot.repository,
            ref=snapshot.ref,
            commit_sha=snapshot.commit_sha,
            tree_sha=snapshot.tree_sha,
            entries=tuple(reversed(snapshot.entries)),
            hydrated_blobs=tuple(reversed(snapshot.hydrated_blobs)),
        )
        self.assertEqual(snapshot.snapshot_sha256, reversed_snapshot.snapshot_sha256)

    def test_snapshot_identity_changes_when_selected_blob_set_changes(self) -> None:
        first = snapshot_fixture(hydrate_readme=True)
        second = snapshot_fixture(hydrate_readme=False)
        self.assertNotEqual(first.snapshot_sha256, second.snapshot_sha256)

    def test_git_blob_sha_includes_git_object_header(self) -> None:
        content = b"abc"
        expected = hashlib.sha1(b"blob 3\x00abc").hexdigest()
        self.assertEqual(git_blob_sha(content), expected)
        self.assertNotEqual(git_blob_sha(content), hashlib.sha1(content).hexdigest())

    def test_root_tree_sha_mismatch_is_rejected(self) -> None:
        with self.assertRaisesRegex(RepositorySnapshotError, "ROOT_TREE_SHA_MISMATCH"):
            snapshot_fixture(root_override="f" * 40)

    def test_subtree_sha_mismatch_is_rejected(self) -> None:
        snapshot = snapshot_fixture()
        broken_entries = tuple(
            GitTreeEntry(item.path, item.mode, item.object_type, "f" * 40, item.size)
            if item.path == "docs" else item
            for item in snapshot.entries
        )
        with self.assertRaisesRegex(RepositorySnapshotError, "TREE_OBJECT_SHA_MISMATCH"):
            GitRepositorySnapshot(
                repository_url=snapshot.repository_url,
                owner=snapshot.owner,
                repository=snapshot.repository,
                ref=snapshot.ref,
                commit_sha=snapshot.commit_sha,
                tree_sha=snapshot.tree_sha,
                entries=broken_entries,
                hydrated_blobs=snapshot.hydrated_blobs,
            )

    def test_hydrated_blob_sha_mismatch_is_rejected(self) -> None:
        snapshot = snapshot_fixture()
        broken = (
            HydratedGitBlob("README.md", b"tampered\n"),
            snapshot.blob_for("docs/spec.txt"),
        )
        with self.assertRaisesRegex(RepositorySnapshotError, "BLOB_SIZE_MISMATCH|BLOB_SHA_MISMATCH"):
            GitRepositorySnapshot(
                repository_url=snapshot.repository_url,
                owner=snapshot.owner,
                repository=snapshot.repository,
                ref=snapshot.ref,
                commit_sha=snapshot.commit_sha,
                tree_sha=snapshot.tree_sha,
                entries=snapshot.entries,
                hydrated_blobs=broken,  # type: ignore[arg-type]
            )

    def test_blob_size_mismatch_is_rejected(self) -> None:
        snapshot = snapshot_fixture()
        entry = next(item for item in snapshot.entries if item.path == "README.md")
        changed = tuple(
            GitTreeEntry(item.path, item.mode, item.object_type, item.sha, item.size + 1)
            if item.path == entry.path else item
            for item in snapshot.entries
        )
        with self.assertRaisesRegex(RepositorySnapshotError, "BLOB_SIZE_MISMATCH"):
            GitRepositorySnapshot(
                repository_url=snapshot.repository_url,
                owner=snapshot.owner,
                repository=snapshot.repository,
                ref=snapshot.ref,
                commit_sha=snapshot.commit_sha,
                tree_sha=snapshot.tree_sha,
                entries=changed,
                hydrated_blobs=snapshot.hydrated_blobs,
            )

    def test_duplicate_tree_paths_are_rejected(self) -> None:
        snapshot = snapshot_fixture()
        with self.assertRaisesRegex(RepositorySnapshotError, "DUPLICATE_TREE_PATH"):
            GitRepositorySnapshot(
                repository_url=snapshot.repository_url,
                owner=snapshot.owner,
                repository=snapshot.repository,
                ref=snapshot.ref,
                commit_sha=snapshot.commit_sha,
                tree_sha=snapshot.tree_sha,
                entries=snapshot.entries + (snapshot.entries[0],),
                hydrated_blobs=snapshot.hydrated_blobs,
            )

    def test_missing_tree_parent_is_rejected(self) -> None:
        snapshot = snapshot_fixture()
        entries = tuple(item for item in snapshot.entries if item.path != "docs")
        with self.assertRaisesRegex(RepositorySnapshotError, "MISSING_TREE_PARENT"):
            GitRepositorySnapshot(
                repository_url=snapshot.repository_url,
                owner=snapshot.owner,
                repository=snapshot.repository,
                ref=snapshot.ref,
                commit_sha=snapshot.commit_sha,
                tree_sha=snapshot.tree_sha,
                entries=entries,
                hydrated_blobs=snapshot.hydrated_blobs,
            )

    def test_blob_cannot_be_a_parent_directory(self) -> None:
        content = b"file bytes"
        digest = git_blob_sha(content)
        entries = (
            GitTreeEntry("node", "100644", "blob", digest, len(content)),
            GitTreeEntry("node/child.txt", "100644", "blob", digest, len(content)),
        )
        with self.assertRaisesRegex(RepositorySnapshotError, "BLOB_PATH_IS_PARENT"):
            GitRepositorySnapshot(
                repository_url="https://github.com/example/math-engine",
                owner="example",
                repository="math-engine",
                ref="refs/heads/main",
                commit_sha="a" * 40,
                tree_sha="b" * 40,
                entries=entries,
                hydrated_blobs=(),
            )

    def test_excessive_path_depth_is_rejected_before_recursive_tree_hashing(self) -> None:
        path = "/".join("d" for _ in range(129)) + "/leaf.txt"
        with self.assertRaisesRegex(RepositorySnapshotError, "PATH_DEPTH_LIMIT"):
            GitTreeEntry(path, "100644", "blob", "a" * 40, 0)

    def test_parent_traversal_and_absolute_paths_are_rejected(self) -> None:
        for path in ("../escape", "/etc/passwd", "src/../../escape", r"folder\file"):
            with self.subTest(path=path), self.assertRaises(RepositorySnapshotError):
                GitTreeEntry(path, "100644", "blob", "a" * 40, 0)

    def test_symlink_blob_cannot_be_hydrated_as_an_artifact(self) -> None:
        content = b"target.txt"
        sha = git_blob_sha(content)
        root_sha = tree_object_sha([("link", "120000", sha)])
        entries = (GitTreeEntry("link", "120000", "blob", sha, len(content)),)
        with self.assertRaisesRegex(RepositorySnapshotError, "SYMLINK_IMPORT_FORBIDDEN"):
            GitRepositorySnapshot(
                repository_url="https://github.com/example/math-engine",
                owner="example",
                repository="math-engine",
                ref="refs/heads/main",
                commit_sha="a" * 40,
                tree_sha=root_sha,
                entries=entries,
                hydrated_blobs=(HydratedGitBlob("link", content),),
            )

    def test_truncated_github_tree_payload_is_rejected(self) -> None:
        snapshot = snapshot_fixture()
        payload = tree_payload_for(snapshot)
        payload["truncated"] = True
        with self.assertRaisesRegex(RepositorySnapshotError, "TRUNCATED_TREE"):
            GitRepositorySnapshot.from_github_payload(
                repository_url=snapshot.repository_url,
                owner=snapshot.owner,
                repository=snapshot.repository,
                ref=snapshot.ref,
                commit_sha=snapshot.commit_sha,
                commit_tree_sha=snapshot.tree_sha,
                tree_payload=payload,
                hydrated_blobs={blob.path: blob.content for blob in snapshot.hydrated_blobs},
            )

    def test_github_commit_tree_mismatch_is_rejected(self) -> None:
        snapshot = snapshot_fixture()
        with self.assertRaisesRegex(RepositorySnapshotError, "COMMIT_TREE_MISMATCH"):
            GitRepositorySnapshot.from_github_payload(
                repository_url=snapshot.repository_url,
                owner=snapshot.owner,
                repository=snapshot.repository,
                ref=snapshot.ref,
                commit_sha=snapshot.commit_sha,
                commit_tree_sha="f" * 40,
                tree_payload=tree_payload_for(snapshot),
                hydrated_blobs={blob.path: blob.content for blob in snapshot.hydrated_blobs},
            )

    def test_invalid_repo_url_or_identity_mismatch_is_rejected(self) -> None:
        snapshot = snapshot_fixture()
        with self.assertRaisesRegex(RepositorySnapshotError, "INVALID_REPOSITORY_URL"):
            GitRepositorySnapshot(
                repository_url="http://github.com/example/math-engine",
                owner=snapshot.owner,
                repository=snapshot.repository,
                ref=snapshot.ref,
                commit_sha=snapshot.commit_sha,
                tree_sha=snapshot.tree_sha,
                entries=snapshot.entries,
                hydrated_blobs=snapshot.hydrated_blobs,
            )

    def test_unsupported_gitlink_or_commit_object_is_rejected(self) -> None:
        with self.assertRaisesRegex(RepositorySnapshotError, "UNSUPPORTED_GIT_OBJECT"):
            GitTreeEntry("submodule", "160000", "commit", "a" * 40, None)

    def test_hydrated_path_must_exist_as_a_blob_in_pinned_tree(self) -> None:
        snapshot = snapshot_fixture()
        with self.assertRaisesRegex(RepositorySnapshotError, "BLOB_NOT_IN_TREE"):
            GitRepositorySnapshot(
                repository_url=snapshot.repository_url,
                owner=snapshot.owner,
                repository=snapshot.repository,
                ref=snapshot.ref,
                commit_sha=snapshot.commit_sha,
                tree_sha=snapshot.tree_sha,
                entries=snapshot.entries,
                hydrated_blobs=snapshot.hydrated_blobs + (HydratedGitBlob("missing.txt", b""),),
            )


if __name__ == "__main__":
    unittest.main()
