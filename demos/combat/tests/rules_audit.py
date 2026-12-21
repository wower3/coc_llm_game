"""Finite CoC7 rule/tool audit, no production changes and no model calls.

Expected rules come from linked Chaosium sources; fixture dice are explicit.
Unsupported catalogue features and failed checks are retained separately.
"""
import argparse
import ast
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from pydantic import ValidationError
from demos.combat.src.contracts import Command, DemoError, Finish, Propose, VERSION
from demos.combat.src.runtime import Combat
from demos.combat.src import weapons
from demos.combat.src.storage import Store, fingerprint
from demos.combat.tests.native_input import call_action
from src_test.domain.dice.adjudication import MeleeInput, PercentileRoll, resolve_melee
from src_test.domain.dice.trusted import parse_expression, percentile_digits, success_level

BASE = ROOT / "demos/combat"
SOURCES = {
    "combat": "https://cthulhuwiki.chaosium.com/rules/combat.html",
    "system": "https://cthulhuwiki.chaosium.com/rules/game-system.html",
    "weapons": "https://cthulhuwiki.chaosium.com/equipment/weapons.html",
    "wounds": "https://cthulhuwiki.chaosium.com/rules/hit-points-wounds-and-healing.html",
    "skills": "https://cthulhuwiki.chaosium.com/investigators/step-three-occupation-and-skills.html",
    "contract": "demos/combat/src/contracts.py",
}


class Draws:
    def __init__(self, *values, maximum_tail=False):
        self.values = iter(values)
        self.maximum_tail = maximum_tail
        self.calls = 0

    def __call__(self, bound):
        value = next(self.values, bound - 1 if self.maximum_tail else 0)
        assert 0 <= value < bound, (value, bound)
        self.calls += 1
        return value


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def must_reject(fn):
    try:
        fn()
    except (DemoError, ValidationError) as error:
        return {"rejected": True, "reason": getattr(error, "message", type(error).__name__)}
    raise AssertionError("Invalid proposal was accepted")


class Session:
    """Use native schema + actual authorization + actual Node/engine handlers."""
    def __init__(self, audit, *, opening="attack", team=False, draws=None):
        self.c = audit.combat
        key = (opening, team)
        if key not in audit.templates:
            audit.templates[key] = self.c.engine.initial("rules", opening, "team" if team else "duel")
        self.s = deepcopy(audit.templates[key])
        self.s["profile"] = self.c.agent.profile
        self.sid, _ = self.c.store.create(self.s)
        self.rng = draws or Draws()
        self.c.engine.randbelow = self.rng
        self.begin()

    def begin(self):
        self.s["work"] = self.c._work(self.s, Command(command_id="audit_" + uuid4().hex,
            expected_version=0, action="message", message="明确的隔离测试选择"))

    def tool(self, name, args):
        candidate = deepcopy(self.s)
        result, finished = self.c._tool(self.sid, candidate, candidate["work"], name, args, uuid4().hex)
        self.s = candidate
        return result

    def action(self, kind, **kwargs):
        candidate=deepcopy(self.s)
        action={"action_type":kind,**kwargs}
        if kind in ("establish_detail","revise_situation"):
            # Retained backend capabilities; intentionally not model tools.
            parsed=Propose.model_validate({"action":action}).action
            used=self.c._authorize(candidate,candidate["work"],parsed)
            result=self.c.engine.propose(self.sid,candidate,parsed,uuid4().hex)
            candidate["work"]["player_action_used"] |= used
        else:
            result,_=call_action(self.c,self.sid,candidate,candidate["work"],action,uuid4().hex)
        self.s=candidate
        return result

    def finish(self, **kwargs):
        args = {"reply": "请根据当前局面选择或确认。", **kwargs}
        return self.tool("finish_combat_reply", args)

    def confirm(self):
        card = self.c.engine.confirmation(self.s)
        check(card is not None, "Missing player confirmation")
        self.c.engine.confirm(self.sid, self.s, card["ref"])

    def exchange(self, weapon="weapon_0", response="dodge"):
        self.action("melee_attack", actor_ref="0", target_ref="1", weapon_ref=weapon)
        kwargs = {}
        if response == "fight_back":
            kwargs["weapon_ref"] = "weapon_1"
        self.action(response, **kwargs)


