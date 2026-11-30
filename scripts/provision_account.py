"""Create one operator-managed account; passwords only through a hidden prompt."""

import argparse
from dataclasses import replace
from getpass import getpass
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src_test.config.settings import load_settings
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService


def main():
    parser = argparse.ArgumentParser(description="在已迁移的明确数据库中建立一个用户账号")
    parser.add_argument("--database", required=True)
    parser.add_argument("--table-prefix", default="coc_")
    parser.add_argument("--login", required=True)
    args = parser.parse_args()
    try:
        namespace = RuntimeNamespace(args.table_prefix)
        password = getpass("密码（12—256 个字符）: ")
        if password != getpass("再次输入密码: "):
            raise ValueError("password confirmation does not match")
        config = replace(load_settings().database, database=args.database)
        factory = mysql_connection_factory(config)
        service = AuthService(lambda: MySQLUnitOfWork(factory, namespace=namespace), ScryptPasswords())
        principal = service.provision(args.login, password)
        print(json.dumps({"created": True, "user_id": principal.user_id}))
        return 0
    except Exception as error:
        print(json.dumps({"created": False, "error_type": type(error).__name__}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
