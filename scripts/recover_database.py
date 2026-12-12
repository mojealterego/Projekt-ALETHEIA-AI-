from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import sys


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from aletheia.infrastructure.sqlite import SQLiteEvidenceRepository  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Przywraca zweryfikowaną migawkę SQLite do nowej ścieżki bez migracji "
            "i bez nadpisywania istniejących plików."
        )
    )
    parser.add_argument("--backup", required=True, help="Ścieżka do pliku kopii SQLite")
    parser.add_argument("--destination", required=True, help="Nowa ścieżka dla przywróconej bazy")
    args = parser.parse_args()

    try:
        restored = SQLiteEvidenceRepository.restore_snapshot_from_backup(
            args.backup, args.destination
        )
        connection = sqlite3.connect(f"file:{restored.as_posix()}?mode=ro", uri=True)
        try:
            schema_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            integrity = connection.execute("PRAGMA integrity_check").fetchone()
        finally:
            connection.close()
        if integrity is None or integrity[0] != "ok":
            raise RuntimeError("przywrócona baza nie przeszła integrity_check")
        print(
            json.dumps(
                {
                    "status": "restored",
                    "destination": str(restored),
                    "schema_version": schema_version,
                    "integrity_check": "ok",
                    "migration_applied": False,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 0
    except (OSError, RuntimeError, sqlite3.Error, ValueError) as exc:
        print(
            json.dumps(
                {"status": "error", "error": str(exc)},
                ensure_ascii=False,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
