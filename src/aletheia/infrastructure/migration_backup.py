from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Any, Sequence
from uuid import uuid4


BACKUP_FORMAT = "aletheia-pre-migration-backup"
BACKUP_FORMAT_VERSION = 1
_MANIFEST_SUFFIX = ".manifest.json"


class MigrationBackupError(RuntimeError):
    """Raised when a pre-migration backup cannot be created or verified."""


class InvalidMigrationBackup(RuntimeError):
    """Raised when a backup or its manifest fails verification."""


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _read_only_connection(path: Path) -> sqlite3.Connection:
    uri = f"{path.as_uri()}?mode=ro"
    return sqlite3.connect(uri, uri=True, isolation_level=None, timeout=5.0)


def _logical_digest(connection: sqlite3.Connection) -> str:
    digest = hashlib.sha256()
    for statement in connection.iterdump():
        digest.update(statement.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _integrity_check(connection: sqlite3.Connection) -> None:
    rows = connection.execute("PRAGMA integrity_check").fetchall()
    if len(rows) != 1 or rows[0][0] != "ok":
        raise InvalidMigrationBackup("SQLite integrity_check did not return exactly 'ok'")


def _fsync_file(path: Path) -> None:
    with path.open("rb") as file_handle:
        os.fsync(file_handle.fileno())


def _fsync_directory(path: Path) -> None:
    try:
        directory_fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(directory_fd)
    except OSError:
        pass
    finally:
        os.close(directory_fd)


def _publish_without_overwrite(temporary_path: Path, destination_path: Path) -> None:
    os.link(temporary_path, destination_path)
    temporary_path.unlink()
    _fsync_directory(destination_path.parent)


def _source_database_path(connection: sqlite3.Connection) -> Path | None:
    rows = connection.execute("PRAGMA database_list").fetchall()
    main_database = next((row for row in rows if row[1] == "main"), None)
    if main_database is None or not main_database[2]:
        return None
    return Path(main_database[2]).resolve()


def _has_user_schema(connection: sqlite3.Connection) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_schema "
        "WHERE name NOT LIKE 'sqlite_%' AND type IN ('table','index','view','trigger') LIMIT 1"
    ).fetchone()
    return row is not None


def create_pre_migration_backup(
    source_connection: sqlite3.Connection,
    target_schema_version: int,
    backup_directory: str | Path | None = None,
    pending_migrations: Sequence[dict[str, Any]] = (),
) -> Path | None:
    """Create an exact, verified SQLite snapshot before any schema mutation.

    The caller must hold a SQLite write reservation (BEGIN IMMEDIATE) so no
    other process can commit between snapshot capture and migration start.
    The backup is copied from a second read-only connection; the source writer
    connection is never backed up from inside its own write transaction.
    """
    if not isinstance(source_connection, sqlite3.Connection):
        raise TypeError("source_connection must be a sqlite3.Connection")
    if not isinstance(target_schema_version, int) or isinstance(target_schema_version, bool):
        raise ValueError("target_schema_version must be an integer")
    if target_schema_version < 1:
        raise ValueError("target_schema_version must be positive")
    if not isinstance(pending_migrations, (tuple, list)):
        raise ValueError("pending_migrations must be a tuple or list")

    source_path = _source_database_path(source_connection)
    if source_path is None:
        return None
    current_version = int(source_connection.execute("PRAGMA user_version").fetchone()[0])
    if current_version >= target_schema_version:
        return None
    if current_version == 0 and not _has_user_schema(source_connection):
        return None

    if backup_directory is None:
        directory = source_path.parent / ".aletheia-backups"
    else:
        if not isinstance(backup_directory, (str, Path)) or not str(backup_directory).strip():
            raise ValueError("backup_directory must be a non-empty path")
        directory = Path(backup_directory).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    if not directory.is_dir():
        raise MigrationBackupError("backup_directory is not a directory")

    source_digest_before = _logical_digest(source_connection)
    created_at = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    backup_name = (
        f"{source_path.name}.pre-migration.v{current_version}.to.v{target_schema_version}."
        f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}.{uuid4().hex[:12]}.sqlite3"
    )
    backup_path = directory / backup_name
    manifest_path = directory / f"{backup_name}{_MANIFEST_SUFFIX}"
    database_temp: Path | None = None
    manifest_temp: Path | None = None
    published_backup = False

    try:
        database_fd, database_name = tempfile.mkstemp(
            prefix=f".{backup_name}.", suffix=".tmp", dir=directory
        )
        os.close(database_fd)
        database_temp = Path(database_name)

        with closing(_read_only_connection(source_path)) as read_source:
            backup_connection = sqlite3.connect(str(database_temp), isolation_level=None)
            try:
                read_source.backup(backup_connection)
                _integrity_check(backup_connection)
                backup_version = int(backup_connection.execute("PRAGMA user_version").fetchone()[0])
                logical_digest = _logical_digest(backup_connection)
            finally:
                backup_connection.close()

        if backup_version != current_version:
            raise MigrationBackupError("backup schema version differs from the pre-migration source")
        if logical_digest != source_digest_before:
            raise MigrationBackupError("backup logical digest differs from the pre-migration source")

        _fsync_file(database_temp)
        backup_file_digest = _file_digest(database_temp)
        manifest = {
            "format": BACKUP_FORMAT,
            "format_version": BACKUP_FORMAT_VERSION,
            "backup_file": backup_name,
            "source_database": source_path.name,
            "source_schema_version": current_version,
            "target_schema_version": target_schema_version,
            "created_at": created_at,
            "sqlite_integrity_check": "ok",
            "logical_sha256": logical_digest,
            "backup_file_sha256": backup_file_digest,
            "pending_migrations": list(pending_migrations),
        }
        manifest_bytes = _canonical_json(manifest).encode("utf-8")
        manifest_fd, manifest_name = tempfile.mkstemp(
            prefix=f".{backup_name}.manifest.", suffix=".tmp", dir=directory
        )
        manifest_temp = Path(manifest_name)
        with os.fdopen(manifest_fd, "wb") as manifest_handle:
            manifest_handle.write(manifest_bytes)
            manifest_handle.flush()
            os.fsync(manifest_handle.fileno())

        _publish_without_overwrite(database_temp, backup_path)
        database_temp = None
        published_backup = True
        _publish_without_overwrite(manifest_temp, manifest_path)
        manifest_temp = None
        return backup_path
    except Exception as exc:
        if published_backup:
            backup_path.unlink(missing_ok=True)
            manifest_path.unlink(missing_ok=True)
            _fsync_directory(directory)
        if isinstance(exc, (ValueError, TypeError, MigrationBackupError)):
            raise
        raise MigrationBackupError("pre-migration backup creation failed") from exc
    finally:
        if database_temp is not None:
            database_temp.unlink(missing_ok=True)
        if manifest_temp is not None:
            manifest_temp.unlink(missing_ok=True)


