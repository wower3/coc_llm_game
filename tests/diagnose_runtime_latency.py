"""Explicit owned SQL diagnostic. Safe output only; no model or production writes."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
from uuid import uuid4
import httpx
from src_test.domain.game.access import Member
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.session_service import SessionService
from tests.fullchain_support import fullchain_app, live_app
from tests.latency_support import LatencyTrace, TimedHTTP
from tests.settlement_fixtures import seed_settlement_rooms
from tests.test_mysql_director import MySQLDirectorTests


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", required=True)
    parser.add_argument("--pooled", action="store_true")
    args = parser.parse_args()
    target = Path(args.output).resolve()
    if not target.is_relative_to((Path.cwd()/".local/agent_evaluations").resolve()):
        parser.error("diagnostics require private evaluation output")
    if target.exists():
        parser.error("diagnostic output already exists")
    if not args.execute:
        print(json.dumps({"plan_only": True, "storage": "unique_owned_SQL_namespace", "model_calls": 0}))
        return 0
    class OwnedLatency(MySQLDirectorTests):
        pass
    trace = LatencyTrace()
    report = {"verification": "D006_owned_SQL_latency_breakdown", "provider_calls": 0,
        "production_namespace_writes": False, "client_default_timeout_seconds": 15,
        "results": [], "pooled": args.pooled}
    connection_pool = None
    try:
        OwnedLatency.setUpClass()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.with_suffix('.ownership.json').write_text(json.dumps({
            "namespace": OwnedLatency.namespace.prefix, "tables": OwnedLatency.names,
            "purpose": "D006_owned_latency_diagnostic"}, indent=2), encoding="utf-8")
        connection = trace.factory(OwnedLatency.factory, OwnedLatency.namespace)
        if args.pooled:
            from src_test.infrastructure.database.connection_pool import ConnectionPool
            connection_pool = ConnectionPool(connection)
            connection = connection_pool
        def work_factory():
            return MySQLUnitOfWork(connection, namespace=OwnedLatency.namespace)
        prefix = uuid4().hex[:12]+"-"; room = prefix+"room-a"
        with work_factory() as work:
            owner, _, _ = seed_settlement_rooms(work, prefix=prefix, actual=True)
            work.commit()
        passwords = ScryptPasswords(); auth = AuthService(work_factory, passwords)
        login = prefix+"timing"; password = "latency-diagnostic-test-only"
        actor = auth.provision(login, password)
        with work_factory() as work:
            work.members.save(Member(session_id=room, user_id=actor.user_id, role="player"));work.commit()
        rooms = SessionService(work_factory)
        rooms.assign_character(owner, room, "actor-a", actor.user_id)
        with trace.section("login_direct"):
            grant = auth.login(login, password)
        with trace.section("authenticate_direct"):
            auth.authenticate(grant.access_token)
        with trace.section("characters_direct"):
            rooms.my_characters(actor, room)
        observer = fullchain_app(work_factory, passwords, faults=False)
        with live_app(TimedHTTP(observer, trace)) as origin:
            with httpx.Client(base_url=origin, trust_env=False, timeout=15) as client:
                client.headers["Authorization"] = "Bearer "+grant.access_token
                from concurrent.futures import ThreadPoolExecutor
                paths = ("", "/characters", "/members", "/opening")
                def read(suffix):
                    try:
                        response = client.get("/runtime/sessions/"+room+suffix)
                        return {"request": suffix or "/room", "status": response.status_code}
                    except Exception as error:
                        return {"request": suffix or "/room", "error_type": type(error).__name__}
                with ThreadPoolExecutor(max_workers=4) as executor:
                    report["results"] = list(executor.map(read, paths))
    except Exception as error:
        report["error_type"] = type(error).__name__
    finally:
        if connection_pool is not None:
            try:
                connection_pool.close()
            except Exception as error:
                report["pool_close_error_type"] = type(error).__name__
        try:
            OwnedLatency.doClassCleanups()
            report["cleanup_errors"] = len(OwnedLatency.tearDown_exceptions)
            report["owned_namespace_remaining"] = 0 if report["cleanup_errors"] == 0 else None
        except Exception as error:
            report["cleanup_error_type"] = type(error).__name__
        grouped = defaultdict(list)
        for row in trace.rows:
            grouped[(row["phase"], row["operation"])].append(row)
        report["timings"] = [{"phase": phase, "operation": operation, "count": len(rows),
            "seconds_sum": round(sum(r["seconds"] for r in rows), 3),
            "seconds_max": round(max(r["seconds"] for r in rows), 3), "failures": sum(not r["ok"] for r in rows)}
            for (phase, operation), rows in sorted(grouped.items())]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False))
    return 1 if "error_type" in report or report.get("cleanup_errors") else 0


if __name__ == "__main__":
    raise SystemExit(main())
