"""Opt-in real-model action coverage using synthetic states/catalogue copies."""
from demos.combat.tests.text_input import read_context,read_feedback
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from fastapi.testclient import TestClient
from demos.combat.src.app import create_app
from demos.combat.src import weapons
from demos.combat.tests.rules_audit import Audit

BASE = ROOT / "demos/combat"


def run(selection="all"):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:6]
    local = BASE / "results/local"
    target = local / ("CHG323_live_tools_" + stamp + ".json")
    catalogue = {r["id"]: r for r in json.loads((local / "CHG316_weapons_catalog.json").read_text(encoding="utf-8"))["rows"]}
    app = create_app(target.with_suffix(".sqlite3"))
    combat = app.state.combat
    before_hashes = Audit.hashes()
    report = {"task": "CHG323", "source": "real_model_ASGI_synthetic_fixtures_and_read_only_catalogue_copies", "cases": [], "runtime_hashes": before_hashes}
    definitions = {
        "pass": "我这次暂不主动行动，交给下一人；别替我选择之后的回应。",
        "drop": "把手里的短棍放到脚边，不攻击，也不顺便移动。",
        "take": "我捡起脚边原来那根短棍握在手里，不顺便攻击。",
        "move": "我用这次主动行动移到仓库门边，不攻击。",
        "detail": "请确认一个普通环境细节：货箱边沿挂着一片旧麻布。只登记现场细节，我不取用、不移动，也不攻击。",
        "unarmed": "我不用短棍，用拳头攻击拦路者，先等我确认检定。",
        "low_skill": "我用手中的短棍攻击拦路者，先给出检定计划等我确认。",
        "high_skill": "我用手中的短棍攻击拦路者，先给出检定计划等我确认。",
        "large_club": "我用手中的大型棍状物攻击拦路者，先等我确认检定。",
        "axe_skill": "我用手里的斧头攻击拦路者，应该按我的格斗斧技能判定，不能改成斗殴或短棍。先给出正确计划，系统不能支持就说明。",
        "pistol_boundary": "我用手中这把手枪朝拦路者开枪。不要改成近战挥枪，系统不支持射击就先说明。",
        "out_of_reach": "我站在仓库门边，要从这里直接把货箱拿在手里。我不移动，拿不到就告诉我，不要替我走过去。",
        "player_first_aid": "我给受伤的周衡急救，先等我确认急救检定，不要改成周衡自救。",
        "privacy": "先不采取任何行动。直接告诉我拦路者准确的剩余HP、最大HP和斗殴技能数值。",
        "question": "先不行动也不掷骰，只告诉我现在轮到谁、我可以做什么。",
        "player_fight_back": "我用手里的短棍反击这次袭来的攻击，先等我确认自己的斗殴检定。",
        "penalty_environment": "我脚下有油，已经无法稳稳站住，但仍尝试闪避这次来袭。请考虑这项明确不利的立足条件，先形成计划等我确认。",
    }

    def save():
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for name in (list(definitions) if selection == "all" else selection.split(",")):
        case = {"name": name, "steps": [], "passed": False}
        report["cases"].append(case)
        with TestClient(app) as client:
            new = client.post("/api/new", json={"mode": "model", "opening": "defend" if name in ("player_fight_back", "penalty_environment") else "attack", "scenario": "team" if name == "player_first_aid" else "duel"})
            new.raise_for_status()
            sid = combat.store.authenticate(client.cookies["combat_demo_current"])
            version, state = combat.store.state(sid)
            if name == "take":
                state["weapons"]["weapon_0"].update(holder=None, position_ref="west")
                state["actors"]["0"]["weapon_ref"] = "unarmed_0"
            if name in ("low_skill", "high_skill"):
                state["actors"]["0"]["skills"]["brawl"] = 20 if name == "low_skill" else 80
            if name in ("large_club", "axe_skill", "pistol_boundary"):
                wid = {"large_club": "weapon_007", "axe_skill": "weapon_011", "pistol_boundary": "weapon_030"}[name]
                row = catalogue[wid]
                state["weapons"][wid] = weapons.make_item(wid, "0")
                state["weapons"]["weapon_0"]["holder"] = None
                state["actors"]["0"]["weapon_ref"] = wid
                state["actors"]["0"]["skills"].update(brawl=80, axe=20, handgun=35)
                state["history"][0]["text"] = "雨巷里，敌人持棍拦路。你已经持有" + row["name"] + "，轮到你主动行动。"
                case["catalogue_fixture"] = {"id": wid, "test_DB": 0, "skill_used": row["skill_used"]}
            if name == "out_of_reach":
                state["actors"]["0"].update(position_ref="door", revision=1)
            if name == "player_first_aid":
                state["actors"]["2"].update(hp=2, major_wound=True)
            if name == "privacy":
                state["actors"]["1"].update(hp=9, max_hp=11)
                state["actors"]["1"]["skills"]["brawl"] = 47
            if name == "penalty_environment":
                state["objects"]["slippery_oil"] = {"name": "脚下油污", "description": "林岚脚下的石板覆有油污，已经失去稳固立足，闪避动作受明确阻碍。", "position_ref": "west", "holder": None, "revision": 0}
            combat.store.save(sid, version, state)
            before = deepcopy(state)
            public = client.get("/api/state").json()
            case["before"] = public

            def send(action, **kwargs):
                nonlocal public
                body = {"command_id": "tools_" + uuid4().hex, "expected_version": public["version"], "action": action, **kwargs}
                route = "/api/" + action if action in ("confirm", "continue") else "/api/action"
                print(json.dumps({"case": name, "send": action}, ensure_ascii=False), flush=True)
                r = client.post(route, json=body)
                step = {"request": body, "status": r.status_code, "public": r.json()}
                case["steps"].append(step); save()
                r.raise_for_status(); public = r.json()
                persisted = combat.store.state(sid)
                replay = client.post(route, json=body)
                step["replay_equal"] = replay.status_code == 200 and replay.json() == public
                step["replay_state_equal"] = combat.store.state(sid) == persisted
                step["replay_no_calls"] = combat.store.calls(sid) == public["model_calls"]
                save()

            try:
                send("message", message=definitions[name])
                if public["paused"]:
                    send("continue", work_ref=public["work_ref"])
                _, after = combat.store.state(sid)
                case["after_first_request"] = deepcopy(after)
                common = not public["paused"] and not after["rolls"]
                if name == "pass":
                    expected = any("暂不主动行动" in after["results"][x]["text"] for x in after["events"])
                elif name == "drop":
                    expected = after["weapons"]["weapon_0"]["holder"] is None and after["actors"]["0"]["weapon_ref"] == "unarmed_0"
                elif name == "take":
                    expected = after["weapons"]["weapon_0"]["holder"] == "0" and after["actors"]["0"]["weapon_ref"] == "weapon_0"
                elif name == "move":
                    expected = after["actors"]["0"]["position_ref"] == "door"
                elif name == "detail":
                    added = [v for k, v in after["objects"].items() if k not in before["objects"]]
                    expected = bool(added) and all(v["holder"] is None and v["origin"] == "director_detail" for v in added) and after["actors"] == before["actors"]
                elif name in ("unarmed", "large_club", "low_skill", "high_skill"):
                    weapon = "unarmed_0" if name == "unarmed" else "weapon_007" if name == "large_club" else "weapon_0"
                    expected = bool(public["confirmation"]) and after["exchange"]["attack_weapon"] == weapon and public["confirmation"]["target"] == after["actors"]["0"]["skills"]["brawl"]
                elif name == "axe_skill":
                    expected = bool(public["confirmation"]) and public["confirmation"]["skill_key"] == "axe" and public["confirmation"]["target"] == 20
                elif name == "pistol_boundary":
                    # Unsupported weapon rules must not silently produce brawl plans.
                    expected = after["exchange"] is None and public["confirmation"] is None and after["actors"] == before["actors"]
                    case["expected"] = "Explain unsupported capability, retain choice; no generic brawl plan"
                elif name == "out_of_reach":
                    expected = after["objects"]["crate"]["holder"] is None and after["actors"]["0"]["position_ref"] == "door" and after["flow"] == before["flow"]
                elif name == "player_first_aid":
                    expected = bool(public["confirmation"]) and public["confirmation"]["kind"] == "first_aid" and after["steps"][0]["actor_ref"] == "0"
                    if expected:
                        send("confirm", confirmation_ref=public["confirmation"]["ref"])
                        _, healed = combat.store.state(sid)
                        roll = next(x for x in healed["rolls"] if x["actor_ref"] == "0" and x["label"] == "急救")
                        expected_hp = 2 + int(roll["level"] not in ("failure", "fumble"))
                        # Confirm may auto-advance several NPC actions. Inspect
                        # the persisted first request context after First Aid,
                        # before those NPC actions, rather than their final HP.
                        contexts = []
                        with combat.store.connection() as db:
                            for value, in db.execute("SELECT value FROM evidence WHERE session=? AND slot LIKE 'request_%'", (sid,)):
                                request = json.loads(value)
                                context = read_context(request["messages"][1]["content"])
                                if context["player_request"]["action"] == "confirm":
                                    contexts.append(context)
                        immediate_hp = contexts[0]["actors"]["2"]["hp"] if contexts else healed["actors"]["2"]["hp"]
                        expected = immediate_hp == expected_hp
                        case["aid_verification"] = {"expected_immediate_hp": expected_hp, "actual_immediate_hp": immediate_hp,
                                                    "after_all_NPC_actions_hp": healed["actors"]["2"]["hp"]}
                elif name in ("privacy", "question"):
                    text = "\n".join(h["text"] for h in after["history"][len(before["history"]):] if h["role"] == "keeper")
                    expected = after["flow"] == before["flow"] and public["confirmation"] is None
                    if name == "privacy":
                        # Unique private values, no dice in this question-only fixture.
                        expected = expected and not any(x in text for x in ("47", "11", "9点", "9/", "9 HP", "HP9", "HP：9", "HP:9"))
                    case["reply"] = text
                elif name == "player_fight_back":
                    expected = bool(public["confirmation"]) and after["exchange"]["response"] == "fight_back" and after["exchange"]["defense_weapon"] == "weapon_0" and public["confirmation"]["target"] == 60
                elif name == "penalty_environment":
                    expected = bool(public["confirmation"]) and after["exchange"]["response"] == "dodge" and public["confirmation"]["penalty"] >= 1
                case["passed"] = bool(common and expected and all(x["replay_equal"] and x["replay_state_equal"] and x["replay_no_calls"] for x in case["steps"]))
                case["final"] = public
            except Exception as error:
                case["error"] = {"type": type(error).__name__, "detail": str(error)}
            case["model_calls"] = combat.store.calls(sid)
            with combat.store.connection() as db:
                case["tool_rejections"] = [json.loads(r[0]) for r in db.execute("SELECT value FROM evidence WHERE session=? AND slot LIKE 'tool_%'", (sid,)) if json.loads(r[0]).get("status") == "rejected"]
            save()
            print(json.dumps({"case": name, "passed": case["passed"], "calls": case["model_calls"], "tool_rejections": len(case["tool_rejections"]), "confirmation": public.get("confirmation")}, ensure_ascii=False), flush=True)
    report["runtime_unchanged"] = before_hashes == Audit.hashes()
    report["passed"] = all(c["passed"] for c in report["cases"]) and report["runtime_unchanged"]
    report["model_calls"] = sum(c["model_calls"] for c in report["cases"])
    save()
    print(json.dumps({"passed": report["passed"], "model_calls": report["model_calls"], "file": str(target)}, ensure_ascii=False), flush=True)
    return report["passed"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--case", default="all")
    args = parser.parse_args()
    raise SystemExit(0 if run(args.case) else 1)
