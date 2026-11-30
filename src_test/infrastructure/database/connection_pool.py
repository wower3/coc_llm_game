"""Bounded exclusive connection leases; never replay a business operation."""
import os
from threading import Condition
from time import monotonic


class PoolUnavailable(RuntimeError):
    pass


class ConnectionPool:
    def __init__(self, factory, *, size=8, wait_seconds=2, idle_seconds=30, lifetime_seconds=300, clock=monotonic):
        if type(size) is not int or not 1 <= size <= 32:
            raise ValueError("invalid connection pool size")
        for value in (wait_seconds, idle_seconds, lifetime_seconds):
            if isinstance(value, bool) or not isinstance(value, (float, int)) or not 0 < value <= 600:
                raise ValueError("invalid connection pool timing")
        self.factory, self.size, self.wait_seconds = factory, size, wait_seconds
        self.idle_seconds, self.lifetime_seconds, self.clock = idle_seconds, lifetime_seconds, clock
        self.condition, self.idle, self.total = Condition(), [], 0
        self.closed, self.pid = False, os.getpid()

    @staticmethod
    def _dispose(connection):
        try:
            connection.close()
        except Exception:
            pass

    def _drop(self, connection):
        self._dispose(connection)
        with self.condition:
            self.total -= 1
            self.condition.notify()

    def __call__(self):
        if os.getpid() != self.pid:
            raise PoolUnavailable("connection pool belongs to another process")
        deadline = self.clock() + self.wait_seconds
        while True:
            item, create = None, False
            with self.condition:
                if self.closed:
                    raise PoolUnavailable("connection pool is closed")
                if self.idle:
                    item = self.idle.pop()
                elif self.total < self.size:
                    self.total += 1
                    create = True
                else:
                    remaining = deadline - self.clock()
                    if remaining <= 0:
                        raise PoolUnavailable("connection pool wait expired")
                    self.condition.wait(remaining)
                    continue
            if item is not None:
                connection, born, returned = item
                now = self.clock()
                if now-returned >= self.idle_seconds or now-born >= self.lifetime_seconds:
                    self._drop(connection)
                    continue
                try:
                    connection.ping(reconnect=False)
                except Exception:
                    self._drop(connection)
                    continue
            elif create:
                try:
                    connection = self.factory()
                    born = self.clock()
                except Exception:
                    with self.condition:
                        self.total -= 1
                        self.condition.notify()
                    raise
            with self.condition:
                closed = self.closed
            if closed:
                self._drop(connection)
                raise PoolUnavailable("connection pool is closed")
            return ConnectionLease(self, connection, born)

    def _return(self, connection, born, broken):
        with self.condition:
            discard = broken or self.closed or self.clock()-born >= self.lifetime_seconds
            if not discard:
                self.idle.append((connection, born, self.clock()))
                self.condition.notify()
        if discard:
            self._drop(connection)

    def close(self):
        if os.getpid() != self.pid:
            return
        with self.condition:
            self.closed = True
            idle, self.idle = self.idle, []
            self.condition.notify_all()
        for connection, _, _ in idle:
            self._drop(connection)


class ConnectionLease:
    def __init__(self, pool, connection, born):
        self.pool, self.connection, self.born = pool, connection, born
        self.closed, self.broken, self.dirty = False, False, False

    def _check(self):
        if self.closed or os.getpid() != self.pool.pid:
            raise PoolUnavailable("connection lease is closed")

    def _call(self, name, *args, **kwargs):
        self._check()
        if name == "begin":
            self.dirty = True
        try:
            result = getattr(self.connection, name)(*args, **kwargs)
        except Exception:
            self.broken = True
            raise
        if name in ("commit", "rollback"):
            self.dirty = False
        return result

    def autocommit(self, value):
        if value is not False:
            raise ValueError("pooled runtime connections require explicit transactions")
        return self._call("autocommit", value)

    def begin(self):
        return self._call("begin")

    def commit(self):
        return self._call("commit")

    def rollback(self):
        return self._call("rollback")

    def cursor(self, *args, **kwargs):
        self._check()
        return LeaseCursor(self, self._call("cursor", *args, **kwargs))

    def close(self):
        if self.closed:
            return
        if os.getpid() != self.pool.pid:
            self.closed = True
            return
        error = None
        try:
            if self.dirty and not self.broken:
                self.rollback()
        except Exception as caught:
            self.broken = True
            error = caught
        finally:
            self.closed = True
            self.pool._return(self.connection, self.born, self.broken)
        if error is not None:
            raise error


class LeaseCursor:
    def __init__(self, lease, cursor):
        self.lease, self.cursor = lease, cursor

    def __enter__(self):
        self.lease._check()
        self.cursor.__enter__()
        return self

    def __exit__(self, *args):
        return self.cursor.__exit__(*args)

    def __getattr__(self, name):
        self.lease._check()
        value = getattr(self.cursor, name)
        if not callable(value):
            return value
        def call(*args, **kwargs):
            self.lease._check()
            if name in ("execute", "executemany", "callproc"):
                self.lease.dirty = True
            try:
                return value(*args, **kwargs)
            except Exception:
                self.lease.broken = True
                raise
        return call
