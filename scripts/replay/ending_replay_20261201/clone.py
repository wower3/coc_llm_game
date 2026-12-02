"""Copy a running PDF-trial room into a fresh instance, cut back to an earlier turn.

The source room is pinned to the release it started with; a newer release cannot be
imported into it. This script builds a throw-away instance that carries the same
history up to `--cutoff`, re-signed to the current release, so one more turn can be
played against the new package. The source namespace is never written to.
"""

import argparse
import json
import os
import sys
from uuid import uuid4

# Relative paths below (.local/, scenarios/) assume the repository root, wherever this is launched.
os.chdir(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))
sys.path[0] = os.getcwd()

from src_test.config.settings import DatabaseSettings
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory

TEXT_COLUMNS = {
    "game_events": ("payload",),
    "state_records": ("payload",),
    "outbox": ("payload",),
    "checks": ("request", "outcome"),
    "confirmations": ("private_payload",),
    "scenario_releases": ("payload",),
}
KEYS = {
    "game_events": ("sequence",),
    "state_records": ("session_id", "namespace", "entity_id"),
    "outbox": ("sequence",),
    "checks": ("session_id", "turn_id", "check_id"),
    "confirmations": ("session_id", "request_id"),
    "scenario_releases": ("release_id",),
}


def tables(cur, prefix):
    cur.execute("SHOW TABLES LIKE %s", (prefix + "%",))
    return sorted(list(row.values())[0] for row in cur.fetchall())


def scalar(cur, sql, parameters=()):
    cur.execute(sql, parameters)
    row = cur.fetchone()
    return list(row.values())[0] if row else None


def build(cur, source, target, cutoff, revert_to):
    src, dst = RuntimeNamespace(source), RuntimeNamespace(target)
    for table in tables(cur, source):
        cur.execute(f"DROP TABLE IF EXISTS {dst.table(table.replace(source, ''))}")
    for table in tables(cur, source):
        cur.execute(f"CREATE TABLE {dst.table(table.replace(source, ''))} LIKE {table}")

    old_binding = None
    cur.execute(f"SELECT * FROM {src.table('session_bindings')}")
    rows = cur.fetchall()
    if len(rows) != 1:
        raise SystemExit("source must hold exactly one session binding")
    old_binding = rows[0]

    new_release = None
    cur.execute(f"SELECT * FROM {src.table('scenario_releases')} WHERE release_id=%s", (old_binding["release_id"],))
    old_release = cur.fetchone()

    # Everything is copied row for row; only turn-scoped rows are cut back.
    for table in tables(cur, source):
        name = table.replace(source, "")
        if table in (src.table("game_events"),):
            cur.execute(f"INSERT INTO {dst.table(name)} SELECT * FROM {table} WHERE state_version<=%s", (cutoff,))
        elif table in (src.table("turns"),):
            cur.execute(f"INSERT INTO {dst.table(name)} SELECT * FROM {table} "
                        f"WHERE (result_state_version IS NULL AND expected_state_version<%s) OR result_state_version<=%s",
                        (cutoff, cutoff))
        elif table in (src.table("outbox"),):
            cur.execute(f"INSERT INTO {dst.table(name)} SELECT * FROM {table} "
                        f"WHERE JSON_EXTRACT(payload,'$.state_version')<=%s", (cutoff,))
        elif table in (src.table("auth_sessions"),):
            continue
        else:
            cur.execute(f"INSERT INTO {dst.table(name)} SELECT * FROM {table}")
    # Jobs stay for the turns that survive: the feed resolves each message through
    # its narration and publication job, so dropping them hides the whole history.
    cur.execute(f"DELETE FROM {dst.table('jobs')} WHERE turn_id NOT IN (SELECT turn_id FROM {dst.table('turns')})")
    return old_binding, old_release, src, dst


