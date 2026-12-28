from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import sys
from typing import Callable, Sequence, TextIO

from aletheia.application.ledger import EvidenceLedger
from aletheia.application.new_math_engine_profile import create_new_math_engine_source_import_service
from aletheia.application.ports import RepositorySnapshotSource
from aletheia.application.repository_importer import RepositoryImportResult
from aletheia.infrastructure.filesystem_artifact_store import FilesystemArtifactStore
from aletheia.infrastructure.github_repository_source import GitHubRepositorySourceAdapter
from aletheia.infrastructure.sqlite import SQLiteEvidenceRepository


def parse_aware_datetime(value: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise argparse.ArgumentTypeError("timestamp must be ISO-8601 text")
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        timestamp = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("timestamp must be valid ISO-8601") from exc
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise argparse.ArgumentTypeError("timestamp must include a timezone offset")
    return timestamp


def import_repository_snapshot(
    *,
    owner: str,
    repository: str,
    commit_sha: str,
    include_paths: Sequence[str],
    database_path: str | Path,
    artifact_store_path: str | Path,
    source: RepositorySnapshotSource | None = None,
    imported_at: datetime | None = None,
) -> RepositoryImportResult:
    if source is None:
        source = GitHubRepositorySourceAdapter.from_environment()

    artifact_store = FilesystemArtifactStore(
        artifact_store_path,
        max_artifact_bytes=2 * 1024 * 1024,
    )
    previous_umask = os.umask(0o077)
    try:
        with SQLiteEvidenceRepository(database_path) as repository_adapter:
            service = create_new_math_engine_source_import_service(
                source,
                EvidenceLedger(repository_adapter),
                artifact_store,
            )
            return service.import_at_commit(
                owner,
                repository,
                commit_sha,
                tuple(include_paths),
                imported_at=imported_at,
            )
    finally:
        os.umask(previous_umask)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aletheia-import-nme",
        description=(
            "Import selected files from a pinned GitHub commit into ALETHEIA. "
            "The files are stored as untrusted immutable artifacts and are never executed."
        ),
    )
    parser.add_argument("--owner", required=True, help="GitHub repository owner")
    parser.add_argument("--repository", required=True, help="GitHub repository name")
    parser.add_argument(
        "--commit",
        required=True,
        help="Full 40-character lowercase Git commit SHA; branches and tags are not accepted",
    )
    parser.add_argument(
        "--include",
        dest="include_paths",
        action="append",
        required=True,
        help="Relative repository path to import; repeat for each file",
    )
    parser.add_argument(
        "--database",
        required=True,
        type=Path,
        help="Local SQLite Evidence Ledger path",
    )
    parser.add_argument(
        "--artifact-store",
        required=True,
        type=Path,
        help="Local content-addressed artifact directory",
    )
    parser.add_argument(
        "--imported-at",
        type=parse_aware_datetime,
        default=None,
        help="Optional ISO-8601 timestamp with timezone; default is current UTC time",
    )
    return parser


def _result_payload(result: RepositoryImportResult) -> dict[str, object]:
    return {
        "state": "Success" if result.append_result.disposition.value == "CREATED" else "Replayed",
        "claim_status": result.record.status.value,
        "record_kind": result.record.kind.value,
        "repository": f"{result.snapshot.owner}/{result.snapshot.repository}",
        "commit_sha": result.snapshot.commit_sha,
        "tree_sha": result.snapshot.tree_sha,
        "snapshot_sha256": result.snapshot.snapshot_sha256,
        "idempotency_key": result.idempotency_key,
        "ledger_sequence": result.append_result.sequence,
        "event_hash": result.append_result.event_hash,
        "tree_entries": len(result.snapshot.entries),
        "tree_blobs": result.snapshot.blob_count,
        "tree_directories": result.snapshot.tree_count,
        "selected_artifacts": [
            {
                "path": artifact.path,
                "git_blob_sha": artifact.git_blob_sha,
                "sha256": artifact.sha256,
                "size": artifact.size,
            }
            for artifact in result.artifacts
        ],
        "source_code_executed": False,
        "trust_status_promoted": False,
    }


def _redact(value: str, secrets: Sequence[str]) -> str:
    result = value
    for secret in secrets:
        if secret:
            result = result.replace(secret, "[REDACTED]")
    return result


def main(
    argv: Sequence[str] | None = None,
    *,
    source_factory: Callable[[], RepositorySnapshotSource] | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    output = stdout if stdout is not None else sys.stdout
    error_output = stderr if stderr is not None else sys.stderr
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        source = source_factory() if source_factory is not None else None
        result = import_repository_snapshot(
            owner=args.owner,
            repository=args.repository,
            commit_sha=args.commit,
            include_paths=args.include_paths,
            database_path=args.database,
            artifact_store_path=args.artifact_store,
            source=source,
            imported_at=args.imported_at,
        )
        output.write(json.dumps(_result_payload(result), ensure_ascii=False, sort_keys=True) + "\n")
        return 0
    except Exception as exc:
        secrets = (
            os.environ.get("GITHUB_TOKEN", ""),
            os.environ.get("GH_TOKEN", ""),
        )
        payload = {
            "state": "Error",
            "error_type": type(exc).__name__,
            "message": _redact(str(exc), secrets),
            "source_code_executed": False,
            "trust_status_promoted": False,
        }
        error_output.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
