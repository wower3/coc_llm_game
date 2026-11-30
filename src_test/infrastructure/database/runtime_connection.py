"""Lazy connection factory for the new runtime; no implicit migration."""

from collections.abc import Callable

import pymysql

from src_test.config.settings import DatabaseSettings


def mysql_connection_factory(settings: DatabaseSettings, *, read_timeout: int = 10) -> Callable[[], pymysql.Connection]:
    settings.require_connection()
    if type(read_timeout) is not int or not 1 <= read_timeout <= 300:
        raise ValueError("read timeout must be between 1 and 300 seconds")

    def connect() -> pymysql.Connection:
        return pymysql.connect(
            host=settings.host, port=settings.port, user=settings.user,
            password=settings.password, database=settings.database,
            charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor,
            autocommit=False, connect_timeout=5, read_timeout=read_timeout, write_timeout=10,
        )

    return connect
