from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import tempfile
import unittest

from aletheia.infrastructure.filesystem_artifact_store import (
    ArtifactStoreIntegrityError,
    FilesystemArtifactStore,
)


class FilesystemArtifactStoreTests(unittest.TestCase):
    def test_put_and_get_store_content_by_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = FilesystemArtifactStore(Path(directory) / "objects")
            content = b"immutable source bytes\n"
            digest = hashlib.sha256(content).hexdigest()
            store.put_if_absent(digest, content)
            self.assertEqual(store.get(digest), content)
            self.assertTrue(store.contains(digest))

    def test_put_if_absent_is_idempotent_for_identical_content(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = FilesystemArtifactStore(Path(directory) / "objects")
            content = b"same bytes\n"
            digest = hashlib.sha256(content).hexdigest()
            store.put_if_absent(digest, content)
            store.put_if_absent(digest, content)
            self.assertEqual(store.get(digest), content)

    def test_wrong_digest_is_rejected_before_writing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = FilesystemArtifactStore(Path(directory) / "objects")
            with self.assertRaises(ArtifactStoreIntegrityError):
                store.put_if_absent("0" * 64, b"wrong")
            self.assertFalse(any((Path(directory) / "objects").rglob("*")))

    def test_invalid_digest_and_non_bytes_content_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = FilesystemArtifactStore(Path(directory) / "objects")
            for digest in ("../escape", "A" * 64, "f" * 63):
                with self.subTest(digest=digest), self.assertRaises(ValueError):
                    store.get(digest)
            with self.assertRaisesRegex(TypeError, "bytes"):
                store.put_if_absent(hashlib.sha256(b"text").hexdigest(), "text")  # type: ignore[arg-type]

    def test_per_artifact_size_limit_is_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = FilesystemArtifactStore(
                Path(directory) / "objects",
                max_artifact_bytes=3,
            )
            content = b"four"
            with self.assertRaisesRegex(ValueError, "maximum byte size"):
                store.put_if_absent(hashlib.sha256(content).hexdigest(), content)

    def test_corrupted_existing_object_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = FilesystemArtifactStore(Path(directory) / "objects")
            content = b"original\n"
            digest = hashlib.sha256(content).hexdigest()
            store.put_if_absent(digest, content)
            path = Path(directory) / "objects" / digest[:2] / digest[2:]
            path.write_bytes(b"tampered\n")
            with self.assertRaises(ArtifactStoreIntegrityError):
                store.get(digest)

    def test_symbolic_link_at_object_path_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "objects"
            store = FilesystemArtifactStore(root)
            content = b"target\n"
            digest = hashlib.sha256(content).hexdigest()
            shard = root / digest[:2]
            shard.mkdir(parents=True, exist_ok=True)
            external = Path(directory) / "external"
            external.write_bytes(content)
            target = shard / digest[2:]
            try:
                os.symlink(external, target)
            except (OSError, NotImplementedError):
                self.skipTest("symbolic links are unavailable on this platform")
            with self.assertRaises(ArtifactStoreIntegrityError):
                store.get(digest)

    def test_symbolic_link_at_shard_path_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "objects"
            root.mkdir()
            store = FilesystemArtifactStore(root)
            content = b"target\n"
            digest = hashlib.sha256(content).hexdigest()
            external = Path(directory) / "external"
            external.mkdir()
            try:
                os.symlink(external, root / digest[:2], target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symbolic links are unavailable on this platform")
            with self.assertRaises(ArtifactStoreIntegrityError):
                store.get(digest)

    def test_root_cannot_be_a_symbolic_link(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            actual = Path(directory) / "actual"
            actual.mkdir()
            alias = Path(directory) / "alias"
            try:
                os.symlink(actual, alias, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symbolic links are unavailable on this platform")
            with self.assertRaisesRegex(ValueError, "root must not be a symbolic link"):
                FilesystemArtifactStore(alias)

    def test_concurrent_writers_publish_one_immutable_object(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = FilesystemArtifactStore(Path(directory) / "objects")
            content = b"shared immutable bytes\n"
            digest = hashlib.sha256(content).hexdigest()
            with ThreadPoolExecutor(max_workers=8) as executor:
                list(executor.map(lambda _: store.put_if_absent(digest, content), range(32)))
            self.assertEqual(store.get(digest), content)
            object_path = Path(directory) / "objects" / digest[:2] / digest[2:]
            self.assertTrue(object_path.is_file())
            self.assertEqual(len(list(object_path.parent.iterdir())), 1)


if __name__ == "__main__":
    unittest.main()
