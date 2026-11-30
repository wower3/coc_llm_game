"""Read-only, redacted environment diagnostics. No model API is invoked."""

import argparse
import ast
import importlib
from importlib import metadata
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]


def collect_baseline(*, database: bool = False) -> dict:
    dependencies = {}
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, expected = line.split("==", 1)
        try:
            installed = metadata.version(name)
        except metadata.PackageNotFoundError:
            installed = None
        dependencies[name] = {"expected": expected, "installed": installed,
                              "matches": installed == expected}

    syntax_errors = []
    source_files = sorted((ROOT / "src_test").rglob("*.py"))
    for path in source_files:
        try:
            ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        except SyntaxError as exc:
            syntax_errors.append({"file": path.relative_to(ROOT).as_posix(),
                                  "line": exc.lineno, "error_type": type(exc).__name__})

    imports = {}
    for name in ("fastapi", "langchain.agents", "langchain.agents.middleware",
                 "langgraph.checkpoint.memory", "langchain_openai", "pymysql"):
        try:
            importlib.import_module(name)
            imports[name] = "passed"
        except Exception as exc:
            imports[name] = type(exc).__name__

    report = {"python": sys.version.split()[0], "dependencies": dependencies,
              "parsed_source_files": len(source_files), "syntax_errors": syntax_errors,
              "imports": imports, "database": {"status": "not_requested"}}
    if database:
        sys.path.insert(0, str(ROOT))
        conn = None
        try:
            from src_test.config.settings import load_settings
            import pymysql

            settings = load_settings().database
            settings.require_connection()
            conn = pymysql.connect(
                host=settings.host, port=settings.port, user=settings.user,
                password=settings.password, database=settings.database,
                connect_timeout=3, read_timeout=3, write_timeout=3, autocommit=False,
            )
            with conn.cursor() as cursor:
                cursor.execute("START TRANSACTION READ ONLY")
                cursor.execute("SELECT 1")
                if cursor.fetchone()[0] != 1:
                    raise RuntimeError("Unexpected read-only probe result")
                cursor.execute(
                    "SELECT TABLE_NAME FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA = %s AND TABLE_NAME IN ('players','skills','chinese_name')",
                    (settings.database,),
                )
                tables = sorted(row[0] for row in cursor.fetchall())
            conn.rollback()
            report["database"] = {"status": "passed", "legacy_tables_present": tables}
        except Exception as exc:
            report["database"] = {"status": "unavailable", "error_type": type(exc).__name__}
        finally:
            if conn is not None:
                conn.close()
    report["passed"] = (
        all(item["matches"] for item in dependencies.values()) and not syntax_errors
        and all(value == "passed" for value in imports.values())
        and (not database or report["database"]["status"] == "passed")
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", action="store_true", help="Opt in to a read-only database probe")
    args = parser.parse_args()
    report = collect_baseline(database=args.database)
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
