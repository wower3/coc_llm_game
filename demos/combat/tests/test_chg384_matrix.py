"""CHG384-T 第二批：0.11.0 战技与特殊后果 16 组矩阵强化测试。
全部使用真实 Node Flow + 独立临时 SQLite + 确定性 RNG，不调用真实模型，不修改运行源码。
"""
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from demos.combat.src.contracts import (
    Command,
    DemoError,
    MODELS,
    Propose,
    TOOLS,
    TOOL_SETS,
)
from demos.combat.src.engine import Engine
from demos.combat.src.flow import Flow
from demos.combat.src.runtime import Agent, Combat
from demos.combat.src.storage import Store
from demos.combat.src import weapons
from demos.combat.tests.test_combat_demo import Sequence as FixedRng
from demos.combat.tests.text_input import read_messages
from src_test.domain.game.director import DirectorReply, DirectorToolCall


def offline_catalogue():
    return weapons._catalogue()


class ScriptedModel:
    """Deterministic test double returning queued DirectorReply tool calls."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0
        self.seen_tools = []
        self.messages = []

    def respond(self, messages, tools=None):
        self.calls += 1
        self.seen_tools.append([t["function"]["name"] for t in (tools or [])])
        self.messages.append(deepcopy(messages))
        if not self.script:
            raise RuntimeError("script_exhausted")
        step = self.script.pop(0)
        if callable(step):
            step = step(messages, tools)
        if isinstance(step, Exception):
            raise step
        return step


def tool_call(name, args, call_id="c1"):
    return DirectorReply(
        content="",
        tool_calls=[DirectorToolCall(id=call_id, name=name, arguments=args)],
    )


def finish_call(reply="好的。", end_combat=False, call_id="cf"):
    args = {"reply": reply, "end_combat": end_combat}
    return tool_call("finish_combat_reply", args, call_id=call_id)


class CHG384MatrixTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "chg384_t.sqlite3"
        self.store = Store(self.db)
        self.cat = offline_catalogue()
        self.flow = Flow()

    def tearDown(self):
        self.tmp.cleanup()

    def make_combat(self, *rolls, model=None):
        rng = FixedRng(*rolls) if rolls else FixedRng(1, 0, 1, 0, 1, 0, 1, 0)
        agent = Agent(self.store, model=model, catalogue=self.cat) if model is not None else None
        combat = Combat(self.store, self.flow, agent=agent, randbelow=rng, catalogue=self.cat)
        return combat, rng

    def _raw_state(self, sid):
        with self.store.connection() as db:
            row = db.execute("SELECT payload FROM sessions WHERE id=?", (sid,)).fetchone()
            return json.loads(row["payload"])

    # ---------------- T01: 装配 / Schema ----------------
    def test_T01_assembly_eleven_tools_and_schema_validation(self):
        action_names = [t["function"]["name"] for t in TOOLS]
        self.assertEqual(len(action_names), 11)
        for req in [
            "declare_combat_maneuver",
            "apply_combat_damage",
            "manage_combat_schedule",
            "set_combat_participation",
            "finish_combat_reply",
        ]:
            self.assertIn(req, action_names)
        self.assertEqual([t["function"]["name"] for t in TOOL_SETS["question"]], ["finish_combat_reply"])

        with self.assertRaises(Exception):
            MODELS["apply_combat_damage"].model_validate(
                {"target_ref": "1", "amount": {"dice": "1d6", "fixed": 2}, "reason": "both"}
            )
        with self.assertRaises(Exception):
            MODELS["apply_combat_damage"].model_validate(
                {"target_ref": "1", "amount": {}, "reason": "neither"}
            )
        with self.assertRaises(Exception):
            MODELS["set_combat_participation"].model_validate(
                {"actor_ref": "1", "can_participate": False, "reason": "x", "extra": 1}
            )
        with self.assertRaises(Exception):
            MODELS["manage_combat_schedule"].model_validate(
                {
                    "operation": "add",
                    "schedule_ref": "e1",
                    "definition": {
                        "kind": "ongoing_damage",
                        "target_ref": "1",
                        "description": "火",
                        "amount": {"fixed": 1},
                        "trigger": "round_end",
                        "duration": {"kind": "occurrences", "count": 2},
                    },
                    "reason": "r",
                }
            )
        with self.assertRaises(Exception):
            MODELS["manage_combat_schedule"].model_validate(
                {
                    "operation": "end",
                    "schedule_ref": "e1",
                    "definition": {
                        "kind": "ongoing_damage",
                        "target_ref": "1",
                        "description": "火",
                        "amount": {"fixed": 1},
                        "trigger": "round_end",
                        "duration": {"kind": "until_changed"},
                    },
                    "reason": "r",
                }
            )

    # ---------------- T02: 既有近战回归 & resolution 单次推进 ----------------
    def test_T02_melee_regression_and_single_advance_after_resolution(self):
        rng = FixedRng(0, 2, 9, 5, 4)
        engine = Engine(self.store, self.flow, rng, self.cat)
        state = engine.initial("rules", "attack", "duel", "club")
        sid = "s_t02"
        self.assertEqual(state["flow"]["ctx"]["currentPlayer"], "0")
        a1 = Propose.model_validate({"action": {"action_type": "melee_attack", "actor_ref": "0", "target_ref": "1", "weapon_ref": state["actors"]["0"]["weapon_ref"]}}).action
        engine.propose(sid, state, a1, "op1")
        a2 = Propose.model_validate({"action": {"action_type": "dodge", "respond_to": state["exchange"]["id"]}}).action
        engine.propose(sid, state, a2, "op2")
        conf = engine.confirmation(state)
        self.assertEqual(conf["kind"], "exchange_check")
        engine.confirm(sid, state, conf["ref"])
        conf2 = engine.confirmation(state)
        self.assertEqual(conf2["kind"], "damage")
        hp_before = state["actors"]["1"]["hp"]
        engine.confirm(sid, state, conf2["ref"])
        self.assertLess(state["actors"]["1"]["hp"], hp_before)
        dec = engine.decision(state)
        self.assertEqual(dec["kind"], "resolution")
        self.assertEqual(state["flow"]["ctx"]["currentPlayer"], "0")
        engine.finalize_resolution(state, True)
        self.assertEqual(state["flow"]["ctx"]["currentPlayer"], "1")
        self.assertEqual(state["flow"]["G"]["round"], 1)

    # ---------------- T03: 战技胜负与体格差 ----------------
    def test_T03_maneuver_build_diff_and_win_loss_counter(self):
        self.assertEqual(weapons.build({"str": 50, "siz": 50}), 0)
        self.assertEqual(weapons.build({"str": 65, "siz": 65}), 1)
        self.assertEqual(weapons.build({"str": 100, "siz": 100}), 2)
        with self.assertRaises(DemoError):
            weapons.build({"str": 1, "siz": 0})
        with self.assertRaises(DemoError):
            weapons.build({"str": 120, "siz": 100})

        rng1 = FixedRng(1, 0)
        engine = Engine(self.store, self.flow, rng1, self.cat)
        state = engine.initial("rules", "attack", "duel", "club")
        state["actors"]["0"]["str"] = 20
        state["actors"]["0"]["siz"] = 20
        state["actors"]["1"]["str"] = 85
        state["actors"]["1"]["siz"] = 85
        maneuver = Propose.model_validate({
            "action": {
                "action_type": "combat_maneuver",
                "actor_ref": "0",
                "target_ref": "1",
                "goal": "绊倒目标",
                "on_success": {"description": "目标倒地", "consequences": []},
            }
        }).action
        with self.assertRaises(DemoError):
            engine.propose("s_t03_a", state, maneuver, "op_rej")
        self.assertEqual(rng1.calls, 0)

        rng2 = FixedRng(2, 8, 5, 0, 1, 3, 2, 2)
        engine2 = Engine(self.store, self.flow, rng2, self.cat)
        state2 = engine2.initial("rules", "attack", "duel", "club")
        state2["actors"]["0"]["str"] = 50
        state2["actors"]["0"]["siz"] = 50
        state2["actors"]["1"]["str"] = 65
        state2["actors"]["1"]["siz"] = 65
        maneuver2 = Propose.model_validate({
            "action": {
                "action_type": "combat_maneuver",
                "actor_ref": "0",
                "target_ref": "1",
                "goal": "缴械并推开",
                "on_success": {
                    "description": "打掉武器并摔倒",
                    "consequences": [
                        {"kind": "participation", "actor_ref": "1", "can_participate": False, "reason": "被摔倒"},
                    ],
                },
            }
        }).action
        engine2.propose("s_t03_b", state2, maneuver2, "op_m1")
        resp = Propose.model_validate({"action": {"action_type": "fight_back", "respond_to": state2["exchange"]["id"], "weapon_ref": state2["actors"]["1"]["weapon_ref"]}}).action
        engine2.propose("s_t03_b", state2, resp, "op_m2")
        conf = engine2.confirmation(state2)
        self.assertEqual(conf["kind"], "exchange_check")
        self.assertEqual(conf["penalty"], 1)
        hp0_before = state2["actors"]["0"]["hp"]
        engine2.confirm("s_t03_b", state2, conf["ref"])
        self.assertTrue(state2["actors"]["1"]["can_participate"])
        self.assertLess(state2["actors"]["0"]["hp"], hp0_before)

    # ---------------- T04: 多种成功后果组合 ----------------
    def test_T04_maneuver_on_success_consequences_and_disarm(self):
        rng = FixedRng(0, 1, 9, 9)
        engine = Engine(self.store, self.flow, rng, self.cat)
        state = engine.initial("rules", "attack", "duel", "club")
        enemy_weapon_ref = state["actors"]["1"]["weapon_ref"]
        enemy_weapon_name = weapons.profile(state["weapons"][enemy_weapon_ref]["profile_ref"], self.cat)["name"]
        hp1_before = state["actors"]["1"]["hp"]

        maneuver = Propose.model_validate({
            "action": {
                "action_type": "combat_maneuver",
                "actor_ref": "0",
                "target_ref": "1",
                "goal": "夺武器并推向火堆",
                "on_success": {
                    "description": "打落武器并引燃衣角，目标失去平衡",
                    "consequences": [
                        {"kind": "damage", "target_ref": "1", "source_actor_ref": "0", "amount": {"fixed": 2}, "reason": "撞击伤"},
                        {
                            "kind": "effect",
                            "definition": {
                                "kind": "ongoing_damage",
                                "target_ref": "1",
                                "description": "衣角着火",
                                "amount": {"fixed": 1},
                                "trigger": "round_end",
                                "duration": {"kind": "occurrences", "count": 2},
                            },
                            "reason": "引燃",
                        },
                        {"kind": "drop_weapon", "actor_ref": "1", "weapon_name": enemy_weapon_name, "reason": "被缴械"},
                    ],
                },
            }
        }).action
        engine.propose("s_t04", state, maneuver, "op1")
        self.assertEqual(state["actors"]["1"]["hp"], hp1_before)
        self.assertEqual(state["actors"]["1"]["weapon_ref"], enemy_weapon_ref)
        self.assertEqual(len(state["effects"]), 0)

        resp = Propose.model_validate({"action": {"action_type": "dodge", "respond_to": state["exchange"]["id"]}}).action
        engine.propose("s_t04", state, resp, "op2")
        conf = engine.confirmation(state)
        engine.confirm("s_t04", state, conf["ref"])

        self.assertEqual(state["actors"]["1"]["hp"], hp1_before - 2)
        self.assertEqual(state["actors"]["1"]["weapon_ref"], "unarmed_1")
        self.assertIsNone(state["weapons"][enemy_weapon_ref]["holder"])
        self.assertEqual(len(state["effects"]), 1)
        self.assertIn("目标失去平衡", str(state["results"]))
        dec = engine.decision(state)
        self.assertEqual(dec["kind"], "resolution")
        self.assertEqual(state["flow"]["ctx"]["currentPlayer"], "0")
        engine.finalize_resolution(state, True)
        self.assertEqual(state["flow"]["ctx"]["currentPlayer"], "1")

    # ---------------- T04b: 缴械成功 + 目标反击 完整 Combat 工作流 ----------------
    def test_T04b_disarm_success_vs_fight_back_full_combat_context(self):
        self._disarm_workflow(interrupt=False)

    def test_disarm_restart_after_resolution_interrupt(self):
        self._disarm_workflow(interrupt=True)

    def _disarm_workflow(self, interrupt):
        c_tmp, _ = self.make_combat(1, 0)
        sid_t, _ = c_tmp.new("rules", "attack", "duel", "club")
        st_t = self._raw_state(sid_t)
        w1_ref = st_t["actors"]["1"]["weapon_ref"]
        w1_name = weapons.profile(st_t["weapons"][w1_ref]["profile_ref"], self.cat)["name"]

        script = [
            tool_call("declare_combat_maneuver", {
                "actor_ref": "0", "target_ref": "1", "goal": "夺下敌方武器",
                "on_success": {
                    "description": "打掉敌方武器",
                    "consequences": [
                        {"kind": "drop_weapon", "actor_ref": "1", "weapon_name": w1_name, "reason": "被缴械"},
                    ],
                },
            }, "c1"),
            tool_call("respond_to_attack", {"response": "fight_back", "weapon_name": w1_name}, "c2"),
            finish_call("请确认战技对抗检定。", call_id="c3"),
            finish_call("缴械成功，进入下一行动。", call_id="c4"),
            lambda msgs, _t: tool_call("complete_action", {"actor_ref": "1", "description": None}, "c5"),
            finish_call("轮到你行动。", call_id="c6"),
        ]
        model = ScriptedModel(script[:3]+[RuntimeError("interrupt resolution")] if interrupt else script)
        combat, rng = self.make_combat(0, 1, 9, 9, model=model)
        sid, _ = combat.new("model", "attack", "duel", "club")
        pub0 = combat.public(sid)
        r1 = combat.submit(sid, Command(command_id="m1", expected_version=pub0["version"], action="message", message="夺下武器"))
        self.assertEqual(r1["confirmation"]["kind"], "exchange_check")
        confirm=Command(command_id="m2", expected_version=r1["version"], action="confirm", confirmation_ref=r1["confirmation"]["ref"])
        r2 = combat.submit(sid, confirm)
        ctx=read_messages(model.messages[3])
        self.assertEqual(ctx["pending_decision"]["kind"], "resolution")
        self.assertEqual(ctx["exchange"]["defense_weapon_name"], w1_name)
        self.assertNotIn("defense_binding",ctx["exchange"])
        self.assertEqual(ctx["actors"]["1"]["equipment"]["current"], "徒手")
        self.assertIn(w1_name,ctx["unheld_equipment"])
        if interrupt:
            self.assertTrue(r2["paused"])
            mid=self._raw_state(sid)
            self.store=Store(self.db)
            self.flow=Flow()
            resumed=ScriptedModel(script[3:])
            combat,_=self.make_combat(model=resumed)
            self.assertEqual(combat.submit(sid,confirm),r2)
            self.assertEqual(resumed.calls,0)
            retry=Command(command_id="m3",expected_version=r2["version"],action="continue",work_ref=r2["work_ref"])
            r2=combat.submit(sid,retry)
            self.assertEqual(combat.submit(sid,retry),r2)
            self.assertEqual(combat.submit(sid,confirm),r2)
            self.assertEqual(mid["rolls"],self._raw_state(sid)["rolls"])
            self.assertEqual(mid["weapons"],self._raw_state(sid)["weapons"])
        self.assertEqual(rng.calls,4)
        self.assertFalse(r2["paused"])
        self.assertEqual(r2["round"],2)
        self.assertIsNone(self._raw_state(sid)["weapons"][w1_ref]["holder"])
        self.assertEqual(self._raw_state(sid)["actors"]["1"]["weapon_ref"], "unarmed_1")

    # ---------------- T05: 取消按钮 ----------------
    def test_T05_cancel_button_before_roll_and_reject_after_roll(self):
        rng = FixedRng(0, 2, 9, 5, 4, 4)
        engine = Engine(self.store, self.flow, rng, self.cat)
        state = engine.initial("rules", "attack", "duel", "club")
        maneuver = Propose.model_validate({
            "action": {
                "action_type": "combat_maneuver",
                "actor_ref": "0",
                "target_ref": "1",
                "goal": "推开",
                "on_success": {
                    "description": "推开",
                    "consequences": [{"kind": "damage", "target_ref": "1", "amount": {"fixed": 3}, "reason": "撞墙"}],
                },
            }
        }).action
        engine.propose("s_t05", state, maneuver, "op1")
        resp = Propose.model_validate({"action": {"action_type": "dodge", "respond_to": state["exchange"]["id"]}}).action
        engine.propose("s_t05", state, resp, "op2")
        conf = engine.confirmation(state)
        self.assertTrue(conf["modifiable"])
        engine.modify("s_t05",state)
        self.assertEqual(rng.calls, 0)
        self.assertIsNone(state["exchange"])
        self.assertEqual(state["flow"]["ctx"]["currentPlayer"], "0")

        state2 = engine.initial("rules", "defend", "duel", "club")
        resp2 = Propose.model_validate({"action": {"action_type": "dodge", "respond_to": state2["exchange"]["id"]}}).action
        engine.propose("s_t05_b", state2, resp2, "op3")
        engine.modify("s_t05_b",state2)
        self.assertIsNotNone(state2["exchange"])
        self.assertEqual(state2["exchange"]["attacker"], "1")
        self.assertIsNone(state2["exchange"]["response"])

        state3 = engine.initial("rules", "attack", "duel", "club")
        a1 = Propose.model_validate({"action": {"action_type": "melee_attack", "actor_ref": "0", "target_ref": "1", "weapon_ref": state3["actors"]["0"]["weapon_ref"]}}).action
        engine.propose("s_t05_c", state3, a1, "op4")
        a2 = Propose.model_validate({"action": {"action_type": "dodge", "respond_to": state3["exchange"]["id"]}}).action
        engine.propose("s_t05_c", state3, a2, "op5")
        engine.confirm("s_t05_c", state3, engine.confirmation(state3)["ref"])
        dmg_conf = engine.confirmation(state3)
        self.assertEqual(dmg_conf["kind"], "damage")
        self.assertFalse(dmg_conf["modifiable"])
        with self.assertRaises(DemoError):
            engine.modify("s_t05_c",state3)

    # ---------------- T06: 通用伤害 ----------------
    def test_T06_special_damage_fixed_random_zero_and_invalid(self):
        rng = FixedRng(3)
        engine = Engine(self.store, self.flow, rng, self.cat)
        state = engine.initial("rules", "attack", "duel", "club")
        hp1 = state["actors"]["1"]["hp"]

        d0 = Propose.model_validate({"action": {"action_type": "combat_damage", "target_ref": "1", "amount": {"fixed": 0}, "reason": "擦伤"}}).action
        engine.propose("s_t06", state, d0, "op0")
        self.assertEqual(rng.calls, 0)
        self.assertEqual(state["actors"]["1"]["hp"], hp1)
        engine.finalize_resolution(state, False)

        d3 = Propose.model_validate({"action": {"action_type": "combat_damage", "target_ref": "1", "amount": {"fixed": 3}, "reason": "坠落"}}).action
        engine.propose("s_t06", state, d3, "op1")
        self.assertEqual(rng.calls, 0)
        self.assertEqual(state["actors"]["1"]["hp"], hp1 - 3)
        engine.finalize_resolution(state, False)

        dr = Propose.model_validate({"action": {"action_type": "combat_damage", "target_ref": "0", "amount": {"dice": "1d6"}, "reason": "火焰灼烧"}}).action
        engine.propose("s_t06", state, dr, "op2")
        conf = engine.confirmation(state)
        self.assertEqual(conf["kind"], "damage")
        self.assertEqual(rng.calls, 0)
        hp0 = state["actors"]["0"]["hp"]
        engine.confirm("s_t06", state, conf["ref"])
        self.assertEqual(rng.calls, 1)
        self.assertEqual(state["actors"]["0"]["hp"], hp0 - 4)

        bad1 = Propose.model_validate({"action": {"action_type": "combat_damage", "target_ref": "1", "amount": {"dice": "3"}, "reason": "bad"}}).action
        with self.assertRaises(DemoError):
            engine.propose("s_t06", state, bad1, "op_b1")
        bad2 = Propose.model_validate({"action": {"action_type": "combat_damage", "target_ref": "1", "amount": {"dice": "1d4-2"}, "reason": "bad"}}).action
        with self.assertRaises(DemoError):
            engine.propose("s_t06", state, bad2, "op_b2")

    # ---------------- T07: 重伤/CON/濒死/死亡/急救与恢复参战 ----------------
    def test_T07_major_wound_con_dying_dead_first_aid_and_participation_recovery(self):
        rng = FixedRng(9, 9)
        engine = Engine(self.store, self.flow, rng, self.cat)
        state = engine.initial("rules", "attack", "duel", "club")
        state["actors"]["0"]["hp"] = 12
        state["actors"]["0"]["max_hp"] = 12
        d6 = Propose.model_validate({"action": {"action_type": "combat_damage", "target_ref": "0", "amount": {"fixed": 6}, "reason": "重击"}}).action
        engine.propose("s_t07", state, d6, "op1")
        self.assertTrue(state["actors"]["0"]["major_wound"])
        conf = engine.confirmation(state)
        self.assertEqual(conf["kind"], "constitution")
        engine.confirm("s_t07", state, conf["ref"])
        self.assertEqual(state["actors"]["0"]["status"], "unconscious")
        self.assertTrue(state["actors"]["0"]["can_participate"])
        engine.finalize_resolution(state, False)

        # Further 6 damage -> HP=0 with major wound -> dying
        d6_2 = Propose.model_validate({"action": {"action_type": "combat_damage", "target_ref": "0", "amount": {"fixed": 6}, "reason": "补刀"}}).action
        engine.propose("s_t07", state, d6_2, "op2")
        self.assertEqual(state["actors"]["0"]["hp"], 0)
        self.assertEqual(state["actors"]["0"]["status"], "dying")
        engine.finalize_resolution(state, False)

        # First aid on dying ally in squad -> stabilizes without auto-toggling can_participate
        rng_fa = FixedRng(0, 1)
        engine_fa = Engine(self.store, self.flow, rng_fa, self.cat)
        st_sq = engine_fa.initial("rules", "attack", "squad", "club")
        st_sq["actors"]["1"]["hp"] = 0
        st_sq["actors"]["1"]["major_wound"] = True
        st_sq["actors"]["1"]["status"] = "dying"
        st_sq["actors"]["1"]["can_participate"] = False
        fa = Propose.model_validate({"action": {"action_type": "first_aid", "actor_ref": "0", "target_ref": "1"}}).action
        engine_fa.propose("s_t07_fa", st_sq, fa, "op_fa1")
        engine_fa.confirm("s_t07_fa", st_sq, engine_fa.confirmation(st_sq)["ref"])
        self.assertEqual(st_sq["actors"]["1"]["hp"], 1)
        self.assertFalse(st_sq["actors"]["1"]["can_participate"])
        rec = Propose.model_validate({"action": {"action_type": "combat_participation", "actor_ref": "1", "can_participate": True, "reason": "急救稳住后重新参战"}}).action
        engine_fa.propose("s_t07_fa", st_sq, rec, "op_fa2")
        self.assertTrue(st_sq["actors"]["1"]["can_participate"])

        # Single hit >= max_hp -> instant dead
        engine_d = Engine(self.store, self.flow, FixedRng(1, 0), self.cat)
        st_d = engine_d.initial("rules", "attack", "duel", "club")
        max_hp = st_d["actors"]["1"]["max_hp"]
        lethal = Propose.model_validate({"action": {"action_type": "combat_damage", "target_ref": "1", "amount": {"fixed": max_hp}, "reason": "致命一击"}}).action
        engine_d.propose("s_t07_dead", st_d, lethal, "op_dead")
        self.assertEqual(st_d["actors"]["1"]["hp"], 0)
        self.assertEqual(st_d["actors"]["1"]["status"], "dead")

    # ---------------- T08 & T09: 周期效果边界、修改与结束 ----------------
    def test_T08_T09_periodic_effect_boundary_update_and_end(self):
        rng = FixedRng(2, 2)
        engine = Engine(self.store, self.flow, rng, self.cat)
        state = engine.initial("rules", "attack", "duel", "club")
        hp1 = state["actors"]["1"]["hp"]

        add_eff = Propose.model_validate({
            "action": {
                "action_type": "combat_schedule",
                "operation": "add",
                "definition": {
                    "kind": "ongoing_damage",
                    "target_ref": "1",
                    "description": "燃烧",
                    "amount": {"fixed": 2},
                    "trigger": "round_end",
                    "duration": {"kind": "occurrences", "count": 2},
                },
                "reason": "着火",
            }
        }).action
        engine.propose("s_t08", state, add_eff, "op_add")
        self.assertEqual(state["actors"]["1"]["hp"], hp1)
        eff_id = next(iter(state["effects"].keys()))

        p0 = Propose.model_validate({"action": {"action_type": "pass", "actor_ref": "0"}}).action
        p1 = Propose.model_validate({"action": {"action_type": "pass", "actor_ref": "1"}}).action
        engine.propose("s_t08", state, p0, "op_p0")
        engine.propose("s_t08", state, p1, "op_p1")
        self.assertEqual(state["flow"]["G"]["round"], 2)
        self.assertEqual(state["actors"]["1"]["hp"], hp1 - 2)
        self.assertEqual(state["effects"][eff_id]["triggered"], 1)
        self.assertEqual(state["effects"][eff_id]["remaining"], 1)

        upd_eff = Propose.model_validate({
            "action": {
                "action_type": "combat_schedule",
                "operation": "update",
                "schedule_ref": eff_id,
                "definition": {
                    "kind": "ongoing_damage",
                    "target_ref": "1",
                    "description": "火势减弱",
                    "amount": {"fixed": 1},
                    "trigger": "round_end",
                    "duration": {"kind": "occurrences", "count": 2},
                },
                "reason": "拍打火焰",
            }
        }).action
        engine.propose("s_t08", state, upd_eff, "op_upd")
        self.assertEqual(state["effects"][eff_id]["remaining"], 1)

        bad_upd = Propose.model_validate({
            "action": {
                "action_type": "combat_schedule",
                "operation": "update",
                "schedule_ref": eff_id,
                "definition": {
                    "kind": "ongoing_damage",
                    "target_ref": "0",
                    "description": "换目标",
                    "amount": {"fixed": 1},
                    "trigger": "round_end",
                    "duration": {"kind": "occurrences", "count": 2},
                },
                "reason": "bad",
            }
        }).action
        with self.assertRaises(DemoError):
            engine.propose("s_t08", state, bad_upd, "op_bad_upd")

        engine.finalize_resolution(state, False)
        engine.propose("s_t08", state, p0, "op_p0_2")
        engine.propose("s_t08", state, p1, "op_p1_2")
        self.assertEqual(state["actors"]["1"]["hp"], hp1 - 3)
        self.assertEqual(state["effects"][eff_id]["remaining"], 0)
        self.assertFalse(state["effects"][eff_id]["active"])

        end_again = Propose.model_validate({
            "action": {"action_type": "combat_schedule", "operation": "end", "schedule_ref": eff_id, "reason": "dup"}
        }).action
        with self.assertRaises(DemoError):
            engine.propose("s_t08", state, end_again, "op_end_dup")

    # ---------------- T10: 参战调度 ----------------
    def test_T10_participation_waiting_and_recovery(self):
        engine = Engine(self.store, self.flow, FixedRng(1, 0), self.cat)
        state = engine.initial("rules", "attack", "duel", "club")
        for ref in ("0", "1"):
            sp = Propose.model_validate({"action": {"action_type": "combat_participation", "actor_ref": ref, "can_participate": False, "reason": "暂离"}}).action
            engine.propose("s_t10", state, sp, f"op_dis_{ref}")
        self.assertTrue(state["flow"]["G"]["waiting"])
        self.assertIsNone(state["flow"]["ctx"].get("gameover"))

        sp_rec = Propose.model_validate({"action": {"action_type": "combat_participation", "actor_ref": "0", "can_participate": True, "reason": "恢复"}}).action
        engine.propose("s_t10", state, sp_rec, "op_rec_0")
        self.assertFalse(state["flow"]["G"]["waiting"])
        self.assertEqual(state["flow"]["ctx"]["currentPlayer"], "0")
        self.assertIsNone(state["flow"]["ctx"].get("gameover"))

    # ---------------- T11: 正常复核后继续推进 + 废弃参数拒绝 ----------------
    def test_T11_resolution_continue_advances_and_rejects_retired_field(self):
        combat_tmp, _ = self.make_combat(1, 0)
        sid_tmp, _ = combat_tmp.new("rules", "attack", "duel", "club")
        w0 = self._raw_state(sid_tmp)["actors"]["0"]["weapon_ref"]
        w0_name = weapons.profile(self._raw_state(sid_tmp)["weapons"][w0]["profile_ref"], self.cat)["name"]

        script = [
            tool_call("declare_melee_attack", {"actor_ref": "0", "target_ref": "1", "weapon_name": w0_name}, "c1"),
            tool_call("respond_to_attack", {"response": "dodge", "weapon_name": None}, "c2"),
            finish_call("请确认攻击。", call_id="c3"),
            finish_call("命中，请确认伤害。", call_id="c4"),
            tool_call("finish_combat_reply", {"reply":"旧参数","pending_ref":"stale_ref_999"}, "c5_bad"),
            finish_call("复核完成，继续推进。", end_combat=False, call_id="c5_ok"),
            tool_call("complete_action", {"actor_ref": "1", "description": None}, "c6"),
            finish_call("敌方观望，轮到你行动。", end_combat=False, call_id="c7"),
        ]
        model = ScriptedModel(script)
        combat, _rng = self.make_combat(0, 2, 9, 5, 1, model=model)
        sid, _ = combat.new("model", "attack", "duel", "club")
        created = combat.public(sid)

        r1 = combat.submit(sid, Command(command_id="cmd1", expected_version=created["version"], action="attack", target_ref="1"))
        r2 = combat.submit(sid, Command(command_id="cmd2", expected_version=r1["version"], action="confirm", confirmation_ref=r1["confirmation"]["ref"]))
        r3 = combat.submit(sid, Command(command_id="cmd3", expected_version=r2["version"], action="confirm", confirmation_ref=r2["confirmation"]["ref"]))
        self.assertFalse(r3["paused"])
        self.assertFalse(r3["ended"])
        self.assertEqual(r3["round"], 2)
        self.assertIn("attack", r3["allowed"])

    # ---------------- T12: 明确结束 + 强制伤害/CON 待办期间拒绝结束 ----------------
    def test_T12_explicit_end_and_reject_during_damage_or_con_pending(self):
        engine = Engine(self.store, self.flow, FixedRng(0, 2, 9, 5), self.cat)
        state = engine.initial("rules", "attack", "duel", "club")
        a1 = Propose.model_validate({"action": {"action_type": "melee_attack", "actor_ref": "0", "target_ref": "1", "weapon_ref": state["actors"]["0"]["weapon_ref"]}}).action
        engine.propose("s_t12", state, a1, "op1")
        with self.assertRaises(DemoError):
            engine.end_combat(state)

        a2 = Propose.model_validate({"action": {"action_type": "dodge", "respond_to": state["exchange"]["id"]}}).action
        engine.propose("s_t12", state, a2, "op2")
        engine.confirm("s_t12", state, engine.confirmation(state)["ref"])
        self.assertEqual(engine.confirmation(state)["kind"], "damage")
        with self.assertRaises(DemoError):
            engine.end_combat(state)

        engine2 = Engine(self.store, self.flow, FixedRng(9, 9), self.cat)
        st2 = engine2.initial("rules", "attack", "duel", "club")
        st2["actors"]["0"]["hp"] = 12
        st2["actors"]["0"]["max_hp"] = 12
        d6 = Propose.model_validate({"action": {"action_type": "combat_damage", "target_ref": "0", "amount": {"fixed": 6}, "reason": "重击"}}).action
        engine2.propose("s_t12_con", st2, d6, "op_con")
        self.assertEqual(engine2.confirmation(st2)["kind"], "constitution")
        with self.assertRaises(DemoError):
            engine2.end_combat(st2)

    # ---------------- T13: 问答只读与权限边界 ----------------
    def test_T13_question_readonly_blocks_end_combat_and_new_tools(self):
        script = [
            finish_call("试图结束", end_combat=True, call_id="q1"),
            finish_call("仅回答规则问题。", end_combat=False, call_id="q2"),
        ]
        model = ScriptedModel(script)
        combat, _rng = self.make_combat(1, 0, model=model)
        sid, _ = combat.new("model", "attack", "duel", "club")
        created = combat.public(sid)
        before = self._raw_state(sid)

        r = combat.submit(sid, Command(command_id="q_cmd", expected_version=created["version"], action="message", request_kind="question", message="现在能结束吗？"))
        self.assertFalse(r["ended"])
        self.assertFalse(r["paused"])
        self.assertEqual(model.seen_tools[0], ["finish_combat_reply"])
        after = self._raw_state(sid)
        self.assertEqual(before["actors"], after["actors"])
        self.assertEqual(before["flow"], after["flow"])

    # ---------------- T14: 真实伤害 + 周期触发 + 重启恢复幂等 ----------------
    def test_T14_restart_recovery_idempotency_after_damage_and_periodic_effect(self):
        script1 = [
            tool_call("apply_combat_damage", {"target_ref": "1", "source_actor_ref": "0", "amount": {"fixed": 2}, "reason": "灼伤"}, "c1"),
            tool_call("manage_combat_schedule", {
                "operation": "add",
                "definition": {
                    "kind": "ongoing_damage",
                    "target_ref": "1",
                    "description": "持续灼烧",
                    "amount": {"fixed": 1},
                    "trigger": "round_end",
                    "duration": {"kind": "occurrences", "count": 2},
                },
                "reason": "引燃",
            }, "c2"),
            RuntimeError("injected_crash_before_finish"),
        ]
        model1 = ScriptedModel(script1)
        combat1, _rng1 = self.make_combat(1, 0, model=model1)
        sid, _ = combat1.new("model", "attack", "duel", "club")
        hp1_init = self._raw_state(sid)["actors"]["1"]["hp"]
        created = combat1.public(sid)

        cmd = Command(command_id="c_t14_dmg", expected_version=created["version"], action="message", message="投掷火油")
        paused = combat1.submit(sid, cmd)
        self.assertTrue(paused["paused"])
        st_mid = self._raw_state(sid)
        self.assertEqual(st_mid["actors"]["1"]["hp"], hp1_init - 2)
        self.assertEqual(len(st_mid["effects"]), 1)

        # Simulate process restart: new Store, new Flow, new Combat pointing to same SQLite
        store2 = Store(self.db)
        flow2 = Flow()
        script2 = [
            finish_call("复核火油效果。", end_combat=False, call_id="c3"),
            finish_call("敌方衣角起火，请继续你的行动。", end_combat=False, call_id="c4"),
        ]
        model2 = ScriptedModel(script2)
        combat2 = Combat(store2, flow2, agent=Agent(store2, model=model2, catalogue=self.cat), randbelow=FixedRng(1, 0), catalogue=self.cat)

        self.assertEqual(combat2.submit(sid, cmd), paused)
        self.assertEqual(model2.calls, 0)

        cont = combat2.submit(sid, Command(command_id="c_t14_cont", expected_version=paused["version"], action="continue", work_ref=paused["work_ref"]))
        self.assertFalse(cont["paused"])
        st_after = self._raw_state(sid)
        self.assertEqual(st_after["actors"]["1"]["hp"], hp1_init - 2)
        self.assertEqual(len(st_after["effects"]), 1)

    # ---------------- T15: 公开效果、确认卡与结果隐私边界 ----------------
    def test_T15_public_effects_confirmation_card_and_results_privacy(self):
        combat, _ = self.make_combat(0, 2, 9, 5, 3)
        sid, _ = combat.new("rules", "attack", "duel", "club")
        version, state = self.store.state(sid)
        add_eff = Propose.model_validate({
            "action": {
                "action_type": "combat_schedule",
                "operation": "add",
                "definition": {
                    "kind": "ongoing_damage",
                    "target_ref": "1",
                    "description": "毒雾灼烧",
                    "amount": {"dice": "1d3"},
                    "trigger": "round_end",
                    "duration": {"kind": "occurrences", "count": 2},
                },
                "reason": "中毒",
            }
        }).action
        combat.engine.propose(sid, state, add_eff, "op_eff")
        self.store.save(sid, version, state)

        pub0 = combat.public(sid)
        self.assertEqual(len(pub0["effects"]), 1)
        self.assertEqual(pub0["effects"][0]["description"], "毒雾灼烧")
        self.assertEqual(pub0["effects"][0]["remaining"], 2)
        self.assertNotIn("amount", pub0["effects"][0])

        r1 = combat.submit(sid, Command(command_id="p1", expected_version=pub0["version"], action="attack", target_ref="1"))
        card = r1["confirmation"]
        self.assertIsNotNone(card)
        card_json = json.dumps(card, ensure_ascii=False)
        self.assertNotIn("skills", card_json)
        enemy = next(a for a in r1["actors"] if a["id"] == "1")
        self.assertIn("can_participate", enemy)
        self.assertNotIn("hp", enemy)
        self.assertNotIn("skills", enemy)

    # ---------------- T16: 六人完整轮实际推进到第2轮玩家决策点 ----------------
    def test_T16_squad_complete_round_to_next_round_player_decision(self):
        rolls = [9, 9] * 40
        combat, _rng = self.make_combat(*rolls)
        sid, _ = combat.new("rules", "attack", "squad", "club")
        pub = combat.public(sid)
        self.assertEqual(len(pub["actors"]), 6)
        self.assertEqual(pub["round"], 1)

        step = 0
        pub = combat.submit(sid, Command(command_id=f"sq_{step}", expected_version=pub["version"], action="pass"))
        while not pub["ended"] and not (pub["round"] >= 2 and "attack" in pub["allowed"]):
            step += 1
            self.assertLess(step, 30, f"did not reach round 2 player turn: round={pub['round']}, allowed={pub['allowed']}, conf={pub['confirmation']}")
            if pub["confirmation"]:
                pub = combat.submit(sid, Command(command_id=f"sq_{step}", expected_version=pub["version"], action="confirm", confirmation_ref=pub["confirmation"]["ref"]))
            elif "dodge" in pub["allowed"]:
                pub = combat.submit(sid, Command(command_id=f"sq_{step}", expected_version=pub["version"], action="dodge"))
            else:
                self.fail(f"unexpected state: {pub['allowed']}")

        self.assertEqual(pub["round"], 2)
        self.assertIn("attack", pub["allowed"])
        self.assertIn("pass", pub["allowed"])
        self.assertFalse(pub["paused"])
        st = self._raw_state(sid)
        self.assertEqual(st["flow"]["ctx"]["currentPlayer"], "0")
        self.assertEqual(len(st["flow"]["G"]["order"]), 6)


if __name__ == "__main__":
    unittest.main()
