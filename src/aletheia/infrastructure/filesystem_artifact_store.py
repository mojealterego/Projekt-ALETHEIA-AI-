from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import tempfile


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_DEFAULT_MAX_BYTES = 2 * 1024 * 1024


class ArtifactStoreError(RuntimeError):
    """Artifact storage failed or an existing content-addressed object is corrupt."""


class ArtifactStoreIntegrityError(ArtifactStoreError):
    """Stored bytes do not match the SHA-256 identity used as their key."""


class FilesystemArtifactStore:
    """Atomic, immutable SHA-256 object store for imported source artifacts."""

    def __init__(
        self,
        root: str | Path,
        *,
        max_artifact_bytes: int = _DEFAULT_MAX_BYTES,
    ) -> None:
        if not isinstance(max_artifact_bytes, int) or isinstance(max_artifact_bytes, bool) or max_artifact_bytes < 1:
            raise ValueError("max_artifact_bytes must be a positive integer")
        raw_root = Path(root).expanduser()
        if raw_root.exists() and raw_root.is_symlink():
            raise ValueError("artifact store root must not be a symbolic link")
        raw_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not raw_root.is_dir():
            raise ValueError("artifact store root must be a directory")
        self._root = raw_root.resolve()
        self._max_artifact_bytes = max_artifact_bytes

    @staticmethod
    def _validate_digest(sha256_digest: str) -> str:
        if not isinstance(sha256_digest, str) or _SHA256.fullmatch(sha256_digest) is None:
            raise ValueError("sha256_digest must be a lowercase 64-character SHA-256 digest")
        return sha256_digest

    def _directory_for(self, sha256_digest: str, *, create: bool) -> Path:
        digest = self._validate_digest(sha256_digest)
        directory = self._root / digest[:2]
        if directory.exists() and directory.is_symlink():
            raise ArtifactStoreIntegrityError("artifact shard directory must not be a symbolic link")
        if create:
            directory.mkdir(mode=0o700, exist_ok=True)
        if directory.exists() and not directory.is_dir():
            raise ArtifactStoreIntegrityError("artifact shard path is not a directory")
        return directory

    def _path_for(self, sha256_digest: str, *, create: bool) -> Path:
        digest = self._validate_digest(sha256_digest)
        directory = self._directory_for(digest, create=create)
        path = directory / digest[2:]
        if path.exists() and path.is_symlink():
            raise ArtifactStoreIntegrityError("artifact object must not be a symbolic link")
        return path

    @staticmethod
    def _verify_bytes(expected_digest: str, content: bytes) -> None:
        actual = hashlib.sha256(content).hexdigest()
        if actual != expected_digest:
            raise ArtifactStoreIntegrityError(
                f"artifact bytes do not match requested SHA-256 identity: {actual}"
            )

    def put_if_absent(self, sha256_digest: str, content: bytes) -> None:
        digest = self._validate_digest(sha256_digest)
        if not isinstance(content, bytes):
            raise TypeError("artifact content must be bytes")
        if len(content) > self._max_artifact_bytes:
            raise ValueError("artifact exceeds the configured maximum byte size")
        self._verify_bytes(digest, content)
        destination = self._path_for(digest, create=True)

        if destination.exists():
            existing = self.get(digest)
            if existing != content:
                raise ArtifactStoreIntegrityError("existing artifact content conflicts with the requested bytes")
            return

        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".artifact-",
            suffix=".tmp",
            dir=destination.parent,
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                # A hard link is atomic and refuses to replace an existing object.
                os.link(temporary_path, destination)
            except FileExistsError:
                existing = self.get(digest)
                if existing != content:
                    raise ArtifactStoreIntegrityError(
                        "concurrent artifact writer published different bytes for the same digest"
                    )
            directory_fd = os.open(destination.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            temporary_path.unlink(missing_ok=True)

    def get(self, sha256_digest: str) -> bytes | None:
        digest = self._validate_digest(sha256_digest)
        path = self._path_for(digest, create=False)
        if not path.exists():
            return None
        if not path.is_file() or path.is_symlink():
            raise ArtifactStoreIntegrityError("artifact object is not a regular file")
        try:
            content = path.read_bytes()
        except OSError as exc:
            raise ArtifactStoreError("artifact object could not be read") from exc
        self._verify_bytes(digest, content)
        return content

    def contains(self, sha256_digest: str) -> bool:
        return self.get(sha256_digest) is not None
