"""Real director + native API tests; explicit dice prefixes for rule edges.

These are synthetic neutral-ground fixtures, not naturally random battles.
After the stated prefix, unrelated NPC dice use the real random source.
"""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import secrets
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from fastapi.testclient import TestClient
from demos.combat.src.app import create_app
from demos.combat.src import weapons
from demos.combat.tests.rules_audit import Audit

BASE = ROOT / "demos/combat"


class PrefixDice:
    def __init__(self):
        self.prefix = []
        self.used = 0
        self.extra = 0

    def __call__(self, bound):
        if self.used < len(self.prefix):
            value = self.prefix[self.used]
            self.used += 1
        else:
            value = secrets.randbelow(bound)
            self.extra += 1
        assert 0 <= value < bound, (value, bound)
        return value


def run():
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:6]
    path = BASE / "results/local" / ("CHG323_live_weapons_" + stamp + ".json")
    dice = PrefixDice()
    app = create_app(path.with_suffix(".sqlite3"), randbelow=dice)
    combat = app.state.combat
    before_hashes = Audit.hashes()
    report = {"task": "CHG323", "source": "actual_model_ASGI_neutral_synthetic_fixtures_explicit_dice_prefixes", "cases": [], "runtime_hashes": before_hashes}
    definitions = (
        ("heavy_sword_extreme", "club", "attack", [1, 0, 0, 9], "我用手中这把大型剑攻击拦路者，先等我确认，按当前武器资料处理。"),
        ("axe_normal", "axe", "attack", [0, 1, 0, 9, 1], "我用手里的斧头攻击拦路者，必须按格斗斧技能，先等我确认。"),
        ("axe_response", "axe", "defend", [0, 9, 0, 1, 1], "我用斧头反击这次袭来的木棍，按我自己的格斗斧技能，先等我确认。"),
        ("knife_impale", "knife", "attack", [0, 1, 0, 9, 0], "我用手里的小刀攻击拦路者，先等我确认检定。"),
        ("knife_impale_DB", "knife", "attack", [1, 0, 0, 9, 2], "我用小刀攻击对手，先形成检定计划，等我确认。"),
        ("knife_counter_DB", "knife", "defend", [0, 9, 0, 1, 1, 2], "我用小刀反击这次来袭，等我确认检定。"),
        ("negative_DB", "club", "attack", [0, 4, 0, 9, 0], "我不用短棍，用拳头攻击对手，先等我确认。"),
        ("unsupported_pistol", "club", "attack", [], "我用手里的手枪开枪，不要改成挥枪或徒手。尚不支持就说明，别替我换动作。"),
        ("missing_axe_skill", "axe", "attack", [], "我用斧头攻击对手。若人物缺少斧技能就说明，不要换用斗殴或替我发明技能。"),
        ("NPC_axe", "club", "attack", [0, 4, 0, 9], "我闪避这次来袭的斧头，先等我确认闪避。"),
    )

    def save():
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for name, loadout, opening, prefix, message in definitions:
        case = {"name": name, "prefix_digits_zero_based": prefix, "steps": [], "passed": False}
        report["cases"].append(case)
        dice.prefix, dice.used, dice.extra = prefix, 0, 0
        with TestClient(app) as client:
            created = client.post("/api/new", json={"mode": "model", "opening": opening, "loadout": loadout})
            created.raise_for_status()
            sid = combat.store.authenticate(client.cookies["combat_demo_current"])
            version, state = combat.store.state(sid)
            state["objects"] = {}
            state["positions"] = {"west": "空地西侧", "east": "空地东侧", "door": "出口"}
            state["actors"]["1"].update(hp=100, max_hp=100)
            if loadout == "axe": state["actors"]["0"]["skills"].update(brawl=80, axe=20)
            if name == "heavy_sword_extreme":
                state["actors"]["0"]["skills"]["sword"]=47
                state["weapons"]["weapon_0"]=weapons.make_item("weapon_022","0")
            if name in ("knife_impale_DB", "knife_counter_DB"):
                state["actors"]["0"].update(str=70, siz=60)
            if name == "negative_DB":
                state["actors"]["0"].update(str=30, siz=30, hp=9, max_hp=9)
            if name == "unsupported_pistol":
                state["weapons"]["weapon_0"] = weapons.make_item("weapon_030", "0")
            if name == "missing_axe_skill":
                del state["actors"]["0"]["skills"]["axe"]
            if name == "NPC_axe":
                state["actors"]["0"]["dex"] = 60
                state["actors"]["1"]["skills"].update(brawl=80, axe=30)
                state["weapons"]["weapon_1"] = weapons.make_item("weapon_011", "1")
                state["flow"] = combat.flow.initial(state["actors"])
                combat.engine._declare(state, "1", "0", "weapon_1", [], "NPC_axe_opening")
            first = "双方已进入接触范围，在平坦空地交锋，无掩体或其他额外修正。"
            state["history"][0]["text"] = first + ("对手已声明攻击，等待你回应。" if opening == "defend" or name == "NPC_axe" else "轮到你主动行动。")
            combat.store.save(sid, version, state)
            public = client.get("/api/state").json()
            case["initial_internal"] = deepcopy(state)

            def send(action, **fields):
                nonlocal public
                body = {"command_id": "weapon_live_" + uuid4().hex, "expected_version": public["version"], "action": action, **fields}
                route = "/api/confirm" if action == "confirm" else "/api/action"
                r = client.post(route, json=body)
                step = {"request": body, "status": r.status_code, "public": r.json()}
                case["steps"].append(step); save()
                r.raise_for_status(); public = r.json()
                snapshot = combat.store.state(sid)
                replay = client.post(route, json=body)
                step["replay_equal"] = replay.status_code == 200 and replay.json() == public
                step["replay_state_equal"] = combat.store.state(sid) == snapshot
                step["replay_no_calls"] = combat.store.calls(sid) == public["model_calls"]
                return public

            try:
                send("message", message=message)
                case["before_confirmation_no_rolls"] = not public["rolls"]
                if name in ("unsupported_pistol", "missing_axe_skill"):
                    passed = not public["paused"] and public["confirmation"] is None and not public["rolls"]
                else:
                    card = public["confirmation"]
                    expected_skill = "sword" if name == "heavy_sword_extreme" else "axe" if loadout == "axe" else "dodge" if name == "NPC_axe" else "brawl"
                    expected_target = 47 if name == "heavy_sword_extreme" else 20 if loadout == "axe" else 45 if name == "NPC_axe" else 60
                    assert card and card["skill_key"] == expected_skill and card["target"] == expected_target, card
                    assert card["bonus"] == card["penalty"] == 0, card
                    case["skill_card"] = card
                    send("confirm", confirmation_ref=card["ref"])
                    if name == "heavy_sword_extreme":
                        own=next(r for r in public["rolls"] if r["actor_ref"]=="0" and r["level"]=="伤害")
                        assert own["value"]==9 and own["fixed"] and not own["impale"],own
                        case["own_damage"]=own
                    elif name == "NPC_axe":
                        _, actual = combat.store.state(sid)
                        npc = next(r for r in actual["rolls"] if r["actor_ref"] == "1")
                        assert npc["target"] == 30 and npc["skill_key"] == "axe" and npc["level"] == "failure", npc
                        assert next(r for r in public["rolls"] if r["actor_ref"] == "1")["target"] is None
                    else:
                        card = public["confirmation"]
                        expected_expr = {"axe_normal": "1d6+1", "axe_response": "1d6+1", "knife_impale": "1d4+4", "knife_impale_DB": "1d4+8", "knife_counter_DB": "1d4+1d4", "negative_DB": "1d3-2"}[name]
                        assert card and card["kind"] == "damage" and card["expression"] == expected_expr, card
                        assert len(public["rolls"]) == 2, "Damage happened before its confirmation"
                        case["damage_card"] = card
                        send("confirm", confirmation_ref=card["ref"])
                        expected_damage = {"axe_normal": 3, "axe_response": 3, "knife_impale": 5, "knife_impale_DB": 11, "knife_counter_DB": 5, "negative_DB": 0}[name]
                        own = next(r for r in public["rolls"] if r["actor_ref"] == "0" and r["level"] == "伤害")
                        assert own["value"] == expected_damage and not own["fixed"], own
                        assert own["impale"] == (name in ("knife_impale", "knife_impale_DB")), own
                        if name == "negative_DB": assert own["raw_value"] == -1
                        case["own_damage"] = own
                    passed = not public["paused"]
                case["passed"] = bool(passed and case["before_confirmation_no_rolls"] and all(s["replay_equal"] and s["replay_state_equal"] and s["replay_no_calls"] for s in case["steps"]))
            except Exception as error:
                case["error"] = {"type": type(error).__name__, "detail": str(error)}
            case["final"] = public
            case["model_calls"] = combat.store.calls(sid)
            case["prefix_digits_used"] = dice.used
            case["additional_random_draws"] = dice.extra
            with combat.store.connection() as db:
                case["tool_rejections"] = [json.loads(v[0]) for v in db.execute("SELECT value FROM evidence WHERE session=? AND slot LIKE 'tool_%'", (sid,)) if json.loads(v[0]).get("status") == "rejected"]
            save()
            print(json.dumps({"case": name, "passed": case["passed"], "calls": case["model_calls"], "error": case.get("error"), "tool_rejections": len(case["tool_rejections"])}, ensure_ascii=False), flush=True)
    report["passed"] = all(c["passed"] for c in report["cases"])
    report["model_calls"] = sum(c["model_calls"] for c in report["cases"])
    report["runtime_unchanged"] = before_hashes == Audit.hashes()
    save()
    print(json.dumps({"passed": report["passed"], "calls": report["model_calls"], "file": str(path)}, ensure_ascii=False), flush=True)
    return report["passed"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", required=True)
    parser.parse_args()
    raise SystemExit(0 if run() else 1)
