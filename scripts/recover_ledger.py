from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = PROJECT_ROOT / "src"
if str(SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOURCE_ROOT))

from aletheia.infrastructure.migration_backup import (  # noqa: E402
    inspect_pre_migration_backup,
    restore_pre_migration_backup,
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inspect or restore an exact pre-migration ALETHEIA SQLite backup."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    inspect = commands.add_parser("inspect", help="Verify a backup and print its manifest.")
    inspect.add_argument("backup", type=Path, help="Backup SQLite file.")

    restore = commands.add_parser(
        "restore", help="Restore the exact old schema to a new path; never overwrites."
    )
    restore.add_argument("backup", type=Path, help="Verified pre-migration SQLite backup.")
    restore.add_argument("destination", type=Path, help="New destination file that must not exist.")
    return parser


def main(arguments: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    options = parser.parse_args(arguments)
    try:
        if options.command == "inspect":
            manifest = inspect_pre_migration_backup(options.backup)
            print(json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2))
            return 0
        restored = restore_pre_migration_backup(options.backup, options.destination)
        manifest = inspect_pre_migration_backup(options.backup)
        print(
            json.dumps(
                {
                    "restored_path": str(restored),
                    "restored_schema_version": manifest["source_schema_version"],
                    "migration_target_version": manifest["target_schema_version"],
                    "automatic_migration": False,
                    "next_step": "Inspect the restored database before opening it with ALETHEIA.",
                },
                ensure_ascii=False,
                sort_keys=True,
                indent=2,
            )
        )
        return 0
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Recovery operation failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
