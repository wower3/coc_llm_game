"""Read back what one replay turn actually did: material reads, flag, review, narration."""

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

ROOM = "room-8b38b2c7980049089862e98d70151f06"


def recordings(prefix):
    path = f".local/test_results/playtest/coc_db-{prefix}/turns.sqlite3"
    return sqlite3.connect(path) if os.path.exists(path) else None


def main():
    prefix = sys.argv[1]
    turn = sys.argv[2] if len(sys.argv) > 2 else None
    db = DatabaseSettings("127.0.0.1", 3306, os.environ["COC_PLAYTEST_DB_USER"],
                          os.environ["COC_PLAYTEST_DB_PASSWORD"], "coc_db")
    ns = RuntimeNamespace(prefix)
    with mysql_connection_factory(db)() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT turn_id, status, message, result_state_version FROM {ns.table('turns')} "
                    f"ORDER BY created_at DESC LIMIT 3")
        turns = cur.fetchall()
        for row in turns:
            print("turn", row["turn_id"], row["status"], "v", row["result_state_version"], "|", row["message"][:40])
        turn = turn or turns[0]["turn_id"]
        cur.execute(f"SELECT payload FROM {ns.table('game_events')} WHERE turn_id=%s AND category='world_change'", (turn,))
        row = cur.fetchone()
        if row:
            data = json.loads(row["payload"])
            proposal = data["proposal"]
            print("receipt ending_flag:", proposal.get("ending_flag"))
            print("facts:", proposal.get("fact_summary"))
            print("verdict:", data["review"]["verdict"], "|", data["review"].get("reason", "")[:120])
            print("disclosures:", len(proposal.get("disclosures", [])), "steps:", [s["kind"] for s in proposal.get("steps", [])])
        cur.execute(f"SELECT entity_id, payload FROM {ns.table('state_records')} WHERE namespace='director' "
                    f"AND entity_id LIKE 'director-%%'")
        for row in cur.fetchall():
            body = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
            if body.get("turn_id") == turn:
                print("director exposure excerpts:", body.get("exposure", {}).get("source_excerpt_ids"))
                break
        cur.execute(f"SELECT payload FROM {ns.table('outbox')} WHERE JSON_EXTRACT(payload,'$.turn_id')=%s", (turn,))
        for row in cur.fetchall():
            body = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
            print("narration:", body.get("text", "")[:700].replace("\n", " "))
    conn = recordings(prefix)
    if conn is None:
        print("no recordings")
        return
    print("\n--- model calls for", turn)
    for role, request, response in conn.execute(
            "SELECT role, request, response FROM calls WHERE turn_id=? ORDER BY id", (turn,)):
        print(f"[{role}] request {len(request)}B")
        for needle in ("read_scenario", "ending", "ending_flag"):
            if needle in request:
                print(f"   request contains {needle}")
        if role != "narrator" and response:
            print("   response:", response[:400].replace("\n", " "))


if __name__ == "__main__":
    main()
