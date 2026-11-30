"""Scoped client metadata only: never credentials, receipt tokens or story text."""

from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import os
import sqlite3

from src_test.domain.scenario.preparation import digest
from .sse import ClientFeedError


APPLICATION_ID = 0x434F4346


def scope_key(server, user_id, session_id):
    return digest([server, user_id, session_id])


class MemoryJournal:
    def __init__(self, *, max_entries=10000):
        self.scopes, self.held, self.max_entries = {}, set(), max_entries

    @contextmanager
    def lock(self, scope):
        if scope in self.held:
            raise ClientFeedError("feed_consumer_busy")
        self.held.add(scope)
        try:
            yield
        finally:
            self.held.remove(scope)

    def cursor(self, scope):
        return self.scopes.get(scope, {}).get("cursor")

    def stage(self, scope, key, fingerprint):
        stream = self.scopes.setdefault(scope, {"cursor":None, "items":{}})
        item = stream["items"].get(key)
        if item and item["fingerprint"] != fingerprint:
            raise ClientFeedError("feed_message_identity_conflict")
        if item is None:
            if len(stream["items"]) >= self.max_entries:
                raise ClientFeedError("feed_journal_capacity")
            item = {"fingerprint":fingerprint, "handled":False, "confirmed":False}
            stream["items"][key] = item
        return dict(item)

    def handled(self, scope, key):
        self.scopes[scope]["items"][key]["handled"] = True

    def confirm(self, scope, key):
        stream, item = self.scopes[scope], self.scopes[scope]["items"][key]
        if not item["handled"]:
            raise ClientFeedError("feed_not_handled")
        if not item["confirmed"]:
            stream["cursor"] = key
            item["confirmed"] = True


class SQLiteJournal:
    def __init__(self, path, *, max_entries=10000):
        self.path, self.max_entries = Path(path).resolve(), max_entries
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self._connect() as connection:
                app_id = connection.execute("PRAGMA application_id").fetchone()[0]
                tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if app_id not in (0, APPLICATION_ID) or (app_id == 0 and tables):
                    raise ClientFeedError("feed_journal_not_owned")
                if app_id == APPLICATION_ID and (tables != {"feed_streams", "feed_items"}
                        or connection.execute("PRAGMA user_version").fetchone()[0] != 1):
                    raise ClientFeedError("feed_journal_version")
                connection.execute(f"PRAGMA application_id={APPLICATION_ID}")
                connection.execute("PRAGMA user_version=1")
                connection.execute("CREATE TABLE IF NOT EXISTS feed_streams (scope TEXT PRIMARY KEY,cursor_id TEXT)")
                connection.execute("CREATE TABLE IF NOT EXISTS feed_items (scope TEXT NOT NULL,message_id TEXT NOT NULL,"
                    "fingerprint TEXT NOT NULL,handled INTEGER NOT NULL DEFAULT 0,confirmed INTEGER NOT NULL DEFAULT 0,"
                    "PRIMARY KEY(scope,message_id))")
        except sqlite3.Error:
            raise ClientFeedError("feed_journal_unavailable") from None

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=5)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @contextmanager
    def lock(self, scope):
        # OS locks release on process death; no network/consumer transaction is
        # held in SQLite. Other users/rooms use distinct lock files.
        path = self.path.with_name(self.path.name + "." + sha256(scope.encode()).hexdigest() + ".lock")
        with path.open("a+b") as file:
            if file.seek(0, 2) == 0:
                file.write(b"0")
                file.flush()
            file.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise ClientFeedError("feed_consumer_busy") from None
            try:
                yield
            finally:
                file.seek(0)
                if os.name == "nt":
                    msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(file.fileno(), fcntl.LOCK_UN)

    def cursor(self, scope):
        with self._connect() as connection:
            row = connection.execute("SELECT cursor_id FROM feed_streams WHERE scope=?", (scope,)).fetchone()
            return row[0] if row else None

    def stage(self, scope, key, fingerprint):
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT OR IGNORE INTO feed_streams(scope) VALUES (?)", (scope,))
            row = connection.execute("SELECT fingerprint,handled,confirmed FROM feed_items WHERE scope=? AND message_id=?", (scope,key)).fetchone()
            if row is not None:
                if row[0] != fingerprint:
                    raise ClientFeedError("feed_message_identity_conflict")
                return {"fingerprint":row[0], "handled":bool(row[1]), "confirmed":bool(row[2])}
            count = connection.execute("SELECT COUNT(*) FROM feed_items WHERE scope=?", (scope,)).fetchone()[0]
            if count >= self.max_entries:
                raise ClientFeedError("feed_journal_capacity")
            connection.execute("INSERT INTO feed_items(scope,message_id,fingerprint) VALUES (?,?,?)", (scope,key,fingerprint))
            return {"fingerprint":fingerprint, "handled":False, "confirmed":False}

    def handled(self, scope, key):
        with self._connect() as connection:
            if connection.execute("UPDATE feed_items SET handled=1 WHERE scope=? AND message_id=?", (scope,key)).rowcount != 1:
                raise ClientFeedError("feed_journal_missing_entry")

    def confirm(self, scope, key):
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT handled,confirmed FROM feed_items WHERE scope=? AND message_id=?", (scope,key)).fetchone()
            if row is None or not row[0]:
                raise ClientFeedError("feed_not_handled")
            if not row[1]:
                connection.execute("UPDATE feed_items SET confirmed=1 WHERE scope=? AND message_id=?", (scope,key))
                connection.execute("UPDATE feed_streams SET cursor_id=? WHERE scope=?", (key,scope))
