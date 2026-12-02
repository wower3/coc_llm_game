"""Write one turn's evidence to a UTF-8 file (console codepage mangles Chinese)."""

import json
import os
import sqlite3
import sys

# Relative paths below (.local/) assume the repository root, wherever this is launched.
os.chdir(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))
sys.path[0] = os.getcwd()
from src_test.config.settings import DatabaseSettings
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory

prefix, turn, out = sys.argv[1], sys.argv[2], sys.argv[3]
db = DatabaseSettings("127.0.0.1", 3306, os.environ["COC_PLAYTEST_DB_USER"],
                      os.environ["COC_PLAYTEST_DB_PASSWORD"], "coc_db")
ns = RuntimeNamespace(prefix)
lines = []
with mysql_connection_factory(db)() as conn:
    cur = conn.cursor()
    cur.execute(f"SELECT message,status,result_state_version FROM {ns.table('turns')} WHERE turn_id=%s", (turn,))
    row = cur.fetchone()
    lines.append(f"turn {turn} status={row['status']} v={row['result_state_version']}")
    lines.append(f"player: {row['message']}")
    cur.execute(f"SELECT payload FROM {ns.table('game_events')} WHERE turn_id=%s AND category='world_change'", (turn,))
    row = cur.fetchone()
    receipt = json.loads(row["payload"]) if row else None
    if receipt:
        proposal = receipt["proposal"]
        lines.append(f"ending_flag: {proposal.get('ending_flag')}")
        lines.append(f"steps: {[s['kind'] for s in proposal.get('steps', [])]}")
        lines.append(f"review: {receipt['review']['verdict']} | {receipt['review'].get('reason','')[:200]}")
        lines.append("facts: " + (proposal.get("fact_summary") or ""))
    cur.execute(f"SELECT entity_id,payload FROM {ns.table('state_records')} WHERE namespace='director' AND entity_id LIKE 'director-%%'")
    for row in cur.fetchall():
        body = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
        if body.get("turn_id") == turn:
            lines.append("source_excerpt_ids: " + json.dumps(body.get("exposure", {}).get("source_excerpt_ids")))
            break
    cur.execute(f"SELECT payload FROM {ns.table('outbox')} WHERE JSON_EXTRACT(payload,'$.turn_id')=%s", (turn,))
    for row in cur.fetchall():
        body = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
        lines.append("\n=== narration ===\n" + body.get("text", ""))
path = f".local/test_results/playtest/coc_db-{prefix}/turns.sqlite3"
if os.path.exists(path):
    conn = sqlite3.connect(path)
    for role, request, response in conn.execute("SELECT role,request,response FROM calls WHERE turn_id=? ORDER BY id", (turn,)):
        lines.append(f"\n=== call {role} ===")
        if role == "semantic_review":
            lines.append("packet has ending section: " + str("导演判定本轮收尾" in request))
            lines.append("packet has ending text: " + str("收尾要落在可观察的结果上" in request))
        lines.append("request bytes: " + str(len(request)))
        lines.append((response or "")[:1500])
open(out, "w", encoding="utf-8").write("\n".join(lines))
print("wrote", out)
