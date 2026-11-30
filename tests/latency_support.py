"""Opt-in diagnostic wrappers. Retain only fixed labels, counts and durations."""
from contextlib import contextmanager
from contextvars import ContextVar
from collections import defaultdict
from threading import Lock
from time import monotonic


class LatencyTrace:
    def __init__(self):
        self.phase = ContextVar("latency_phase", default="setup")
        self.rows = []
        self.lock = Lock()
        self._next_transaction = 0
        self._active = {}
        self._owners = {}
        self._transactions = []
        self._overlaps = []

    def begin_transaction(self):
        with self.lock:
            self._next_transaction += 1
            key = self._next_transaction
            self._active[key] = {'id': key, 'phase': self.phase.get(), 'started': monotonic(),
                'first_lock': None, 'rooms': set(), 'operations': defaultdict(int)}
            return key

    def lock_attempt(self, key, room):
        with self.lock:
            return tuple(owner for owner in self._owners.get(room, ()) if owner != key)

    def executed(self, key, operation, *, room=None, owners=(), seconds=0, ok=True):
        with self.lock:
            current = self._active.get(key)
            if current is None:
                return
            current['operations'][operation] += 1
            if operation != 'room_lock':
                return
            if owners:
                self._overlaps.append({'requesting_transaction': key,
                    'observed_owner_transactions': owners, 'phase': current['phase'],
                    'statement_seconds': round(seconds, 6), 'obtained': bool(ok)})
            if ok and room is not None:
                current['rooms'].add(room)
                if current['first_lock'] is None:
                    current['first_lock'] = monotonic()
                self._owners.setdefault(room, set()).add(key)

    def end_transaction(self, key, operation):
        with self.lock:
            current = self._active.pop(key, None)
            if current is None:
                return
            now = monotonic()
            self._transactions.append({'id': key, 'phase': current['phase'], 'end': operation,
                'seconds': round(now-current['started'], 6),
                'room_lock_to_end_seconds': round(now-current['first_lock'], 6) if current['first_lock'] is not None else None,
                'operations': dict(current['operations'])})
            for room in current['rooms']:
                owners = self._owners.get(room, set())
                owners.discard(key)
                if not owners:
                    self._owners.pop(room, None)

    def transaction_report(self):
        with self.lock:
            return {'transactions': list(self._transactions), 'lock_overlaps': list(self._overlaps)}

    def add(self, operation, started, *, ok=True):
        with self.lock:
            if len(self.rows) >= 10000:
                raise RuntimeError("diagnostic event budget exceeded")
            self.rows.append({"phase": self.phase.get(), "operation": operation,
                "seconds": round(monotonic()-started, 6), "ok": bool(ok)})

    @contextmanager
    def section(self, name):
        token = self.phase.set(name)
        started = monotonic()
        try:
            yield
        finally:
            self.add("section", started)
            self.phase.reset(token)

    def factory(self, factory, namespace):
        def connect():
            started = monotonic()
            try:
                connection = factory()
            except Exception:
                self.add("connect", started, ok=False)
                raise
            self.add("connect", started)
            return TimedConnection(connection, self, namespace)
        return connect

    def summary(self):
        grouped = defaultdict(list)
        with self.lock:
            for row in self.rows:
                grouped[(row['phase'], row['operation'])].append(row)
        return [{'phase': phase, 'operation': operation, 'count': len(rows),
            'seconds_sum': round(sum(r['seconds'] for r in rows), 3),
            'seconds_max': round(max(r['seconds'] for r in rows), 3),
            'failures': sum(not r['ok'] for r in rows)}
            for (phase, operation), rows in sorted(grouped.items())]


class TimedConnection:
    def __init__(self, connection, trace, namespace):
        self.connection, self.trace, self.namespace = connection, trace, namespace
        self.transaction = None

    def __getattr__(self, name):
        target = getattr(self.connection, name)
        if name not in ("autocommit", "begin", "commit", "rollback", "close"):
            return target
        def call(*args, **kwargs):
            started = monotonic()
            try:
                result = target(*args, **kwargs)
            except Exception:
                self.trace.add(name, started, ok=False)
                if name in ('commit', 'rollback', 'close'):
                    self.trace.end_transaction(self.transaction, name+'_failed')
                    self.transaction = None
                raise
            self.trace.add(name, started)
            if name == 'begin':
                self.transaction = self.trace.begin_transaction()
            elif name in ('commit', 'rollback', 'close'):
                self.trace.end_transaction(self.transaction, name)
                self.transaction = None
            return result
        return call

    def cursor(self, *args, **kwargs):
        return TimedCursor(self.connection.cursor(*args, **kwargs), self.trace, self.namespace, self)


class TimedCursor:
    def __init__(self, cursor, trace, namespace, connection):
        self.cursor, self.trace, self.namespace = cursor, trace, namespace
        self.connection = connection

    def __enter__(self):
        self.cursor.__enter__()
        return self

    def __exit__(self, *args):
        return self.cursor.__exit__(*args)

    def __getattr__(self, name):
        return getattr(self.cursor, name)

    def execute(self, statement, *args, **kwargs):
        upper = statement.upper()
        operation = "sql_other"
        if upper.lstrip().startswith("SELECT"):
            operation = "select"
            if "FOR UPDATE" in upper:
                operation = "select_for_update"
                if self.namespace.table("sessions").upper() in upper:
                    operation = "room_lock"
        elif upper.lstrip().startswith(("INSERT", "UPDATE", "DELETE")):
            operation = "write"
        elif upper.lstrip().startswith('START TRANSACTION'):
            operation = 'begin_snapshot'
        started = monotonic()
        parameters = args[0] if args else kwargs.get('args', ())
        room = parameters[0] if operation == 'room_lock' and isinstance(parameters, (tuple, list)) and parameters else None
        owners = self.trace.lock_attempt(self.connection.transaction, room) if room is not None else ()
        try:
            result = self.cursor.execute(statement, *args, **kwargs)
        except Exception:
            self.trace.add(operation, started, ok=False)
            self.trace.executed(self.connection.transaction, operation, room=room, owners=owners,
                seconds=monotonic()-started, ok=False)
            raise
        self.trace.add(operation, started)
        if operation == 'begin_snapshot':
            self.connection.transaction = self.trace.begin_transaction()
        self.trace.executed(self.connection.transaction, operation, room=room, owners=owners,
            seconds=monotonic()-started)
        return result


class TimedHTTP:
    def __init__(self, app, trace):
        self.app, self.trace = app, trace

    def close(self):
        close = getattr(self.app, 'close', None)
        if close is not None:
            close()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        suffix = scope["path"].rsplit("/", 1)[-1]
        category = suffix if suffix in ("login", "me", "characters", "members", "opening", "dossier", "turn", "feed", "events", "entry-view", "play-view", "history", "commands", "confirmations", "ack", "offer") else "room_or_other"
        token = self.trace.phase.set("http_" + category)
        started = monotonic()
        try:
            await self.app(scope, receive, send)
        finally:
            self.trace.add("http_total", started)
            self.trace.phase.reset(token)