def current_release(cur, prefix):
    """The release already imported by the newest trial instance."""
    cur.execute(f"SELECT * FROM {RuntimeNamespace(prefix).table('scenario_releases')}")
    rows = cur.fetchall()
    if len(rows) != 1:
        raise SystemExit(f"expected exactly one release in {prefix}")
    return rows[0]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--cutoff", type=int, required=True)
    parser.add_argument("--current", required=True, help="namespace already holding the release to re-sign to")
    parser.add_argument("--revert-location", default=None)
    args = parser.parse_args()

    db = DatabaseSettings("127.0.0.1", 3306, os.environ["COC_PLAYTEST_DB_USER"],
                          os.environ["COC_PLAYTEST_DB_PASSWORD"], "coc_db")
    factory = mysql_connection_factory(db)
    with factory() as conn:
        cur = conn.cursor()
        old_binding, old_release, src, dst = build(cur, args.source, args.target, args.cutoff, args.revert_location)
        newest = current_release(cur, args.current)
        payload = newest["payload"] if isinstance(newest["payload"], dict) else json.loads(newest["payload"])
        release_id = "pdf-trial-" + uuid4().hex
        payload.update(release_id=release_id, imported_by_user_id=old_binding["owner_user_id"])
        new_hash = payload["bundle_hash"]

        cur.execute(f"DELETE FROM {dst.table('scenario_releases')}")
        cur.execute(f"INSERT INTO {dst.table('scenario_releases')} (release_id,imported_by_user_id,scenario_id,"
                    f"scenario_version,bundle_hash,published_at,payload) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                    (release_id, old_binding["owner_user_id"], payload["bundle"]["definition"]["scenario_id"],
                     payload["bundle"]["definition"]["version"], new_hash, newest["published_at"],
                     json.dumps(payload, ensure_ascii=False)))
        cur.execute(f"UPDATE {dst.table('session_bindings')} SET release_id=%s,bundle_hash=%s,"
                    f"scenario_version=%s,rules_version=%s",
                    (release_id, new_hash, payload["bundle"]["definition"]["version"], old_binding["rules_version"]))
        cur.execute(f"UPDATE {dst.table('sessions')} SET state_version=%s,scenario_version=%s",
                    (args.cutoff, payload["bundle"]["definition"]["version"]))
        cur.execute(f"UPDATE {dst.table('room_turns')} SET active_turn_id=NULL")

        # Re-sign every stored body that pinned the old release identity.
        replacements = {old_binding["bundle_hash"]: new_hash, old_binding["release_id"]: release_id}
        for table, columns in TEXT_COLUMNS.items():
            cur.execute(f"SELECT * FROM {dst.table(table)}")
            rows = cur.fetchall()
            for row in rows:
                keys = KEYS[table]
                for column in columns:
                    body = row[column]
                    if body is None:
                        continue
                    text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
                    patched = text
                    for before, after in replacements.items():
                        patched = patched.replace(before, after)
                    if patched == text:
                        continue
                    cur.execute(f"UPDATE {dst.table(table)} SET {column}=%s WHERE " +
                                " AND ".join(f"{key}=%s" for key in keys),
                                [patched, *(row[key] for key in keys)])

        if args.revert_location:
            cur.execute(f"SELECT payload,version FROM {dst.table('state_records')} WHERE namespace='character'")
            row = cur.fetchone()
            body = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
            body["current"]["location_id"] = args.revert_location
            cur.execute(f"UPDATE {dst.table('state_records')} SET payload=%s WHERE namespace='character'",
                        (json.dumps(body, ensure_ascii=False),))

        # The per-game copy pins the authored package; a release that changed any
        # material must replace it while keeping the only fields allowed to drift.
        definition = payload["bundle"]["definition"]
        cur.execute(f"SELECT payload FROM {dst.table('state_records')} WHERE namespace='director' "
                    f"AND entity_id='scenario-copy'")
        row = cur.fetchone()
        copy = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
        cur.execute(f"SELECT turn_id FROM {dst.table('turns')}")
        kept = {r["turn_id"] for r in cur.fetchall()}
        for key, scene in definition["scenes"].items():
            scene["visited"] = bool(copy["decomposition"]["scenes"].get(key, {}).get("visited", False))
        copy.update(decomposition=definition, source_bundle_hash=new_hash,
                    source_scenario_version=definition["version"],
                    audits=[a for a in copy.get("audits", []) if a.get("turn_id") in kept])
        cur.execute(f"UPDATE {dst.table('state_records')} SET payload=%s WHERE namespace='director' "
                    f"AND entity_id='scenario-copy'", (json.dumps(copy, ensure_ascii=False),))

        remaining = scalar(cur, f"SELECT COUNT(*) FROM {dst.table('game_events')} WHERE payload LIKE %s",
                           (f"%{old_binding['bundle_hash']}%",))
        leftovers = scalar(cur, f"SELECT COUNT(*) FROM {dst.table('state_records')} WHERE payload LIKE %s",
                          (f"%{old_binding['release_id']}%",))
        summary = {
            "source": args.source, "target": args.target, "cutoff": args.cutoff,
            "old_release": old_binding["release_id"], "old_hash": old_binding["bundle_hash"],
            "new_release": release_id, "new_hash": new_hash,
            "tables": {table.replace(args.target, ""): scalar(cur, f"SELECT COUNT(*) FROM {table}")
                       for table in tables(cur, args.target)},
            "events_with_old_hash": remaining, "records_with_old_release": leftovers,
        }
        cur.connection.commit()
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
