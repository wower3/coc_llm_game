"""Bounded reconnects before any application operation, only in real tests."""

import sys
import time

import pymysql


def connection_attempts(factory, *, attempts=3, sleeper=time.sleep):
    def connect():
        for attempt in range(attempts):
            try:
                return factory()
            except pymysql.OperationalError as error:
                code = error.args[0] if error.args else None
                if code not in (2003, 2013) or attempt + 1 == attempts:
                    raise
                print(f"MySQL test connection failed ({code}); reconnect {attempt + 1}/{attempts - 1}",
                      file=sys.stderr)
                sleeper(1)
    return connect