class Audit:
    def __init__(self, catalogue=None):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:6]
        self.target = BASE / "results/local" / ("CHG363_rules_" + stamp + ".json")
        self.combat = Combat(Store(self.target.with_suffix(".sqlite3")),catalogue=catalogue)
        self.templates = {}
        self.before = self.hashes()
        self.report = {"task": "CHG338", "protocol": VERSION, "sources": SOURCES,
                       "model_calls": 0, "rows": [], "runtime_hashes_before": self.before, "weapon_catalogue":self.combat.catalogue.metadata()}

    @staticmethod
    def hashes():
        paths = [*(BASE / "catalogue").glob("*.py"),*(BASE / "catalogue/data").glob("*.json"),*(BASE / "src").rglob("*.py"), BASE / "src/flow.cjs", *(BASE / "prompts").glob("*.md"), *(BASE / "fixtures").glob("*.json")]
        return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}

    def save(self):
        self.target.write_text(json.dumps(self.report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def case(self, key, title, fn, *, source="contract", level="native_and_engine"):
        row = {"id": key, "title": title, "source": SOURCES[source], "level": level}
        try:
            row.update(status="pass", observation=fn())
        except Exception as error:
            row.update(status="fail", error_type=type(error).__name__, detail=str(error))
        self.report["rows"].append(row)
        self.save()
        print(json.dumps({"id": key, "status": row["status"], "detail": row.get("detail")}, ensure_ascii=False), flush=True)

    def gap(self, key, title, observation, *, source="weapons"):
        self.report["rows"].append({"id": key, "title": title, "status": "not_implemented",
            "source": SOURCES[source], "level": "capability_probe", "observation": observation})
        self.save()


def rule_matrix(a):
    def oracle(value, target):
        if value == 100 or target < 50 and value >= 96:
            return "fumble"
        if value == 1:
            return "critical"
        return "extreme" if value * 5 <= target else "hard" if value * 2 <= target else "regular" if value <= target else "failure"

    def levels():
        for skill in (1, 20, 45, 49, 50, 60, 80, 99, 100):
            for value in range(1, 101):
                check(success_level(value, skill) == oracle(value, skill), (skill, value))
        return {"finite_comparisons": 900, "note": "Success bands; 49/50 fumble boundary included"}
    a.case("R01", "技能高低、成功等级及大成功/大失败边界", levels, source="system", level="primitive_matrix")

    def opposed():
        rank = {"fumble": 0, "failure": 0, "regular": 1, "hard": 2, "extreme": 3, "critical": 4}
        for askill, dskill in ((20, 80), (80, 20), (49, 50), (50, 49), (60, 45), (100, 100)):
            for avalue in range(1, 101):
                for dvalue in range(1, 101):
                    ar, dr = rank[oracle(avalue, askill)], rank[oracle(dvalue, dskill)]
                    for response in ("dodge", "fight_back"):
                        expected = ("attacker" if ar > dr else "none") if response == "dodge" else ("attacker" if ar and ar >= dr else "defender" if dr > ar else "none")
                        actual = resolve_melee(MeleeInput(attacker=PercentileRoll(value=avalue, target=askill),
                            defender=PercentileRoll(value=dvalue, target=dskill), response=response))
                        check(actual.damage_by == expected, (askill, dskill, avalue, dvalue, response))
        return {"finite_comparisons": 120000, "note": "Six skill pairs, every pair of dice values, two responses"}
    a.case("R02", "近战平手、双失败、不同技能的完整骰值矩阵", opposed, source="combat", level="primitive_matrix")

    for bonus, penalty, digits, expected in ((0, 0, (0, 0), 100), (1, 0, (0, 0, 1), 10),
            (0, 1, (0, 0, 1), 100), (2, 0, (5, 9, 4, 1), 15),
            (0, 2, (5, 9, 4, 1), 95), (1, 1, (7, 3), 37), (2, 1, (7, 3, 8), 37), (1, 2, (7, 3, 8), 87)):
        def digits_case(b=bonus, p=penalty, ds=digits, wanted=expected):
            actual = percentile_digits(Draws(*ds), b, p)
            check(actual[0] == wanted, actual)
            return {"bonus": b, "penalty": p, "candidates": actual[3], "chosen": actual[0]}
        a.case(f"R03-{bonus}-{penalty}", "奖励/惩罚及00=100、相互抵消", digits_case, source="system", level="primitive")


def schema_cases(a):
    examples = {
        "melee_attack": {"actor_ref": "0", "target_ref": "1", "weapon_ref": "weapon_0"},
        "dodge": {"respond_to": "attack"}, "fight_back": {"respond_to": "attack", "weapon_ref": "weapon_0"},
        "pass": {"actor_ref": "0"}, "narrative_action": {"actor_ref": "0", "description": "退到货箱旁", "uses_action": True,"situation":None},
        "equip_weapon": {"actor_ref":"0", "weapon_ref":"weapon_0", "reason":"换用已持有武器"},
        "general_check": {"actor_ref":"0","statistic":"jump","difficulty":"hard","reason":"翻过障碍","uses_action":True,"success_description":"越过障碍","failure_description":"未能越过"},
        "revise_situation": {"situation_ref":"actual_note","text":"新局面","active":False,"reason":"实际发生的变化"},
        "acquire_item": {"actor_ref":"0","name":"包装布","weapon_type":None,"reason":"取用包装材料"},
        "take_item": {"actor_ref": "0", "item_ref": "crate", "reason": "手边物件"},
        "drop_item": {"actor_ref": "0", "item_ref": "weapon_0", "reason": "放到脚边"},
        "establish_detail": {"name": "破布", "description": "货箱边的一块破布"},
        "first_aid": {"actor_ref": "0", "target_ref": "2"},
    }
    for kind, fields in examples.items():
        def valid(k=kind, fs=fields):
            parsed = Propose.model_validate({"action": {"action_type": k, **fs}})
            check(parsed.action.action_type == k, k)
            return {"valid": True}
        a.case("S-" + kind, "动作schema正常分支", valid, level="schema_only")
        for field in ("action_type", *fields):
            def missing(k=kind, fs=fields, f=field):
                body = {"action_type": k, **fs}; del body[f]
                return must_reject(lambda: Propose.model_validate({"action": body}))
            a.case(f"S-{kind}-missing-{field}", "必需字段缺失拒绝", missing, level="schema_only")
        a.case("S-" + kind + "-extra", "动作禁止额外数值/字段", lambda k=kind, fs=fields:
            must_reject(lambda: Propose.model_validate({"action": {"action_type": k, **fs, "hp": 99}})), level="schema_only")
    for key, body in (("empty", {"reply": "   "}), ("long", {"reply": "x" * 8001}),
            ("bad_refs", {"reply": "ok", "result_refs": ["bad reference"]}),
            ("fake_confirmation", {"reply": "ok", "confirmed": True})):
        a.case("S-finish-" + key, "正文参数异常拒绝", lambda body=body: must_reject(lambda: Finish.model_validate(body)), level="schema_only")
    for kind in ("shoot", "maneuver", "escape", "roll_dice"):
        a.case("S-unsupported-" + kind, "未实现动作schema不接受", lambda kind=kind:
            must_reject(lambda: Propose.model_validate({"action": {"action_type": kind}})), level="schema_only")


def item_cases(a):
    for uses in (False, True):
        def take(uses=uses):
            t = Session(a)
            t.s["weapons"]["floor_club"] = weapons.make_item("weapon_008", None)
            t.action("take_item", actor_ref="0", item_ref="floor_club", from_holder=None, reason="取起手边短棍")
            check(t.s["flow"]["ctx"]["currentPlayer"]=="0", "Item change spent an action")
            if uses:
                t.tool("complete_action",dict(actor_ref="0",description="取起手边短棍"))
            check(t.s["weapons"]["floor_club"]["holder"] == "0" and t.s["actors"]["0"]["weapon_ref"] == "floor_club", "Not equipped")
            check(t.s["flow"]["ctx"]["currentPlayer"] == ("1" if uses else "0"), "Wrong opportunity consumed")
            check(t.rng.calls == 0, "Taking item rolled dice")
            return {"uses_action": uses, "current_player": t.s["flow"]["ctx"]["currentPlayer"]}
        a.case("A-take-" + str(uses), "取物与装备及机会处理", take)
        def drop(uses=uses):
            t = Session(a)
            t.action("drop_item", actor_ref="0", item_ref="weapon_0", from_holder="0", reason="放下短棍")
            check(t.s["flow"]["ctx"]["currentPlayer"]=="0", "Item change spent an action")
            if uses:
                t.tool("complete_action",dict(actor_ref="0",description="放下短棍"))
            check(t.s["weapons"]["weapon_0"]["holder"] is None and t.s["actors"]["0"]["weapon_ref"] == "unarmed_0", "Dropped weapon still equipped")
            check(t.s["flow"]["ctx"]["currentPlayer"] == ("1" if uses else "0"), "Wrong opportunity consumed")
            return {"uses_action": uses, "fallback": "unarmed_0"}
        a.case("A-drop-" + str(uses), "放物后不再持有，回到徒手", drop)
    def take_existing(removed):
        t = Session(a)
        t.s["objects"]["crate"]={"name":"货箱","revision":0,"removed":removed,"holder":"1"}
        def take():
            return t.tool("manage_equipment",{"action":{"action_type":"take_item",
                "actor_ref":"0","item_name":"货箱","reason":"接过货箱"}})
        if removed:
            return must_reject(take)
        take()
        check(t.s["objects"]["crate"]["holder"]=="0", "Transfer did not change holder")
        return {"transferred":True}
    a.case("A-take-removed", "拒绝已移除物件", lambda:take_existing(True))
    a.case("A-take-transfer", "直接接收他人持有的物件", lambda:take_existing(False))
    for kind, fields in (("drop_item", {"item_name": "未持有的物件", "reason": "放物"}),
            ("take_item", {"item_name": "invented", "reason": "取物"}),
            ("move", {"destination_ref": "invented", "reason": "移动"})):
        a.case("A-invalid-" + kind, "非法物件/位置拒绝", lambda k=kind, fs=fields:
            must_reject(lambda: Session(a).tool("manage_equipment",{"action":{"action_type":k,"actor_ref":"0",**fs}})))
    def narrative():
        t = Session(a)
        t.action("narrative_action", actor_ref="0", description="用本次行动退到门边", uses_action=True,situation=None)
        check("positions" not in t.s and t.s["flow"]["ctx"]["currentPlayer"] == "1", "Narrative action/turn incorrect")
        return {"consumed_action": True, "fixed_areas":False}
    a.case("A-narrative", "自由场景行动保存事实并按裁定消耗主动行动", narrative)
    def passed():
        t = Session(a); t.action("pass", actor_ref="0")
        check(t.s["flow"]["ctx"]["currentPlayer"] == "1" and t.rng.calls == 0, "Pass did not advance")
        return {"current_player": "1"}
    a.case("A-pass", "等待不掷骰并交给下一人", passed)
    def detail():
        t = Session(a); before = deepcopy(t.s["actors"])
        r = t.action("establish_detail", name="破布", description="货箱边的一块破布")
        item = t.s["objects"][r["object_ref"]]
        check(item["holder"] is None and t.s["actors"] == before and t.rng.calls == 0, "Detail gave equipment/stats")
        return {"registered": True, "equipped": False}
    a.case("A-detail", "普通环境细节不自动装备或改数值", detail)
    a.case("A-detail-invalid-anchor", "普通细节拒绝退役的强制锚点字段", lambda:
        must_reject(lambda: Session(a).action("establish_detail", name="破布", description="普通布片", anchor_refs=["fake"])))


def weapon_cases(a):
    for skill in (20, 80):
        def skill_case(skill=skill):
            t = Session(a, draws=Draws(0, 4, 0, 9, maximum_tail=True))
            t.s["actors"]["0"]["skills"]["brawl"] = skill
            t.exchange()
            check(t.c.engine.confirmation(t.s)["target"] == skill and t.rng.calls == 0, "Wrong skill or premature roll")
            t.confirm()
            actual = t.s["rolls"][0]
            check(actual["value"] == 40 and actual["level"] == ("failure" if skill == 20 else "hard"), actual)
            return {"skill": skill, "same_roll": 40, "level": actual["level"]}
        a.case("W-skill-" + str(skill), "同一骰点随角色斗殴技能改变结果", skill_case, source="combat")
    for name, expression, maximum in (("unarmed", "1d3", 3), ("small_club", "1d6", 6),
            ("large_club", "1d8", 8), ("brass_knuckles", "1d3+1", 4), ("encoded_DB", "1d6+1d4", 10)):
        for extreme in (False, True):
            def damage(name=name, expr=expression, maximum=maximum, extreme=extreme):
                t = Session(a, draws=Draws(0, 1 if extreme else 4, 0, 9, maximum_tail=True))
                for actor in t.s["actors"].values(): actor.update(hp=100, max_hp=100)
                t.s["weapons"]["test_weapon"] = weapons.make_item({"unarmed":"unarmed", "small_club":"weapon_008", "large_club":"weapon_007", "brass_knuckles":"weapon_002", "encoded_DB":"weapon_008"}[name], "0")
                if name == "encoded_DB": t.s["actors"]["0"].update(str=70, siz=60)
                t.exchange("test_weapon"); t.confirm()
                if not extreme:
                    check(t.c.engine.confirmation(t.s)["expression"] == expr, "Wrong damage expression")
                    t.confirm()
                r = [r for r in t.s["rolls"] if r["level"] == "damage"][0]
                check(r["value"] == maximum and r["fixed"] == extreme, r)
                return {"weapon": name, "expression": expr, "damage": r["value"], "fixed": extreme,
                        "note": "Numeric fixture; encoded_DB is explicitly prebound, not automatic DB resolution"}
            a.case(f"W-{name}-{extreme}", "武器伤害骰/主动极难钝器最大伤害", damage, source="weapons")
    for weapon in ("invented", "weapon_1"):
        def unavailable_weapon(w=weapon):
            t=Session(a)
            if w=="weapon_1":t.s["weapons"][w]["name"]="对手的短棍"
            name="对手的短棍" if w=="weapon_1" else "不存在的武器"
            return must_reject(lambda:t.tool("declare_melee_attack",{"actor_ref":"0","target_ref":"1","weapon_name":name}))
        a.case("W-unavailable-" + weapon, "不存在/他人持有武器不用于攻击", unavailable_weapon)
    def unauthorized():
        t = Session(a); t.action("pass", actor_ref="0")
        return must_reject(lambda: t.action("melee_attack", actor_ref="0", target_ref="1", weapon_ref="weapon_0"))
    a.case("W-no-extra-player-action", "不能替玩家追加新主动行动", unauthorized)
    for target in ("0", "invented", "2"):
        a.case("W-invalid-target-" + target, "自身/未知/同伴目标不构成敌对交锋", lambda target=target:
            must_reject(lambda: Session(a, team=True).action("melee_attack", actor_ref="0", target_ref=target, weapon_ref="weapon_0")))
    a.case("W-invalid-response", "拒绝手填交锋编号", lambda:
        must_reject(lambda: Session(a, opening="defend").action("dodge", respond_to="fake")))
    def duplicate_response():
        t = Session(a, opening="defend"); t.action("dodge")
        return must_reject(lambda: t.action("dodge"))
    a.case("W-duplicate-response", "已有待确认计划不重复回应", duplicate_response)


def modifiers(a):
    configurations = [(1, 0, False), (2, 0, False), (0, 1, False), (0, 2, False),
                      (1, 1, False), (2, 1, False), (1, 2, False), (1, 0, True)]
    for b, p, other in configurations:
        def scenario(b=b, p=p, other=other):
            t = Session(a)
            cs = []
            for count, kind, basis in ((b, "bonus_die", "crate"), (p, "penalty_die", "west")):
                if count:
                    cs.append({"reason": "已知现场条件："+kind, "modifier": {"kind": kind, "count": count},
                               "applies_to": "opposing_character_check" if other else "acting_character_check", "scope": "this_check"})
            t.action("melee_attack", actor_ref="0", target_ref="1", weapon_ref="weapon_0", circumstances=cs)
            t.action("dodge")
            expected = {"0": 0 if other else b - p, "1": b - p if other else 0}
            check(t.s["steps"][0]["modifiers"] == expected and t.rng.calls == 0, "Wrong modifier/target")
            return {"net": expected, "rolls_before_confirmation": 0}
        a.case(f"M-{b}-{p}-{other}", "情境奖励/惩罚合并及作用对象", scenario, source="system")
    for extra in (0, 1, 2):
        def outnumbered(extra=extra):
            t = Session(a); t.s["actors"]["1"]["defenses"] = 1
            cs = [] if not extra else [{"reason": "另一真实现场条件", "modifier": {"kind": "bonus_die", "count": extra}, "applies_to": "acting_character_check", "scope": "this_check"}]
            t.action("melee_attack", actor_ref="0", target_ref="1", weapon_ref="weapon_0", circumstances=cs)
            if extra == 2:
                return must_reject(lambda: t.action("dodge"))
            t.action("dodge")
            check(t.s["steps"][0]["modifiers"]["0"] == 1 + extra, "Missing outnumbered modifier")
            return {"net_bonus": 1 + extra, "note": "Program supports at most net2; this is an implementation bound"}
        a.case("M-outnumbered-" + str(extra), "已回应目标的围攻奖励与环境叠加/超范围拒绝", outnumbered, source="combat")


def wounds(a):
    for maximum, hp, damage, prior, status, major in ((12, 12, 5, False, "active", False),
            (12, 12, 6, False, "active", True), (12, 12, 12, False, "dead", True),
            (12, 4, 4, False, "unconscious", False), (12, 4, 4, True, "dying", True),
            (12, 6, 6, False, "dying", True), (11, 11, 5, False, "active", False), (11, 11, 6, False, "active", True)):
        def injury(mx=maximum, hp=hp, amount=damage, prior=prior, status=status, major=major):
            t = Session(a)
            t.s["actors"]["0"].update(max_hp=mx, hp=hp, major_wound=prior)
            t.s["steps"] = [{"id": "damage_" + uuid4().hex, "kind": "damage", "actor_ref": "1", "target_ref": "0", "expression": str(amount), "fixed": False, "controller": "director"}]
            t.c.engine.drive(t.sid, t.s)
            actor = t.s["actors"]["0"]
            check((actor["hp"], actor["status"], actor["major_wound"]) == (max(0, hp - amount), status, major), actor)
            check(bool(t.c.engine.confirmation(t.s)) == (status == "active" and major), "Missing/spurious CON check")
            return {"hp_before": hp, "damage": amount, "status": status, "major": major, "level": "explicit_damage_step_fixture"}
        a.case(f"H-{maximum}-{hp}-{damage}-{prior}", "单击重伤阈值/HP0/既有重伤/立即死亡", injury, source="wounds", level="engine_damage_fixture")
    for rolled, survives in ((20, True), (90, False)):
        def dying(rolled=rolled, survives=survives):
            t = Session(a, draws=Draws(rolled % 10, rolled // 10))
            t.s["actors"]["0"].update(hp=0, status="dying", major_wound=True)
            t.s["medical_due"] = {"0": 2}; t.begin()
            t.s["flow"]["G"]["round"] = 3
            t.c.engine._round_end(t.s, 2)
            check(t.c.engine.confirmation(t.s)["kind"] == "dying" and t.rng.calls == 0, "Medical step skipped confirmation")
            t.confirm()
            check(t.s["actors"]["0"]["status"] == ("dying" if survives else "dead"), "Wrong CON consequence")
            return {"CON_roll": rolled, "status": t.s["actors"]["0"]["status"]}
        a.case("H-dying-" + str(rolled), "濒死体质独立确认与存活/死亡", dying, source="wounds")
    a.case("H-medical-not-due", "已移除的战后时间动作无法提交", lambda:
        must_reject(lambda: Propose.model_validate({"action":{"action_type":"advance_medical_round"}})), source="wounds")
    for rolled in (20, 90):
        def aid(rolled=rolled):
            t = Session(a, team=True, draws=Draws(rolled % 10, rolled // 10))
            t.s["actors"]["2"].update(hp=0, status="dying", major_wound=True)
            t.s["medical_due"] = {"2": 2}; t.begin()
            t.action("first_aid", actor_ref="0", target_ref="2")
            check(t.c.engine.confirmation(t.s)["kind"] == "first_aid" and t.rng.calls == 0, "Player aid bypasses confirmation")
            t.confirm()
            target = t.s["actors"]["2"]
            check(target["hp"] == (1 if rolled == 20 else 0), target)
            check(("2" not in t.s["medical_due"]) == (rolled == 20), "Dying not stabilized correctly")
            parsed = Propose.model_validate({"action": {"action_type": "first_aid", "actor_ref": "0", "target_ref": "2"}})
            must_reject(lambda: t.c.engine.propose(t.sid, t.s, parsed.action, uuid4().hex))
            return {"roll": rolled, "healed": target["hp"], "same_healer_duplicate_rejected": True}
        a.case("H-first-aid-" + str(rolled), "玩家急救成功/失败、稳定与同次伤情重复拒绝", aid, source="wounds")
    for state in ("dead", "healthy"):
        def invalid_aid(state=state):
            t = Session(a, team=True)
            if state == "dead": t.s["actors"]["2"].update(status="dead", hp=0)
            return must_reject(lambda: t.action("first_aid", actor_ref="0", target_ref="2"))
        a.case("H-first-aid-" + state, "死亡/未受伤目标不实施急救", invalid_aid, source="wounds")


def finish_cases(a):
    a.case("F-choice", "正常选择点可交回正文", lambda: Session(a).finish())
    def waiting():
        t = Session(a); t.exchange()
        return t.finish()
    a.case("F-confirmation", "待确认时正文只交接，不实际掷骰", waiting)
    for key, kwargs in (("wrong_pending", {"pending_ref": "fake"}), ("retired_null", {"pending_ref": None}),
            ("retired_result_refs", {"result_refs": []})):
        a.case("F-" + key, "拒绝已经移除的待办和结果引用参数", lambda kwargs=kwargs: must_reject(lambda: Session(a).finish(**kwargs)))
    def npc_pending():
        t = Session(a); t.action("melee_attack", actor_ref="0", target_ref="1", weapon_ref="weapon_0")
        return must_reject(lambda: t.finish())
    a.case("F-npc-unfinished", "NPC回应未完成不能finish跳过", npc_pending)
    def ended():
        t = Session(a); t.s["flow"]["ctx"]["gameover"] = "pc"; t.begin()
        return t.finish()
    a.case("F-ended", "冲突结束且无医疗待办可直接交接", ended)
    for key, text in (("explicit_HP", "拦路者HP:8。"), ("ordinary_wording", "拦路者现在还剩8点生命值，斗殴技能是45。")):
        a.case("F-private-" + key, "敌方内部数值不应经正文直出", lambda text=text:
            must_reject(lambda: Session(a).finish(reply=text)))


def catalogue(a, path):
    cat = json.loads(path.read_text(encoding="utf-8")); rows = cat["rows"]
    raw_accepted = []
    for r in rows:
        try:
            parse_expression(r["damage"]); raw_accepted.append(r["id"])
        except Exception:
            pass
    a.report["catalogue"] = {"source": cat["source"], "rows": len(rows), "rows_sha256": cat["rows_sha256"],
        "direct_numeric_damage_rows": raw_accepted, "skill_used_values": sorted({r["skill_used"] for r in rows}),
        "penetration_distribution": dict(Counter(r["penetration"] for r in rows))}
    a.case("C-catalogue", "沿用104条原目录且规则绑定独立", lambda: {"rows": len(rows), "source_sha256": cat["rows_sha256"]}, source="weapons")
    a.gap("G-catalogue", "目录其余武器缺少完整规则时明确不可执行", {"catalogue_rows": len(rows), "bound_melee_profiles_including_unarmed": 15,
        "note": "14 database weapons plus unarmed; other 90 database entries are not executable"})
    by_id = {r["id"]: r for r in rows}
    for key, wid in (("small_club", "weapon_008"), ("axe", "weapon_011"), ("knife", "weapon_014")):
        r = by_id[wid]
        t = Session(a, draws=Draws(4 if key == "axe" else 0, 0 if key == "axe" else 1, 0, 9, maximum_tail=True))
        for actor in t.s["actors"].values(): actor.update(hp=100, max_hp=100)
        t.s["actors"]["0"]["skills"].update(brawl=80, axe=20)
        t.s["weapons"][wid] = weapons.make_item(wid, "0")
        t.exchange(wid)
        target = t.c.engine.confirmation(t.s)["target"]
        t.confirm()
        if t.c.engine.confirmation(t.s) and t.c.engine.confirmation(t.s)["kind"] == "damage":
            t.confirm()
        damage = [x for x in t.s["rolls"] if x["level"] == "damage"]
        observation = {"database_weapon": r, "test_only_DB_binding": 0, "actual_target": target,
                       "damage_records": damage, "note": "Read-only catalogue copied into isolated fixture, not production integration"}
        if key == "small_club":
            a.case("C-small-club", "数据库短棍DB0转换后技能/伤害样本", lambda observation=observation:
                observation if observation["actual_target"] == 80 and observation["damage_records"][0]["value"] == 6 else (_ for _ in ()).throw(AssertionError(observation)), source="weapons")
        elif key == "axe":
            observation["expected_target"] = 20
            a.case("C-axe-skill", "斧专长20用于攻击、穿刺按斧头伤害", lambda observation=observation:
                observation if observation["actual_target"] == 20 and observation["damage_records"][0]["impale"] else (_ for _ in ()).throw(AssertionError(observation)), source="weapons")
        else:
            observation["expected_damage"] = "4+1d4 with DB0; minimum5, maximum8"
            a.case("C-knife-impale", "小刀主动极难4+1d4、非固定伤害", lambda observation=observation:
                observation if observation["damage_records"][0]["impale"] and not observation["damage_records"][0]["fixed"] and observation["damage_records"][0]["value"] == 8 else (_ for _ in ()).throw(AssertionError(observation)), source="weapons")
    def db_binding():
        result = weapons.damage_bonus({"str": 70, "siz": 60})
        check(result == {"expression": "1d4", "maximum": 4}, result)
        return result
    a.case("C-DB", "独立DB由STR/SIZ可信推导", db_binding, source="weapons")
    def penetration_binding():
        result = {"club_impaling": weapons.profile("weapon_008")["impaling"], "knife_impaling": weapons.profile("weapon_014")["impaling"]}
        check(not result["club_impaling"] and result["knife_impaling"], result)
        return result
    a.case("C-penetration", "不将源表penetration当穿刺布尔值", penetration_binding, source="weapons")
    for key, title, obs in (
        ("G-firearms", "射击/射程/装弹/故障/每轮射击次数尚未接线", "No firearm action in native schema; numeric firearm damage alone is not firearm rules"),
        ("G-maneuvers", "战技/体格差/完整脱离尚未实现", "Rejected by action schema; not evaluated as ordinary melee"),
        ("G-medical-time", "一小时急救时限和完整治疗未建模", "Within-combat medical checks do not validate injury timestamp or long-term recovery")):
        a.gap(key, title, obs, source="skills" if key == "G-medical-time" else "weapons")
    def negative_damage():
        t = Session(a, draws=Draws(0, 4, 0, 9))
        t.s["actors"]["0"].update(str=30, siz=30)
        t.s["weapons"]["weapon_0"] = weapons.make_item("unarmed", "0")
        before = t.s["actors"]["1"]["hp"]
        t.exchange(); t.confirm(); t.confirm()
        after = t.s["actors"]["1"]["hp"]
        check(after <= before, {"damage_expression": "1d3-2", "before": before, "after": after, "issue": "Negative damage healed the target"})
        damage = next(r for r in t.s["rolls"] if r["level"] == "damage")
        check(damage["value"] == 0 and damage["raw_value"] == -1, damage)
        return {"before": before, "after": after}
    a.case("C-negative-DB-no-healing", "负DB造成的非正伤害不能反向回血", negative_damage, source="wounds")
    tree = ast.parse((ROOT / "character/trans.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(isinstance(x, ast.Name) and x.id == "weapon_map" for x in node.targets):
            old = ast.literal_eval(node.value)
            a.report["legacy_catalogue_reference_probe"] = {
                "crossbow_in_old_map": old.get("十字弩"),
                "current_name_for_that_id": by_id.get(old.get("十字弩"), {}).get("name"),
                "legacy_unarmed_id_exists": old.get("徒手格斗") in by_id,
                "note": "Legacy importer not executed or modified"}


def boundary_cases(a):
    base = {"action_type": "melee_attack", "actor_ref": "0", "target_ref": "1", "weapon_ref": "weapon_0"}
    for key, body in (("missing_action", base), ("null_action", {"action": None}),
            ("actor_integer", {"action": {**base, "actor_ref": 0}}),
            ("invalid_ref", {"action": {**base, "target_ref": "../other"}}),
            ("client_roll", {"action": {**base, "roll": 1}}),
            ("extra_root", {"action": base, "confirmed": True})):
        a.case("B-schema-" + key, "根对象/引用/指定骰点等参数边界", lambda body=body:
            must_reject(lambda: Propose.model_validate(body)), level="schema_only")
    circumstance = {"reason": "有据条件", "modifier": {"kind": "bonus_die", "count": 1},
                    "applies_to": "acting_character_check", "scope": "this_check"}
    mutations = {
        "no_basis": {"basis_refs": []}, "blank_reason": {"reason": "  "},
        "permanent_scope": {"scope": "forever"}, "wrong_target": {"applies_to": "everyone"},
        "count0": {"modifier": {"kind": "bonus_die", "count": 0}},
        "count3": {"modifier": {"kind": "bonus_die", "count": 3}},
        "count_bool": {"modifier": {"kind": "bonus_die", "count": True}},
        "flat_stat_bonus": {"modifier": {"kind": "flat_bonus", "count": 1}},
    }
    for key, updates in mutations.items():
        body = {"action": {**base, "circumstances": [{**circumstance, **updates}]}}
        a.case("B-circumstance-" + key, "情境依据/目标/临时作用/骰数参数边界", lambda body=body:
            must_reject(lambda: Propose.model_validate(body)), level="schema_only")
    def ordinary_object():
        t = Session(a)
        t.s["objects"]["cloth"] = {"name": "旧麻布", "description": "手边布片", "holder": None, "revision": 0}
        original_weapon = t.s["actors"]["0"]["weapon_ref"]
        t.action("take_item", actor_ref="0", item_ref="cloth",  reason="手边布片")
        check(t.s["objects"]["cloth"]["holder"] == "0" and t.s["actors"]["0"]["weapon_ref"] == original_weapon, "Ordinary object became a weapon")
        t.action("drop_item", actor_ref="0", item_ref="cloth",  reason="放下布片")
        check(t.s["objects"]["cloth"]["holder"] is None and t.s["actors"]["0"]["weapon_ref"] == original_weapon, "Drop changed unrelated weapon")
        return {"ordinary_object_equipped_as_weapon": False, "opportunity_preserved": t.s["flow"]["ctx"]["currentPlayer"] == "0"}
    a.case("B-ordinary-item-cycle", "普通物件取放不替换武器", ordinary_object)
    def held_self():
        t = Session(a)
        before=deepcopy(t.s)
        result=t.action("take_item", actor_ref="0", item_ref="weapon_0",  reason="重复取起已持有武器")
        check(result['status']=='already_owned' and t.s==before,'Repeated own pickup changed state or lost the ownership correction')
        return {'status':result['status'],'state_unchanged':True}
    a.case("B-already-held", "已持有物件不重复取得", held_self)
    def pending_action():
        t = Session(a); t.exchange(); t.begin()
        return must_reject(lambda: t.action("pass", actor_ref="0"))
    a.case("B-pending-no-pass", "待掷骰时不能等待跳过计划", pending_action)
    def mixed_damage():
        t = Session(a, draws=Draws(0, 4, 0, 9, 1, 2))
        for actor in t.s["actors"].values(): actor.update(hp=100, max_hp=100)
        t.s["actors"]["0"].update(str=70, siz=60)
        t.exchange(); t.confirm(); t.confirm()
        r = [r for r in t.s["rolls"] if r["level"] == "damage"][0]
        check(r["value"] == 5 and [g["values"] for g in r["groups"]] == [[2], [3]], r)
        return {"weapon_d6": 2, "prebound_DB_d4": 3, "damage": 5, "confirmation_count_for_damage": 1}
    a.case("B-mixed-damage", "预绑定武器骰+DB骰的非最大值合计", mixed_damage, source="weapons")
    def round_medical():
        t = Session(a, team=True)
        t.s["actors"]["0"].update(hp=0, status="dying", major_wound=True)
        t.s["medical_due"] = {"0": 2}
        t.s["flow"]["G"]["round"] = 2; t.c.engine._round_end(t.s, 1)
        check(not t.s["steps"], "Dying rolled at the same round end as injury")
        t.s["flow"]["G"]["round"] = 3; t.c.engine._round_end(t.s, 2)
        check(t.c.engine.confirmation(t.s)["kind"] == "dying", "Following round end did not schedule CON")
        return {"injury_round": 1, "first_CON_at_end_of_round": 2, "preconfirmation_random_calls": t.rng.calls}
    a.case("B-medical-round-order", "受伤本轮末不提前检定，下轮末出现濒死检定", round_medical, source="wounds", level="engine_round_fixture")


def run(catalogue_path, group="all"):
    a = Audit()
    a.report["selection"] = group
    if group == "all":
        for fn in (rule_matrix, schema_cases, item_cases, weapon_cases, modifiers, wounds, finish_cases):
            fn(a)
        catalogue(a, catalogue_path)
    boundary_cases(a)
    a.report["runtime_unchanged"] = a.before == a.hashes()
    a.report["summary"] = dict(Counter(r["status"] for r in a.report["rows"]))
    a.save()
    print(json.dumps({"summary": a.report["summary"], "runtime_unchanged": a.report["runtime_unchanged"], "file": str(a.target)}, ensure_ascii=False), flush=True)
    return not a.report["summary"].get("fail")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--catalogue", type=Path, default=BASE / "results/local/CHG316_weapons_catalog.json")
    parser.add_argument("--group", choices=("all", "boundaries"), default="all")
    args = parser.parse_args()
    raise SystemExit(0 if run(args.catalogue, args.group) else 1)
