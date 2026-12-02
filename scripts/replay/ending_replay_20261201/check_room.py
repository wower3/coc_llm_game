import json, os, sys
os.chdir(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))
sys.path[0] = os.getcwd()
from src_test.config.settings import DatabaseSettings
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
db = DatabaseSettings("127.0.0.1", 3306, os.environ["COC_PLAYTEST_DB_USER"], os.environ["COC_PLAYTEST_DB_PASSWORD"], "coc_db")
factory = mysql_connection_factory(db)
for prefix in sys.argv[1:]:
    ns = RuntimeNamespace(prefix)
    with factory() as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT session_id,state_version,scenario_version FROM {ns.table('sessions')}")
        s = cur.fetchone()
        cur.execute(f"SELECT bundle_hash,release_id,scenario_id,scenario_version FROM {ns.table('session_bindings')}")
        b = cur.fetchone()
        cur.execute(f"SELECT COUNT(*) n FROM {ns.table('turns')}")
        turns = cur.fetchone()["n"]
        cur.execute(f"SELECT MAX(state_version) v FROM {ns.table('game_events')}")
        v = cur.fetchone()["v"]
        cur.execute(f"SELECT payload FROM {ns.table('state_records')} WHERE entity_id='scenario-copy'")
        copy = json.loads(cur.fetchone()["payload"])
        cur.execute(f"SELECT payload FROM {ns.table('state_records')} WHERE namespace='character'")
        loc = json.loads(cur.fetchone()["payload"])["current"]["location_id"]
        print(prefix)
        print("  session", s["session_id"], "v", s["state_version"], "pkg", s["scenario_version"])
        print("  binding", b["bundle_hash"][:12], b["release_id"], b["scenario_version"])
        print("  turns", turns, "max event v", v, "copy hash", copy["source_bundle_hash"][:12], "loc", loc)
