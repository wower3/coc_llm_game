"""Director-adjudicated item ownership with real flow, evidence and resume."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from fastapi.testclient import TestClient
from pydantic import ValidationError

from demos.combat.src import names
from demos.combat.src.app import create_app
from demos.combat.src.contracts import Command, DemoError, MODELS, Propose, TOOL_SETS
from demos.combat.src.runtime import Agent, Combat
from demos.combat.src.storage import Store
from demos.combat.tests.test_chg384_matrix import ScriptedModel, tool_call, finish_call
from demos.combat.tests.test_combat_demo import Sequence
from demos.combat.tests.text_input import read_feedback, read_messages


def change(holder, item="红旗", **kwargs):
    return {"action":dict(action_type="drop_item" if holder is None else "take_item",
                          actor_ref=holder if holder is not None else "0", item_name=item,
                          reason="双方完成交接。", **kwargs)}


class HolderTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.sqlite3"
        self.rng = Sequence(0,1,9,9)
        self.open()
        self.sid,_ = self.game.new("model","attack","squad")
        self.version,self.state = self.store.state(self.sid)
        self.state["objects"]["flag"] = dict(name="红旗",holder="1",revision=0)
        self.work = self.game._work(self.state,self.command("start"))
        self.serial = 0

    def open(self, *script):
        self.store = Store(self.path)
        self.model = ScriptedModel(script)
        self.game = Combat(self.store, agent=Agent(self.store,model=self.model),randbelow=self.rng)

    def command(self, cid, action="message", **kwargs):
        if action=="message":
            kwargs.setdefault("message","我去争夺红旗。")
        return Command(command_id=cid,expected_version=self.store.state(self.sid)[0],
                       action=action,**kwargs)

    def tool(self, args):
        self.serial += 1
        return self.game._tool(self.sid,self.state,self.work,"manage_equipment",args,str(self.serial))[0]

    def test_schema_reuses_take_and_drop_without_separate_holder_action(self):
        self.assertEqual(len(TOOL_SETS["action"]),11)
        spec=next(t["function"] for t in TOOL_SETS["action"] if t["function"]["name"]=="manage_equipment")
        selection=spec["parameters"]["$defs"]["ItemSelection"]
        self.assertEqual(set(selection["required"]),{"action_type","actor_ref","item_name","reason"})
        self.assertEqual(set(selection["properties"]),set(selection["required"])|{"from_holder"})
        self.assertNotIn("update_holder",str(spec))
        for field in selection["required"]:
            data=change("2")
            del data["action"][field]
            with self.assertRaises(ValidationError):
                MODELS["manage_equipment"].model_validate(data)
        with self.assertRaises(ValidationError):
            MODELS["manage_equipment"].model_validate({"action":dict(action_type="update_holder",
                holder="2",item_name="红旗",reason="交接。")})

    def complete(self, who, description):
        self.serial += 1
        return self.game._tool(self.sid,self.state,self.work,"complete_action",
                               dict(actor_ref=who,description=description),str(self.serial))[0]

    def test_four_equipment_operations_reject_embedded_cost(self):
        spec=next(t["function"] for t in TOOL_SETS["action"] if t["function"]["name"]=="manage_equipment")
        self.assertNotIn("uses_action",str(spec))
        for args in (change("0"),change(None),
                     {"action":dict(action_type="acquire_item",actor_ref="0",name="毛巾",weapon_type=None,reason="筐内。")},
                     {"action":dict(action_type="equip_weapon",actor_ref="0",weapon_name="徒手",reason="换用。")}):
            MODELS["manage_equipment"].model_validate(args)
            for cost in (True,False):
                with self.subTest(kind=args["action"]["action_type"],cost=cost):
                    with self.assertRaises(ValidationError):
                        MODELS["manage_equipment"].model_validate({"action":dict(args["action"],uses_action=cost)})

    def test_remote_pickup_charged_once_after_update(self):
        self.state["objects"]["flag"]["holder"]=None
        before=deepcopy(self.state["flow"])
        self.tool(change("0"))
        self.assertEqual(self.state["objects"]["flag"]["holder"],"0")
        self.assertFalse(self.work["player_action_used"])
        self.assertEqual(self.state["flow"],before)
        self.complete("0","跑到场地另一端拿到红旗。")
        self.assertTrue(self.work["player_action_used"])
        self.assertEqual(self.game.engine.decision(self.state)["actor_ref"],"1")
        with self.assertRaisesRegex(DemoError,"pending_player_choice"):
            self.complete("0","再次结束。")
        self.assertEqual(len(self.state["events"]),2)

    def test_drop_and_repeat_preserve_player_choice(self):
        self.tool(change(None))
        before=deepcopy(self.state)
        self.assertEqual(self.tool(change(None))["status"],"unchanged")
        self.assertEqual(before,self.state)
        self.assertFalse(self.work["player_action_used"])
        self.complete("0","将旗送到指定地点放下。")
        self.assertEqual(self.game.engine.decision(self.state)["actor_ref"],"1")

    def test_npc_giver_pays_after_transfer_to_player(self):
        self.state["objects"]["flag"]["holder"]="4"
        self.complete("0","林岚前往接应。")
        self.complete("1","领头者走开。")
        before=deepcopy(self.state["flow"])
        self.tool(change("0",from_holder="4"))
        self.assertEqual(self.state["flow"],before)
        self.assertEqual(self.state["objects"]["flag"]["holder"],"0")
        with self.assertRaisesRegex(DemoError,"pending_player_choice"):
            self.complete("0","由接收人结束。")
        self.complete("4","沈宁跑来递旗。")
        self.assertEqual(self.game.engine.decision(self.state)["actor_ref"],"2")
        self.assertEqual(self.state["objects"]["flag"]["revision"],1)

    def test_acquisition_after_check_preserves_pending_advance(self):
        self.game._tool(self.sid,self.state,self.work,"request_combat_check",dict(
            actor_ref="0",statistic="跳跃",difficulty="regular",reason="越过水沟找回毛巾。",
            uses_action=True,success_description="顺利越过水沟。",failure_description="被水沟挡住。"),"jump")
        get_towel={"action":dict(action_type="acquire_item",actor_ref="0",name="毛巾",
                                weapon_type=None,reason="水沟另一边的毛巾。")}
        with self.assertRaises(DemoError):
            self.tool(get_towel)
        self.game.engine.confirm(self.sid,self.state,self.state["steps"][0]["id"])
        self.assertTrue(self.state["rolls"][0]["passed"])
        pending=deepcopy(self.state["resolution"])
        self.assertEqual(pending["advance_actor"],"0")
        self.tool(get_towel)
        self.assertEqual(self.state["resolution"],pending)
        self.assertEqual(sum(o["name"]=="毛巾" for o in self.state["objects"].values()),1)
        with self.assertRaises(DemoError):
            self.complete("0","试图额外消耗行动。")
        self.game.engine.finalize_resolution(self.state)
        self.assertEqual(self.game.engine.decision(self.state)["actor_ref"],"1")
        self.assertEqual(len(self.state["rolls"]),1)

    def test_restart_between_transfer_and_completion(self):
        self.state["objects"]["flag"]["holder"]="4"
        self.store.save(self.sid,self.version,self.state)
        def skip(who):
            return tool_call("complete_action",dict(actor_ref=who),"skip"+who)
        self.model.script.extend([skip("0"),skip("1"),
            tool_call("manage_equipment",change("0",from_holder="4"),"transfer"),
            ConnectionError("pause before completing giver action")])
        command=self.command("run",message="我留在原地接应，让沈宁把旗递给我。")
        p=self.game.submit(self.sid,command)
        self.assertTrue(p["paused"])
        state=self.store.state(self.sid)[1]
        self.assertEqual(state["objects"]["flag"]["holder"],"0")
        self.assertEqual(self.game.engine.decision(state)["actor_ref"],"4")
        self.open(tool_call("complete_action",dict(actor_ref="4",description="沈宁跑来完成交接。"),"cost"),
                  skip("2"),skip("3"),skip("5"),finish_call("旗已交到你手中。"))
        self.assertEqual(self.game.submit(self.sid,command),p)
        resume=self.command("resume","continue",work_ref=p["work_ref"])
        q=self.game.submit(self.sid,resume)
        self.assertFalse(q["paused"])
        self.assertEqual(self.game.submit(self.sid,resume),q)
        final=self.store.state(self.sid)[1]
        self.assertEqual(q["round"],2)
        self.assertEqual(self.game.engine.decision(final)["actor_ref"],"0")
        self.assertEqual(final["objects"]["flag"]["revision"],1)
        self.assertEqual(self.model.calls,5)

    def test_transfer_other_people_during_player_choice_no_cost_or_advance(self):
        s=self.state
        flow=deepcopy(s["flow"])
        result=self.tool(change("2"))
        self.assertEqual(s["objects"]["flag"]["holder"],"2")
        self.assertEqual(s["flow"],flow)
        self.assertFalse(self.work["player_action_used"])
        self.assertEqual(s["actors"]["1"]["revision"],1)
        self.assertEqual(s["actors"]["2"]["revision"],1)
        self.assertIn("红旗",result["current"]["actors"]["2"]["equipment"]["held"])
        self.assertNotIn("红旗",result["current"]["actors"]["1"]["equipment"]["held"])
        self.assertNotIn("item_ref",result)
        before=deepcopy(s)
        self.assertEqual(self.tool(change("2"))["status"],"already_owned")
        self.assertEqual(before,s)
        self.assertIn("红旗", self.tool(change(None))["current"]["unheld_equipment"])
        self.tool(change("0",from_holder=None))
        self.assertEqual(s["objects"]["flag"]["holder"],"0")
        self.assertEqual(len(s["events"]),3)
        self.assertEqual(len(s["objects"]),1)
        self.assertEqual(self.rng.calls,0)

    def test_dynamic_creation_then_handoff_uses_same_instance(self):
        result=self.tool({"action":dict(action_type="acquire_item",actor_ref="0",name="雨伞",
            weapon_type=None,reason="门边放着一把雨伞。")})
        self.assertEqual(result["item_name"],"雨伞")
        refs=set(self.state["objects"])
        ref,=refs-{"flag"}
        self.assertEqual(self.state["objects"][ref]["holder"],"0")
        self.tool(change("2","雨伞"))
        self.assertEqual(self.state["objects"][ref]["holder"],"2")
        self.assertEqual(set(self.state["objects"]),refs)

    def test_reject_stale_holder_missing_removed_actor_or_inherent_slot(self):
        self.state["objects"]["old"]=dict(name="旧票根",holder="1",removed=True)
        for args in (change("9"), change("2","未登记"), change("2","旧票根"),
                     change("2",from_holder="2"),change("2",from_holder=None),
                     change("2","徒手",from_holder="1"),change("2",from_holder="9")):
            before=deepcopy(self.state)
            with self.assertRaises(DemoError):
                self.tool(args)
            self.assertEqual(before,self.state)

    def test_duplicates_have_to_be_resolved_across_and_within_inventories(self):
        items=self.state["objects"]
        items["other"]=dict(name="红旗",holder="0",revision=0)
        items["unused"]=dict(name="红旗",holder=None,revision=0)
        with self.assertRaisesRegex(DemoError,"ambiguous_item"):
            self.tool(change("2"))
        self.tool(change("1",from_holder=None))
        with self.assertRaisesRegex(DemoError,"ambiguous_item"):
            self.tool(change("2",from_holder="1"))
        self.tool(change("2","红旗（第2件）",from_holder="1"))
        self.assertEqual([items[ref]["holder"] for ref in ("flag","other","unused")],["1","0","2"])

    def test_equipped_instance_detaches_without_replacing_recipients_selection(self):
        s=self.state
        old=s["actors"]["1"]["weapon_ref"]
        current=s["actors"]["2"]["weapon_ref"]
        label=names.item_labels(s,self.game.catalogue,"1")[old]
        self.tool(change("2",label,from_holder="1"))
        self.assertEqual(s["actors"]["1"]["weapon_ref"],"unarmed_1")
        self.assertEqual(s["actors"]["2"]["weapon_ref"],current)
        self.assertEqual(s["weapons"][old]["holder"],"2")
        self.assertEqual(s["weapons"][old]["revision"],1)

    def test_question_cannot_change_ownership(self):
        self.work=self.game._work(self.state,self.command("ask",request_kind="question"))
        before=deepcopy(self.state)
        with self.assertRaisesRegex(DemoError,"read_only_question"):
            self.tool(change(None))
        self.assertEqual(before,self.state)

    def test_confirmed_contest_then_transfer_restart_and_replay(self):
        self.store.save(self.sid,self.version,self.state)
        self.model.script.extend([
            tool_call("declare_combat_maneuver",dict(actor_ref="0",target_ref="1",goal="争取红旗",
                      on_success={"description":"林岚赢下本次争旗。"}),"try"),
            tool_call("respond_to_attack",{"response":"dodge"},"reply"),
            finish_call("等待确认。"),
            tool_call("manage_equipment",change("0"),"transfer"),
            ConnectionError("pause after transfer")])
        card=self.game.submit(self.sid,self.command("begin"))
        self.assertFalse(card["paused"])
        self.state=self.store.state(self.sid)[1]
        self.work=self.game._work(self.state,self.command("pending"))
        with self.assertRaisesRegex(DemoError,"pending_player_choice"):
            self.tool(change("0"))
        self.assertEqual(self.state["objects"]["flag"]["holder"],"1")
        cmd=self.command("roll","confirm",confirmation_ref=card["confirmation"]["ref"])
        paused=self.game.submit(self.sid,cmd)
        self.assertTrue(paused["paused"])
        snapshot=self.store.state(self.sid)[1]
        self.assertEqual(self.game.engine.decision(snapshot)["kind"],"resolution")
        self.assertEqual(snapshot["objects"]["flag"]["holder"],"0")
        with self.assertRaisesRegex(DemoError,"pending_resolution"):
            self.game.engine.propose(self.sid, snapshot, Propose.model_validate({"action":dict(action_type="pass",actor_ref="0")}).action, "extra")
        self.assertEqual([r["value"] for r in snapshot["rolls"]],[10,99])
        self.assertEqual(paused["objects"][0]["holder"],"0")
        delta=read_feedback(self.model.messages[-1][-1]["content"])["update"]
        self.assertEqual(set(delta["actors"]),{"0","1"})
        self.assertIn("红旗",delta["actors"]["0"]["equipment"]["held"])
        self.assertNotIn("红旗",delta["actors"]["1"]["equipment"]["held"])
        self.assertEqual(len(delta["current_command_results"]),1)
        self.open(finish_call("争旗结束。",end_combat=True))
        self.assertEqual(self.game.submit(self.sid,cmd),paused)
        self.assertEqual(self.model.calls,0)
        resume=self.command("resume","continue",work_ref=paused["work_ref"])
        end=self.game.submit(self.sid,resume)
        self.assertTrue(end["ended"])
        self.assertEqual(self.game.submit(self.sid,resume),end)
        final=self.store.state(self.sid)[1]
        self.assertEqual(final["events"],snapshot["events"])
        self.assertEqual(final["objects"],snapshot["objects"])
        self.assertEqual(self.model.calls,1)
        self.assertEqual(self.rng.calls,4)
        current=read_messages(self.model.messages[0])
        self.assertIn("红旗",current["actors"]["0"]["equipment"]["held"])

    def test_flag_contest_between_npcs_then_next_round(self):
        # CHG426: the original holder already took a turn. The winner should
        # receive the same flag before the next actor is given control.
        self.store.save(self.sid,self.version,self.state)
        self.game.engine.randbelow=Sequence(6,2,5,9)
        def skip(who):
            return tool_call("complete_action",dict(actor_ref=who),"skip"+who)
        self.model.script.extend([
            skip("0"),skip("1"),skip("4"),
            tool_call("declare_combat_maneuver",dict(actor_ref="2",target_ref="1",goal="争取红旗",
                      on_success={"description":"周衡赢下争旗。"}),"try"),
            tool_call("respond_to_attack",{"response":"dodge"},"reply"),
            tool_call("manage_equipment",change("2"),"transfer"),
            finish_call("交接完成。",call_id="settle"),
            skip("3"),skip("5"),finish_call("周衡持旗，轮到林岚。")])
        result=self.game.submit(self.sid,self.command("begin",message="我留在原地接应队友，结束行动。"))
        self.assertFalse(result["paused"])
        self.assertEqual(result["round"],2)
        self.assertEqual([r["value"] for r in result["rolls"]],[26,95])
        before,after,next_actor=[read_messages(self.model.messages[i]) for i in (5,6,7)]
        self.assertEqual(before["pending_decision"]["kind"],"resolution")
        self.assertEqual(before["pending_decision"],after["pending_decision"])
        self.assertIn("红旗",before["actors"]["1"]["equipment"]["held"])
        self.assertIn("红旗",after["actors"]["2"]["equipment"]["held"])
        self.assertEqual(next_actor["pending_decision"]["actor_ref"],"3")
        self.assertEqual(result["objects"][0]["holder"],"2")
        self.assertEqual(self.store.state(self.sid)[1]["objects"]["flag"]["revision"],1)

    def test_no_transfer_before_response(self):
        self.game._tool(self.sid,self.state,self.work,"declare_combat_maneuver",
            dict(actor_ref="0",target_ref="1",goal="争取红旗",
                 on_success={"description":"赢下本次争旗。"}),"attempt")
        before=deepcopy(self.state)
        with self.assertRaisesRegex(DemoError,"pending_exchange"):
            self.tool(change("0"))
        self.assertEqual(self.state,before)

    def test_http_new_prop_handoff_and_replay(self):
        model=ScriptedModel([
            tool_call("manage_equipment",{"action":dict(action_type="acquire_item",actor_ref="0",
                name="雨伞",weapon_type=None,reason="门边有伞。")},"new"),
            finish_call("你拿到雨伞。",call_id="got"),
            tool_call("manage_equipment",change("2","雨伞"),"hand"),
            finish_call("周衡接过了雨伞。",call_id="done")])
        app=create_app(self.path.parent/"http.sqlite3",catalogue=self.game.catalogue,
                       agent_factory=lambda store:Agent(store,model=model))
        with TestClient(app) as client:
            p=client.post("/api/new",json={"mode":"model","scenario":"squad","opening":"attack"}).json()
            self.assertEqual(p["objects"],[])
            for cid,line,owner in (("a","拿起门边的雨伞。","0"),("b","我把雨伞递给周衡。","2")):
                body=dict(command_id=cid,expected_version=p["version"],action="message",message=line)
                p=client.post("/api/action",json=body).json()
                self.assertFalse(p["paused"])
                self.assertEqual([(o["name"],o["holder"]) for o in p["objects"]],[("雨伞",owner)])
                self.assertEqual(client.post("/api/combat/input",json=body).json(),p)
                self.assertEqual(client.get("/api/state").json(),p)
            self.assertEqual(model.calls,4)
            self.assertEqual(p["round"],1)
            self.assertEqual(p["rolls"],[])
