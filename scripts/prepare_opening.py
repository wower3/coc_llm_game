"""Validate by default; trusted, explicitly reviewed opening preparation is opt-in."""

import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src_test.domain.game.access import Principal
from src_test.domain.game.opening import OpeningSpec


def main(argv=None, *, service_factory=None):
    parser = argparse.ArgumentParser(description="校验开局快照；显式受信准备后由房主在正式入口确认版本")
    parser.add_argument("file", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--operator-reviewed", action="store_true", help="操作员已审核快照内容及角色来源归属")
    parser.add_argument("--database")
    parser.add_argument("--table-prefix", default="coc_")
    parser.add_argument("--owner")
    parser.add_argument("--session")
    args = parser.parse_args(argv)
    try:
        if args.file.stat().st_size > 200000:
            raise ValueError("snapshot file is too large")
        spec = OpeningSpec.model_validate_json(args.file.read_text(encoding="utf-8"))
        if not args.apply:
            print(json.dumps({"valid_schema":True, "prepared":False, "source_and_room_checks":"not_run"}))
            return 0
        if not all((args.operator_reviewed, args.database, args.owner, args.session)):
            raise ValueError("apply requires explicit database, owner, session and operator review")
        if service_factory is None:
            from src_test.config.settings import load_settings
            from src_test.infrastructure.database.namespace import RuntimeNamespace
            from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
            from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
            from src_test.service.opening_service import OpeningService
            namespace = RuntimeNamespace(args.table_prefix)
            connection = mysql_connection_factory(replace(load_settings().database, database=args.database))
            service = OpeningService(lambda: MySQLUnitOfWork(connection, namespace=namespace))
        else:
            service = service_factory(args)
        plan = service.prepare(Principal(user_id=args.owner), args.session, spec)
        print(json.dumps({"prepared":True, "plan_id":plan.plan_id, "content_hash":plan.content_hash,
                          "initialized":False}))
        return 0
    except Exception as error:
        print(json.dumps({"prepared":False, "error_type":type(error).__name__}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
