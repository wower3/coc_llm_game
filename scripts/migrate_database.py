"""Inspect or apply runtime migrations against an explicitly selected database."""

import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src_test.config.settings import load_settings
from src_test.infrastructure.database.migrations import MigrationRunner
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, help="Existing target database; no implicit default")
    parser.add_argument("--table-prefix", default="coc_", help="Validated application-owned table namespace")
    parser.add_argument("--apply", action="store_true", help="Apply migrations; default is read-only status")
    args = parser.parse_args()
    try:
        namespace = RuntimeNamespace(args.table_prefix)
        settings = replace(load_settings().database, database=args.database)
        runner = MigrationRunner(mysql_connection_factory(settings), namespace=namespace)
        applied = runner.apply() if args.apply else ()
        print(json.dumps({"applied_now": list(applied), "migrations": runner.status()}, ensure_ascii=True))
        return 0
    except Exception as exc:
        # Avoid connection credentials, SQL payloads and private records in CLI errors.
        print(json.dumps({"error_type": type(exc).__name__, "migration_completed": False}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
