"""Isolated SQLite authority: operation receipts, private work, real dice."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3
from uuid import uuid4
from .contracts import DemoError, MAX_CALLS

def packed(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

def fingerprint(value):
    return hashlib.sha256(packed(value).encode()).hexdigest()

class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, token TEXT UNIQUE NOT NULL,
                version INTEGER NOT NULL, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS commands(session TEXT,id TEXT,fingerprint TEXT NOT NULL,
                request TEXT NOT NULL,status TEXT NOT NULL,response TEXT, PRIMARY KEY(session,id));
            CREATE TABLE IF NOT EXISTS evidence(session TEXT,slot TEXT,shape TEXT,value TEXT NOT NULL,
                PRIMARY KEY(session,slot));
            CREATE TABLE IF NOT EXISTS model_calls(id INTEGER PRIMARY KEY,session TEXT,work TEXT,
                segment INTEGER,status TEXT,input_tokens INTEGER,output_tokens INTEGER);
            """)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, state):
        token, sid = secrets.token_urlsafe(32), uuid4().hex
        with self.connection() as db:
            db.execute("INSERT INTO sessions VALUES(?,?,0,?)", (sid, hashlib.sha256(token.encode()).hexdigest(), packed(state)))
        return sid, token

    def authenticate(self, token):
        with self.connection() as db:
            row = db.execute("SELECT id FROM sessions WHERE token=?", (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
        if not row:
            raise DemoError("请开始一场新的演练。", 401)
        return row["id"]

    def state(self, sid):
        with self.connection() as db:
            row = db.execute("SELECT version,payload FROM sessions WHERE id=?", (sid,)).fetchone()
        if not row:
            raise DemoError("找不到这场演练。", 404)
        return row["version"], json.loads(row["payload"])

    def receipt(self, sid, command):
        with self.connection() as db:
            row = db.execute("SELECT * FROM commands WHERE session=? AND id=?", (sid, command.command_id)).fetchone()
        if row and row["fingerprint"] != fingerprint(command.model_dump()):
            raise DemoError("同一操作编号不能用于不同内容。")
        if row and row["status"] == "complete":
            return json.loads(row["response"])
        return None

    def begin(self, sid, command):
        with self.connection() as db:
            db.execute("INSERT OR IGNORE INTO commands VALUES(?,?,?,?,?,NULL)",
                (sid, command.command_id, fingerprint(command.model_dump()), packed(command.model_dump()), "pending"))

    @staticmethod
    def _has_evidence(db, sid, slot):
        return db.execute("SELECT 1 FROM evidence WHERE session=? AND slot=?", (sid,slot)).fetchone() is not None

    def has_evidence(self, sid, slot):
        with self.connection() as db:
            return self._has_evidence(db,sid,slot)

    def save(self, sid, version, state, *, complete=None, cancel_ref=None):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            # Another writer may have committed the roll after the card was read.
            if cancel_ref is not None and self._has_evidence(db,sid,cancel_ref):
                raise DemoError("already_resolved：骰点已保存，请继续结算，不能撤销。")
            updated = db.execute("UPDATE sessions SET version=version+1,payload=? WHERE id=? AND version=?",
                (packed(state), sid, version))
            if updated.rowcount != 1:
                raise DemoError("状态已经变化；请重新读取，没有重复结算。")
            if complete:
                ids, response = complete
                for cid in ids:
                    db.execute("UPDATE commands SET status='complete',response=? WHERE session=? AND id=?",
                        (packed(response), sid, cid))
        return version + 1

    def once(self, sid, slot, shape, generate):
        # Generate only inside the write reservation. The evidence is committed
        # before exposing it; a failed state commit reuses exactly this result.
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT shape,value FROM evidence WHERE session=? AND slot=?", (sid, slot)).fetchone()
            if row:
                if row["shape"] != fingerprint(shape):
                    raise DemoError("已有执行证据与计划不一致，已停止此步骤。")
                return json.loads(row["value"])
            value = generate()
            db.execute("INSERT INTO evidence VALUES(?,?,?,?)", (sid, slot, fingerprint(shape), packed(value)))
            return value

    def start_call(self, sid, work):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            used = db.execute("SELECT COUNT(*) FROM model_calls WHERE session=? AND work=? AND segment=?",
                (sid, work["id"], work["segment"])).fetchone()[0]
            if used >= MAX_CALLS:
                raise DemoError("本段已使用24次模型调用，进度已保存，可以继续处理。", 429)
            return db.execute("INSERT INTO model_calls(session,work,segment,status) VALUES(?,?,?,'started')",
                (sid, work["id"], work["segment"])).lastrowid

    def end_call(self, key, result=None):
        with self.connection() as db:
            db.execute("UPDATE model_calls SET status=?,input_tokens=?,output_tokens=? WHERE id=?",
                ("returned" if result is not None else "failed", getattr(result, "input_tokens", None),
                 getattr(result, "output_tokens", None), key))

    def calls(self, sid):
        with self.connection() as db:
            return db.execute("SELECT COUNT(*) FROM model_calls WHERE session=?", (sid,)).fetchone()[0]

    def last_input_tokens(self, sid, work_id):
        with self.connection() as db:
            row = db.execute("SELECT input_tokens FROM model_calls WHERE session=? AND work=? "
                             "AND status='returned' ORDER BY id DESC LIMIT 1", (sid, work_id)).fetchone()
        return (row[0] or 0) if row else 0
