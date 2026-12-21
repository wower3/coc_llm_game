"""Seven tool interfaces against actual boardgame.io flow, plans and SQLite."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from pydantic import ValidationError
from demos.combat.src.contracts import Command, DemoError, MODELS, TOOLS, TOOL_SETS
from demos.combat.src.runtime import Agent, Combat
from demos.combat.src.storage import Store
from demos.combat.src import names, weapons
from demos.combat.tests.test_combat_demo import NativeModel
from demos.combat.tests.text_input import read_context, read_feedback
from demos.combat.src.context_view import render_feedback
from demos.combat.src.app import create_app,COOKIE_NAME
from fastapi.testclient import TestClient

TOOLS_EXPECTED=["request_combat_check","declare_melee_attack","respond_to_attack",
                "manage_equipment","first_aid","complete_action","finish_combat_reply",
                "declare_combat_maneuver","apply_combat_damage","manage_combat_schedule",
                "set_combat_participation"]

class NativeToolsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.store=Store(Path(self.tmp.name)/"native.sqlite3")
        self.draws=0;self.serial=0
        def rng(bound):self.draws+=1;return bound-1
        self.model=NativeModel();self.c=Combat(self.store,agent=Agent(self.store,model=self.model),randbelow=rng)
        self.sid,_=self.c.new("model","attack","squad","axe")
        self.s=self.store.state(self.sid)[1]
        self.w=self.work()
    def tearDown(self):self.tmp.cleanup()
    def work(self,kind="action"):
        return self.c._work(self.s,Command(command_id="input",expected_version=0,action="message",message="按明确的选择处理。",request_kind=kind))
    def tool(self,name,args):
        self.serial+=1
        return self.c._tool(self.sid,self.s,self.w,name,args,"native_"+str(self.serial))
    def check(self,**values):
        return self.tool("request_combat_check",{"actor_ref":"0","statistic":"跳跃","difficulty":"hard","reason":"翻越实际障碍",
            "uses_action":False,"success_description":"越过障碍。","failure_description":"仍在原处。",**values})
    def equipment(self,kind,**values):
        return self.tool("manage_equipment",{"action":{"action_type":kind,"actor_ref":"0",
            "reason":"玩家明确选择。",**values}})
    def test_exact_action_tools_and_question_only_finish(self):
        self.assertEqual([t["function"]["name"] for t in TOOLS],TOOLS_EXPECTED)
        self.assertEqual([t["function"]["name"] for t in TOOL_SETS["question"]],["finish_combat_reply"])
        self.assertNotIn("propose_combat_action",MODELS)
        self.assertNotIn("advance_medical_time",MODELS)
    def test_finish_does_not_request_result_identifiers(self):
        for kind in ("action","question"):
            schema=next(t["function"]["parameters"] for t in TOOL_SETS[kind]
                        if t["function"]["name"]=="finish_combat_reply")
            self.assertNotIn("result_refs",schema["properties"])
            self.assertIn("rule_refs",schema["properties"])
        for retired in ([],["general_card"]):
            with self.assertRaises(ValidationError):
                MODELS["finish_combat_reply"].model_validate({"reply":"请确认。","result_refs":retired})

    def test_finish_at_confirmation_needs_no_result_and_keeps_card(self):
        response,_=self.check()
        card=self.c.engine.confirmation(self.s)
        self.assertEqual(response["result_refs"],[])
        result,done=self.tool("finish_combat_reply",{"reply":"请确认这次检定。"})
        self.assertTrue(done)
        self.assertEqual(result["status"],"saved")
        self.assertEqual(card,self.c.engine.confirmation(self.s))
        self.assertEqual(self.draws,0)

    def test_old_tool_and_extra_dice_tool_rejected(self):
        before=deepcopy(self.s)
        for tool in ("propose_combat_action","roll_dice","update_scene_facts","record_scene_action","advance_medical_time"):
            with self.subTest(tool=tool),self.assertRaisesRegex(DemoError,"unknown_tool"):self.tool(tool,{})
        self.assertEqual(self.s,before);self.assertEqual(self.draws,0)
    def test_unicode_names_produce_real_confirmation(self):
        r,_=self.check()
        card=self.c.engine.confirmation(self.s)
        self.assertEqual(card["base_target"],40);self.assertEqual(card["target"],20)
        self.assertEqual(r["status"],"awaiting_roll_confirmation");self.assertEqual(self.draws,0)
        self.c.engine.confirm(self.sid,self.s,card["ref"])
        self.assertEqual(len(self.s["rolls"]),1);self.assertEqual(self.draws,2)
    def test_parentheses_and_registered_aliases_resolve_to_same_skill(self):
        for label in ("格斗（斧）","格斗(斧)"," 格斗 （斧） "):
            self.assertEqual(names.statistic(self.s,"0",label),"axe")
        self.assertEqual(names.statistic(self.s,"0","斗殴"),"brawl")
    def test_unknown_ambiguous_and_missing_values_do_not_mutate_or_roll(self):
        before=deepcopy(self.s)
        for value,code in (("神秘无敌","unknown_statistic"),("格斗","ambiguous_statistic"),("智力","unsupported_statistic")):
            with self.subTest(value=value),self.assertRaisesRegex(DemoError,code):self.check(statistic=value)
            self.assertEqual(self.s,before)
        self.assertEqual(self.draws,0)
    def test_skill_catalogue_does_not_invent_missing_values(self):
        self.s["actors"]["0"]["skills"]["science_chemistry"]=17
        self.s["actors"]["0"]["skill_labels"]={"science_chemistry":"科学（化学）"}
        self.assertIn("科学（化学）",names.catalogue(self.s)["skills"])
        self.assertEqual(names.statistic(self.s,"0","科学（化学）"),"science_chemistry")
        with self.assertRaisesRegex(DemoError,"unsupported_statistic"):names.statistic(self.s,"1","科学（化学）")
    def test_attack_binds_actual_axe_skill_and_does_not_double_roll(self):
        self.s["actors"]["0"]["skills"].update(axe=20,brawl=80)
        r,_=self.tool("declare_melee_attack",{"actor_ref":"0","target_ref":"1","weapon_name":"斧头/镰刀"})
        self.assertEqual(r["status"],"needs_response");self.assertEqual(self.draws,0)
        self.tool("respond_to_attack",{"response":"dodge"})
        card=self.c.engine.confirmation(self.s)
        self.assertEqual(card["label"].removesuffix("检定"),"格斗（斧）")
        self.assertEqual(card["target"],20);self.assertEqual(self.draws,0)
    def test_defense_schema_requires_weapon_only_for_fight_back(self):
        model=MODELS["respond_to_attack"]
        for args in ({"response":"fight_back"},{"response":"dodge","weapon_name":"小刀"}):
            with self.assertRaises(ValidationError):model.model_validate(args)
        self.assertEqual(model.model_validate({"response":"dodge"}).response,"dodge")
    def test_ownership_is_scoped_to_actor_even_with_same_named_weapons(self):
        for who in ("1","2","3"):
            name=names.item_name(self.s["weapons"]["weapon_"+who],self.c.catalogue)
            self.assertEqual(names.resolve_item(self.s,self.c.catalogue,who,name,"attack"),"weapon_"+who)
        before=deepcopy(self.s)
        with self.assertRaisesRegex(DemoError,"unknown_item"):
            self.tool("declare_melee_attack",{"actor_ref":"0","target_ref":"1","weapon_name":"小型棍状物"})
        self.assertEqual(self.s,before)
    def test_duplicate_names_need_unique_friendly_labels(self):
        for index in range(3):
            self.s["weapons"]["knife_"+str(index)]={**weapons.make_item("weapon_014","0"),"name":"小刀"}
        self.s["actors"]["0"]["weapon_ref"]="knife_0"
        labels=names.item_labels(self.s,self.c.catalogue,"0")
        self.assertEqual(len(set(labels.values())),len(labels))
        before=deepcopy(self.s)
        with self.assertRaisesRegex(DemoError,"ambiguous_item"):self.equipment("equip_weapon",weapon_name="小刀")
        with self.assertRaisesRegex(DemoError,"ambiguous_item"):self.equipment("take_item",item_name="小刀")
        self.assertEqual(self.s,before)
        self.assertEqual(names.resolve_item(self.s,self.c.catalogue,"0","当前使用的小刀","attack"),"knife_0")
        for ref in ("knife_1","knife_2"):
            self.assertEqual(names.resolve_item(self.s,self.c.catalogue,"0",labels[ref],"equip_weapon"),ref)
    def test_acquire_switch_drop_retake_preserves_same_instance(self):
        r,_=self.equipment("acquire_item",name="仓库小刀",weapon_type="小型刀具")
        self.assertEqual(r["item_name"],"仓库小刀");self.assertNotIn("item_ref",r)
        ref=self.s["actors"]["0"]["weapon_ref"];size=len(self.s["weapons"])
        self.equipment("equip_weapon",weapon_name="斧头/镰刀")
        self.equipment("drop_item",item_name="仓库小刀")
        self.assertIsNone(self.s["weapons"][ref]["holder"])
        self.equipment("take_item",item_name="仓库小刀")
        self.assertEqual(self.s["weapons"][ref]["holder"],"0");self.assertEqual(len(self.s["weapons"]),size)
        self.assertEqual(self.draws,0)
    def test_own_pickup_noop_does_not_spend_choice(self):
        before=deepcopy(self.s)
        r,_=self.equipment("take_item",item_name="斧头/镰刀")
        self.assertEqual(r["status"],"already_owned");self.assertEqual(self.s,before)
        self.assertFalse(self.w["player_action_used"])
    def test_prop_with_same_name_does_not_change_weapon_display_resolution(self):
        self.s["weapons"]["weapon_0"]["name"]="小刀"
        self.s["objects"]["prop"]={"name":"小刀","holder":"0","revision":0}
        display=self.c.context(self.s,self.w)["actors"]["0"]["equipment"]["current"]
        self.assertEqual(names.resolve_item(self.s,self.c.catalogue,"0",display,"attack"),"weapon_0")
    def test_ordinary_prop_acquisition_has_no_fake_weapon_profile(self):
        self.equipment("acquire_item",name="包装布",weapon_type=None)
        item=next(v for v in self.s["objects"].values() if v["name"]=="包装布")
        self.assertNotIn("profile_ref",item);self.assertNotIn("description",item)
    def test_complete_action_advances_once_without_roll(self):
        self.tool("complete_action",{"actor_ref":"0","description":"把柜子推到门前。"})
        self.assertEqual(self.c.engine.decision(self.s)["actor_ref"],"1")
        self.assertIn("把柜子推到门前。",str(self.s["results"]));self.assertEqual(self.draws,0)
    def test_finish_uses_presented_decision_and_rejects_stale_work(self):
        for tools in TOOL_SETS.values():
            finish=next(t["function"] for t in tools if t["function"]["name"]=="finish_combat_reply")
            self.assertNotIn("pending_ref",finish["parameters"]["properties"])
        old=deepcopy(self.w)
        self.check()
        card=self.c.engine.confirmation(self.s)
        self.assertEqual(self.w["presented_decision"]["ref"],card["ref"])
        before=deepcopy(self.s)
        with self.assertRaisesRegex(DemoError,"stale_decision"):
            self.c._tool(self.sid,self.s,old,"finish_combat_reply",{"reply":"旧答复"},"stale")
        self.assertEqual(self.s,before)
        result,finished=self.tool("finish_combat_reply",{"reply":"请确认。"})
        self.assertTrue(finished)
        self.assertEqual(result["pending_ref"],card["ref"])
        self.assertEqual(self.draws,0)

    def test_resume_does_not_rebind_old_decision_or_call_model(self):
        self.s["work"]=deepcopy(self.w)
        self.s["work"]["status"]="paused"
        self.s["work"]["presented_decision"]["ref"]="previous_choice"
        self.store.save(self.sid,0,self.s)
        restored=Combat(self.store,agent=self.c.agent)
        version,state=self.store.state(self.sid)
        with self.assertRaisesRegex(DemoError,"stale_decision"):
            restored._run(self.sid,version,state)
        resume=Command(command_id="resume",expected_version=version,action="continue",work_ref=self.w["id"])
        with self.assertRaisesRegex(DemoError,"stale_decision"):
            restored.submit(self.sid,resume)
        self.assertEqual(self.model.calls,0)
        self.assertEqual(self.store.state(self.sid),(version,self.s))

    def test_free_narration_and_accepted_cover_finish_without_consuming_action(self):
        flow=deepcopy(self.s["flow"])
        _,done=self.tool("finish_combat_reply",{"reply":"你退到周衡身后，他答应挡住正面。"})
        self.assertTrue(done);self.assertEqual(self.s["flow"],flow)
        self.assertIn("他答应挡住正面",self.s["history"][-1]["text"]);self.assertEqual(self.draws,0)
    def test_first_aid_still_generates_player_confirmation(self):
        self.s["actors"]["2"]["hp"]=5
        self.tool("first_aid",{"actor_ref":"0","target_ref":"2"})
        self.assertEqual(self.c.engine.confirmation(self.s)["kind"],"first_aid")
        self.assertEqual(self.draws,0)
    def test_question_cannot_end_combat_or_mutate(self):
        self.w=self.work("question");before=deepcopy(self.s)
        with self.assertRaisesRegex(DemoError,"read_only_question"):
            self.tool("finish_combat_reply",{"reply":"解释。","end_combat":True})
        for name in [t for t in TOOLS_EXPECTED if t!="finish_combat_reply"]:
            with self.subTest(name=name),self.assertRaisesRegex(DemoError,"read_only_question"):self.tool(name,{})
        self.assertEqual(self.s,before)
    def test_rule_topic_outputs_saved_original_without_model_full_text(self):
        ctx=self.c.context(self.s,self.w)
        self.assertTrue(all("text" not in v for v in ctx["rule_explanations"].values()))
        self.tool("finish_combat_reply",{"reply":"","rule_refs":["melee_dodge"]})
        self.assertIn(weapons.RULE_EXPLANATIONS["melee_dodge"]["text"],self.s["history"][-1]["text"])
    def test_context_and_feedback_hide_internal_gear_ids_and_character_cards(self):
        ctx=self.c.context(self.s,self.w)
        self.assertTrue({"weapons","weapon_catalogue","rule_sources","medical_due"}.isdisjoint(ctx))
        self.assertTrue(all(isinstance(n,str) for n in ctx["weapon_types"]))
        for actor in ctx["actors"].values():
            self.assertTrue({"skills","attribute_keys","weapon_ref","hp","str","dex"}.isdisjoint(actor))
        self.assertEqual(read_context(self.w["messages"][1]["content"]),ctx)
        r,_=self.equipment("acquire_item",name="小刀",weapon_type="小型刀具")
        self.assertEqual(read_feedback(render_feedback(r)),r)
        self.assertNotIn("profile_ref",render_feedback(r));self.assertNotIn("acquired_",render_feedback(r))
    def test_retired_scene_update_is_rejected_before_attack_or_dice(self):
        before=deepcopy(self.s)
        with self.assertRaises(ValidationError):
            self.tool("declare_melee_attack",{"actor_ref":"0","target_ref":"1","weapon_name":"斧头/镰刀",
                "situation_updates":[{"situation_ref":"absent","text":"失效","active":False,"reason":"实际变化"}]})
        self.assertEqual(self.s,before);self.assertEqual(self.draws,0)
    def test_new_login_cookie_preserves_old_service_login(self):
        app=create_app(Path(self.tmp.name)/"cookie.sqlite3",catalogue=self.c.catalogue,
                       agent_factory=lambda store:Agent(store,model=NativeModel(),catalogue=self.c.catalogue))
        with TestClient(app) as client:
            client.cookies.set("combat_demo_current","old-service-marker")
            response=client.post("/api/new",json={"mode":"model","opening":"attack","scenario":"squad","loadout":"axe"})
            self.assertEqual(response.status_code,200)
            self.assertIn(COOKIE_NAME,client.cookies)
            self.assertEqual(client.cookies["combat_demo_current"],"old-service-marker")
            self.assertNotIn("combat_demo_current=",response.headers["set-cookie"])
            self.assertEqual(client.get("/api/state").status_code,200)
            del client.cookies[COOKIE_NAME]
            self.assertEqual(client.get("/api/state").status_code,401)

if __name__=="__main__":unittest.main()
