"""Save, verify and derive isolated scene playtests without changing the source room."""
import argparse
import getpass
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.savepoint_storage import (SavepointError, SavepointStore, clone_options, clone_savepoint,
    file_hash, require, snapshot_database)
from src_test.service.harness import versions


STORE = ROOT / ".local/test_results/savepoints"
STORAGE = ROOT / ".local/test_results/playtest"

# Savepoints live on the v31 storage line, which every version from 31 up
# shares; the choices follow the version table rather than a frozen pair.
SAVEPOINT_VERSIONS = tuple(range(31, versions.CURRENT_DIRECTOR_VERSION + 1))


def database_factory(args):
    import pymysql
    user = args.db_user or os.environ.get("COC_PLAYTEST_DB_USER")
    password = os.environ.get("COC_PLAYTEST_DB_PASSWORD")
    require(bool(user), "database_user_required")
    if not password and sys.stdin.isatty():
        password = getpass.getpass("本机测试数据库密码（不会显示或写入存档）：")
    require(bool(password), "database_password_environment_required")
    return lambda: pymysql.connect(host="127.0.0.1", port=args.mysql_port, user=user, password=password,
        database=args.database, charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=5, read_timeout=30, write_timeout=30)


def parser():
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("--database", default="coc_db")
    command.add_argument("--mysql-port", type=int, default=3306)
    command.add_argument("--db-user", help="Defaults to COC_PLAYTEST_DB_USER; password is never a CLI argument.")
    commands = command.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="List and verify sealed savepoints; no database required.")
    verify = commands.add_parser("verify", help="Verify a savepoint, default alias or short ID; no database required.")
    verify.add_argument("savepoint", nargs="?", default="default")
    use = commands.add_parser("use-default", help="Explicitly change the default test-start savepoint.")
    use.add_argument("savepoint")
    save = commands.add_parser("save", help="Capture an idle isolated scene instance; existing IDs cannot be overwritten.")
    save.add_argument("--instance", required=True)
    save.add_argument("--id", required=True, dest="savepoint")
    save.add_argument("--label", required=True)
    save.add_argument("--harness-version", type=int, choices=SAVEPOINT_VERSIONS, required=True,
                      help="Declare the source service version; this does not change the running service.")
    save.add_argument("--thinking-mode", choices=("provider_default", "disabled"), default="provider_default")
    save.add_argument("--budget-multiplier", type=int, choices=(1, 2), default=2)
    save.add_argument("--relaxed-budget", action=argparse.BooleanOptionalAction, default=True)
    save.add_argument("--director-runtime-knowledge", action=argparse.BooleanOptionalAction, default=False)
    save.add_argument("--director-memory", action=argparse.BooleanOptionalAction, default=False)
    save.add_argument("--director-knowledge-sharing", action=argparse.BooleanOptionalAction, default=False)
    save.add_argument("--expected-version", type=int)
    save.add_argument("--set-default", action="store_true", help="Explicit opt-in; saving alone never changes the default.")
    clone = commands.add_parser("clone", help="Restore into a fresh sp-prefixed scene instance; no game/model calls.")
    clone.add_argument("savepoint", nargs="?", default="default")
    clone.add_argument("--instance", required=True, help="New instance beginning with sp, e.g. spcase01.")
    clone.add_argument("--port", type=int, default=15800)
    clone.add_argument("--harness-version", type=int, choices=SAVEPOINT_VERSIONS, help="Default: saved reference version.")
    return command


def run(args, store=None, factory=None):
    import re
    require(bool(re.fullmatch(r"[A-Za-z0-9_]{1,64}", args.database)), "invalid_database_name")
    require(1 <= args.mysql_port <= 65535, "invalid_mysql_port")
    store = store or SavepointStore(STORE)
    if args.command == "list": return {"savepoints": store.list()}
    if args.command == "verify":
        manifest, _ = store.verify(args.savepoint)
        return {"verified": manifest["savepoint_id"], "label": manifest["label"], "position": manifest["position"]}
    if args.command == "use-default": return {"default_savepoint": store.set_default(args.savepoint)}
    if args.command == "clone":
        return clone_savepoint(store, args.savepoint, factory=factory or database_factory(args), database=args.database,
            instance=args.instance, storage_root=STORAGE, harness_version=args.harness_version, port=args.port,
            mysql_port=args.mysql_port)
    config = {"name": args.instance, "director_semantic_version": args.harness_version,
        "budget_multiplier": args.budget_multiplier, "thinking_mode": args.thinking_mode,
        "relaxed_budget": args.relaxed_budget, "director_runtime_knowledge_mounted": args.director_runtime_knowledge,
        "director_memory_mounted": args.director_memory, "director_knowledge_sharing_mounted": args.director_knowledge_sharing,
        "director_investigator_value_tool": True}
    options = clone_options({"source_instance": config}, instance=args.instance)
    directory = STORAGE / (args.database + "-" + options["prefix"])
    require(directory.is_dir() and (directory / "turns.sqlite3").is_file(), "source_storage_missing")
    factory = factory or database_factory(args)
    saved = snapshot_database(factory, options["prefix"])
    room = saved["tables"]["sessions"]["rows"][0]["session_id"]
    reference = {"source_instance": config, "configuration_origin": "operator-declared launch flags",
        "runtime_hashes": {str(path.relative_to(ROOT)).replace("\\", "/"): file_hash(path)
            for group in ("src_test", "scripts", "tests", "scenarios") for path in (ROOT / group).rglob("*")
            if path.is_file() and "__pycache__" not in path.parts and path.suffix in (".py", ".mjs", ".js", ".md", ".json", ".html", ".css")}}
    manifest = store.capture(args.savepoint, args.label, snapshot=lambda: snapshot_database(factory, options["prefix"]),
        capture_file=directory / "turns.sqlite3", source={"database": args.database, "prefix": options["prefix"],
        "session_id": room, "instance": args.instance}, reference=reference, expected_version=args.expected_version)
    if args.set_default: store.set_default(args.savepoint)
    return {"saved": manifest["savepoint_id"], "position": manifest["position"], "default_changed": args.set_default}


def main(argv=None):
    try:
        result = run(parser().parse_args(argv))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception as error:
        # Never include connection messages, credentials, SQL rows or private narrative in diagnostics.
        print(json.dumps({"error": error.code if isinstance(error, SavepointError) else type(error).__name__,
                          "completed": False}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