def inspect_pre_migration_backup(backup_path: str | Path) -> dict[str, Any]:
    if not isinstance(backup_path, (str, Path)) or not str(backup_path).strip():
        raise ValueError("backup_path must be a non-empty path")
    path = Path(backup_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    manifest_path = Path(f"{path}{_MANIFEST_SUFFIX}")
    if not manifest_path.is_file():
        raise InvalidMigrationBackup("backup manifest is missing")

    try:
        raw = manifest_path.read_text(encoding="utf-8")
        manifest = json.loads(raw)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise InvalidMigrationBackup("backup manifest cannot be read") from exc
    expected_fields = {
        "format", "format_version", "backup_file", "source_database",
        "source_schema_version", "target_schema_version", "created_at",
        "sqlite_integrity_check", "logical_sha256", "backup_file_sha256",
        "pending_migrations",
    }
    if not isinstance(manifest, dict) or set(manifest) != expected_fields:
        raise InvalidMigrationBackup("backup manifest has an unexpected schema")
    if (
        manifest["format"] != BACKUP_FORMAT
        or type(manifest["format_version"]) is not int
        or manifest["format_version"] != BACKUP_FORMAT_VERSION
    ):
        raise InvalidMigrationBackup("backup format or version is unsupported")
    if not isinstance(manifest["backup_file"], str) or manifest["backup_file"] != path.name:
        raise InvalidMigrationBackup("backup manifest points to a different file")
    source_database = manifest["source_database"]
    if (
        not isinstance(source_database, str)
        or not source_database
        or source_database in {".", ".."}
        or "/" in source_database
        or "\\\\" in source_database
        or "\\x00" in source_database
    ):
        raise InvalidMigrationBackup("backup manifest source_database is invalid")

    source_version = manifest["source_schema_version"]
    target_version = manifest["target_schema_version"]
    if (
        type(source_version) is not int
        or type(target_version) is not int
        or source_version < 0
        or target_version <= source_version
    ):
        raise InvalidMigrationBackup("backup manifest schema versions are invalid")

    created_at = manifest["created_at"]
    if not isinstance(created_at, str) or not created_at.endswith("Z"):
        raise InvalidMigrationBackup("backup manifest created_at is invalid")
    try:
        parsed_created_at = datetime.fromisoformat(created_at[:-1] + "+00:00")
    except ValueError as exc:
        raise InvalidMigrationBackup("backup manifest created_at is invalid") from exc
    if parsed_created_at.utcoffset() != timezone.utc.utcoffset(parsed_created_at):
        raise InvalidMigrationBackup("backup manifest created_at must be UTC")
    if manifest["sqlite_integrity_check"] != "ok":
        raise InvalidMigrationBackup("backup manifest SQLite integrity status is invalid")

    for field in ("logical_sha256", "backup_file_sha256"):
        value = manifest[field]
        if (
            not isinstance(value, str) or len(value) != 64
            or any(character not in "0123456789abcdef" for character in value)
        ):
            raise InvalidMigrationBackup(f"backup manifest {field} is invalid")

    pending = manifest["pending_migrations"]
    if not isinstance(pending, list):
        raise InvalidMigrationBackup("backup manifest pending_migrations must be a list")
    previous_version = source_version
    for migration in pending:
        if not isinstance(migration, dict) or not {"version", "migration_id"} <= set(migration):
            raise InvalidMigrationBackup("backup manifest migration entry is invalid")
        if set(migration) - {"version", "migration_id", "checksum"}:
            raise InvalidMigrationBackup("backup manifest migration entry has unexpected fields")
        version = migration["version"]
        migration_id = migration["migration_id"]
        if (
            type(version) is not int
            or version != previous_version + 1
            or version > target_version
            or not isinstance(migration_id, str)
            or not migration_id.strip()
            or "\\x00" in migration_id
        ):
            raise InvalidMigrationBackup("backup manifest migration entry is invalid")
        checksum = migration.get("checksum")
        if checksum is not None and (
            not isinstance(checksum, str)
            or len(checksum) != 64
            or any(character not in "0123456789abcdef" for character in checksum)
        ):
            raise InvalidMigrationBackup("backup manifest migration checksum is invalid")
        previous_version = version
    if pending and previous_version != target_version:
        raise InvalidMigrationBackup("backup manifest migration range is incomplete")
    if _file_digest(path) != manifest["backup_file_sha256"]:
        raise InvalidMigrationBackup("backup file SHA-256 does not match manifest")

    try:
        with closing(_read_only_connection(path)) as connection:
            _integrity_check(connection)
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            digest = _logical_digest(connection)
    except sqlite3.Error as exc:
        raise InvalidMigrationBackup("backup SQLite database cannot be opened") from exc
    if version != manifest["source_schema_version"]:
        raise InvalidMigrationBackup("backup schema version does not match manifest")
    if digest != manifest["logical_sha256"]:
        raise InvalidMigrationBackup("backup logical SHA-256 does not match manifest")
    return manifest


def restore_pre_migration_backup(
    backup_path: str | Path,
    destination_path: str | Path,
) -> Path:
    """Restore the exact old schema to a new file without running migrations."""
    if not isinstance(destination_path, (str, Path)) or not str(destination_path).strip():
        raise ValueError("destination_path must be a non-empty path")
    backup = Path(backup_path).expanduser().resolve()
    manifest = inspect_pre_migration_backup(backup)
    destination = Path(destination_path).expanduser().resolve()
    if destination == backup:
        raise ValueError("restore destination must differ from backup")
    if destination.exists():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)

    temporary_path: Path | None = None
    published = False
    try:
        file_descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{destination.name}.", suffix=".restore.tmp", dir=destination.parent
        )
        os.close(file_descriptor)
        temporary_path = Path(temporary_name)
        with closing(_read_only_connection(backup)) as source:
            target = sqlite3.connect(str(temporary_path), isolation_level=None)
            try:
                source.backup(target)
                _integrity_check(target)
                restored_version = int(target.execute("PRAGMA user_version").fetchone()[0])
                restored_digest = _logical_digest(target)
            finally:
                target.close()

        if restored_version != manifest["source_schema_version"]:
            raise InvalidMigrationBackup("restored database schema version changed")
        if restored_digest != manifest["logical_sha256"]:
            raise InvalidMigrationBackup("restored database digest differs from backup manifest")
        _fsync_file(temporary_path)
        _publish_without_overwrite(temporary_path, destination)
        temporary_path = None
        published = True
        inspect_restored = _read_only_connection(destination)
        try:
            _integrity_check(inspect_restored)
            final_version = int(inspect_restored.execute("PRAGMA user_version").fetchone()[0])
            final_digest = _logical_digest(inspect_restored)
        finally:
            inspect_restored.close()
        if final_version != restored_version or final_digest != restored_digest:
            raise InvalidMigrationBackup("published restore failed final verification")
        return destination
    except Exception:
        if published:
            destination.unlink(missing_ok=True)
            _fsync_directory(destination.parent)
        raise
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
