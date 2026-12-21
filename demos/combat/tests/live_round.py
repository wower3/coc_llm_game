"""Opt-in one-round real-model exercise through the unchanged ASGI API.

The only fixture change is initial/max HP20 for all four participants, before
any action. Real randomness, prompts, rules, and model configuration stay intact.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from fastapi.testclient import TestClient
from demos.combat.src.app import create_app
from demos.combat.src.contracts import VERSION

BASE = ROOT / "demos/combat"


def source_hashes():
    paths = [*(BASE / "catalogue").glob("*.py"),*(BASE / "catalogue/data").glob("*.json"),*(BASE / "src").rglob("*.py"), BASE / "src/flow.cjs",
             BASE / "prompts/director.md", BASE / "fixtures/alley.json", BASE / "fixtures/weapons.json", BASE / "package.json", BASE / "package-lock.json"]
    return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}


def audit(initial, final):
    """Check observed whole-round invariants independently of narrative text."""
    declarations, exchanges, damage = [], [], Counter()
    names = {a["name"]: k for k, a in final["actors"].items()}
    expected_damage = None
    for ref in final["events"]:
        event = final["results"][ref]
        if ref.endswith("_declaration"):
            who = next(k for name, k in names.items() if event["text"].startswith(name + "向"))
            declarations.append(who)
        rolls = event["rolls"]
        if len(rolls) == 2 and rolls[0]["label"] == "攻击":
            assert expected_damage is None, "Previous hit has not applied its damage"
            attacker, defender = rolls
            rank = {"critical": 5, "extreme": 4, "hard": 3, "regular": 2, "failure": 0, "fumble": 0}
            for r in rolls:
                value, target = r["value"], r["target"]
                level = ("critical" if value == 1 else
                         "fumble" if value == 100 or (target < 50 and value >= 96) else
                         "extreme" if value <= target // 5 else
                         "hard" if value <= target // 2 else
                         "regular" if value <= target else "failure")
                assert r["level"] == level, "Wrong success level"
                candidates = [10 * t + r["units"] or 100 for t in r["tens"]]
                assert candidates == r["candidates"]
                assert value == (max(candidates) if r["penalty"] else min(candidates))
            ar, dr = rank[attacker["level"]], rank[defender["level"]]
            if defender["label"] == "闪避":
                source = attacker if ar > 0 and ar > dr else None
            else:
                source = attacker if ar > 0 and ar >= dr else defender if dr > ar else None
            target = defender if source is attacker else attacker
            expected_damage = (source["actor_ref"], target["actor_ref"],
                               source is attacker and source["level"] in ("extreme", "critical")) if source else None
            exchanges.append({"attacker": attacker, "defender": defender,
                              "damage_by": source["actor_ref"] if source else None})
        if rolls and rolls[0]["label"] in ("伤害", "固定最大伤害"):
            r = rolls[0]
            assert expected_damage is not None, "Damage without a successful exchange"
            source, target, fixed = expected_damage
            assert r["actor_ref"] == source and r["fixed"] == fixed
            assert event["text"].startswith(final["actors"][source]["name"] + "对" + final["actors"][target]["name"] + "造成")
            if fixed:
                assert r["value"] == 6 and r["groups"] == []
            else:
                assert r["value"] == sum(g["sign"] * sum(g["values"]) for g in r["groups"])
                assert all(1 <= v <= g["faces"] for g in r["groups"] for v in g["values"])
            damage[target] += r["value"]
            expected_damage = None
    checks = {
        "four_actors_declare_once_in_dex_order": declarations == initial["flow"]["G"]["order"],
        "four_exchanges_completed": len(exchanges) == 4 and expected_damage is None,
        "round_advanced_exactly_once": initial["flow"]["G"]["round"] == 1 and final["flow"]["G"]["round"] == 2,
        "player_gets_next_action": final["flow"]["ctx"]["currentPlayer"] == "0" and final["work"] is None,
        "no_unfinished_exchange_or_confirmation": final["exchange"] is None and not final["steps"],
        "responses_reset_for_next_round": all(a["defenses"] == 0 for a in final["actors"].values()),
        "all_still_active": all(a["status"] == "active" for a in final["actors"].values()),
        "hp_matches_actual_damage": all(a["hp"] == initial["actors"][k]["hp"] - damage[k] for k, a in final["actors"].items()),
    }
    return checks, exchanges, dict(damage)


def run():
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:6]
    local = BASE / "results/local"
    target = local / ("CHG323_round_" + stamp + ".json")
    db_path = target.with_suffix(".sqlite3")
    report = {"task": "CHG-317", "protocol": VERSION,
              "source": "real_model_real_randomness_ASGI_HTTP_synthetic_HP20_fixture",
              "fixture": "Team, attack opening, HP/maxHP20 only before actions; no forced dice or outcomes",
              "source_hashes_before": source_hashes(), "steps": [], "passed": False}

    def save():
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    app = create_app(db_path)
    combat = app.state.combat
    with TestClient(app) as client:
        report["health"] = client.get("/healthz").json()
        r = client.post("/api/new", json={"mode": "model", "opening": "attack", "scenario": "team"})
        r.raise_for_status()
        sid = combat.store.authenticate(client.cookies["combat_demo_current"])
        version, state = combat.store.state(sid)
        for a in state["actors"].values():
            a.update(hp=20, max_hp=20)
        combat.store.save(sid, version, state)
        _, initial = combat.store.state(sid)
        report["initial_internal"] = initial
        public = client.get("/api/state").json()

        def send(action, **kwargs):
            nonlocal public
            before_version, before = combat.store.state(sid)
            body = {"command_id": "round_" + uuid4().hex, "expected_version": public["version"], "action": action, **kwargs}
            route = "/api/" + action if action in ("confirm", "modify", "continue") else "/api/action"
            print(json.dumps({"send": action, "round": public["round"], "confirmation": public["confirmation"]}, ensure_ascii=False), flush=True)
            response = client.post(route, json=body)
            step = {"request": body, "http_status": response.status_code, "public": response.json()}
            report["steps"].append(step)
            save()
            response.raise_for_status()
            public = response.json()
            after_version, after = combat.store.state(sid)
            step["new_events"] = [after["results"][e] for e in after["events"][len(before["events"]):]]
            step["new_history"] = after["history"][len(before["history"]):]
            step["no_premature_rolls"] = action != "message" or (public["confirmation"] is not None and len(after["rolls"]) == len(before["rolls"]))
            replay = client.post(route, json=body)
            step["replay_equal"] = replay.status_code == 200 and replay.json() == public
            step["replay_preserves_full_state"] = combat.store.state(sid) == (after_version, after)
            step["replay_no_calls"] = combat.store.calls(sid) == public["model_calls"]
            step["no_enemy_stat_fields"] = all(not any(k in a for k in ("hp", "max_hp", "brawl", "dodge", "con", "dex")) for a in public["actors"] if a["id"] != "0")
            if action == "confirm":
                assert body["confirmation_ref"] == combat.engine.confirmation(before)["ref"]
                step["matches_current_confirmation"] = True
            print(json.dumps({"received": action, "round": public["round"], "calls": public["model_calls"],
                              "paused": public["paused"], "new_events": [e["text"] for e in step["new_events"]]}, ensure_ascii=False), flush=True)
            save()

        try:
            responses = 0
            send("message", message="我用手里的短棍攻击第一名拦路者；周衡请自行应对另一人。只先处理我的这次行动，涉及我的下一项决定时等我选择。")
            for _ in range(24):
                if public["round"] == 2 and public["allowed"] == ["attack", "pass"] and not public["paused"]:
                    break
                assert not public["conflict_ended"], "Fixture ended before a full round"
                if public["paused"]:
                    send("continue", work_ref=public["work_ref"])
                elif public["confirmation"]:
                    send("confirm", confirmation_ref=public["confirmation"]["ref"])
                elif "dodge" in public["allowed"]:
                    responses += 1
                    send("message", message="我借身边货箱的遮挡闪避这一棍，先等我确认检定。" if responses == 1 else "这一击我用手里的短棍反击，等我确认检定。")
                else:
                    raise AssertionError("Unexpected decision before completing the first round")
            _, final = combat.store.state(sid)
            report["final_internal"] = final
            report["final_public"] = public
            checks, exchanges, damage = audit(initial, final)
            checks.update({
                "no_premature_player_rolls": all(s["no_premature_rolls"] for s in report["steps"]),
                "all_replays_preserve_results_and_calls": all(s["replay_equal"] and s["replay_preserves_full_state"] and s["replay_no_calls"] for s in report["steps"]),
                "enemy_stats_not_exposed": all(s["no_enemy_stat_fields"] for s in report["steps"]),
                "runtime_and_prompt_unchanged": report["source_hashes_before"] == source_hashes(),
            })
            report.update(checks=checks, exchanges=exchanges, damage_received=damage,
                          model_calls=combat.store.calls(sid), passed=all(checks.values()))
            with combat.store.connection() as db:
                tool_rows = db.execute("SELECT value FROM evidence WHERE session=? AND slot LIKE 'tool_%'", (sid,)).fetchall()
                report["tool_rejections"] = [json.loads(x[0]) for x in tool_rows if json.loads(x[0]).get("status") == "rejected"]
                report["call_statuses"] = dict(db.execute("SELECT status,count(*) FROM model_calls WHERE session=? GROUP BY status", (sid,)).fetchall())
        except Exception as error:
            report["error"] = {"type": type(error).__name__, "detail": str(error)}
        save()
    print(json.dumps({"passed": report["passed"], "calls": report.get("model_calls"),
                      "checks": report.get("checks"), "result_file": str(target), "error": report.get("error")}, ensure_ascii=False), flush=True)
    return report["passed"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", required=True)
    parser.parse_args()
    raise SystemExit(0 if run() else 1)
