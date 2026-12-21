"""CHG391: the director chooses a response, the current work binds the exchange."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from pydantic import ValidationError

from demos.combat.src.contracts import Command, DemoError, MODELS, Propose, TOOL_SETS
from demos.combat.src.runtime import Agent, Combat
from demos.combat.src.storage import Store
from demos.combat.src.tool_actions import action_for
from demos.combat.tests.test_chg384_matrix import ScriptedModel, finish_call, tool_call

TOOL = "respond_to_attack"
DODGE = {"response": "dodge"}


class ResponseBindingTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "bindings.sqlite3"
        self.restart([])
        self.sid, _ = self.game.new("model", "defend")
        self.state = self.store.state(self.sid)[1]
        self.work = self.new_work("dodge")

    def restart(self, script):
        self.model = ScriptedModel(script)
        self.store = Store(self.path)
        self.game = Combat(self.store, agent=Agent(self.store, model=self.model))

    def new_work(self, action="message", **extra):
        if action=="message":
            extra.setdefault("message","我先闪开。")
        return self.game._work(self.state, Command(command_id="choose",expected_version=0,
                                                  action=action,**extra))

    def respond(self, work=None, args=None, op="defend"):
        return self.game._tool(self.sid,self.state,work or self.work,TOOL,args or DODGE,op)

    def rejected(self, reason, **kwargs):
        before=deepcopy(self.state)
        with self.assertRaisesRegex(DemoError,reason):
            self.respond(**kwargs)
        self.assertEqual(self.state,before)

    def test_external_ref_forbidden_but_internal_ref_required(self):
        schema=next(t["function"]["parameters"] for t in TOOL_SETS["action"] if t["function"]["name"]==TOOL)
        self.assertNotIn("respond_to",schema["properties"])
        self.assertEqual(schema["required"],["response"])
        self.assertFalse(any(t["function"]["name"]==TOOL for t in TOOL_SETS["question"]))
        for ref in (None,"a_opening","invented"):
            with self.assertRaises(ValidationError):
                self.respond(args=dict(DODGE,respond_to=ref))
        with self.assertRaises(ValidationError):
            Propose.model_validate({"action":{"action_type":"dodge"}})
        invalid=Propose.model_validate({"action":{"action_type":"dodge","respond_to":"old"}})
        with self.assertRaisesRegex(DemoError,"unknown_reference"):
            self.game.engine.propose(self.sid,self.state,invalid.action,"old")

    def test_snapshot_required_even_when_current_exchange_exists(self):
        del self.work["presented_decision"]
        self.rejected("stale_decision")
        parsed=MODELS[TOOL].model_validate(DODGE)
        with self.assertRaisesRegex(DemoError,"no_pending_response"):
            action_for(TOOL,parsed,self.state,self.game.catalogue)

    def test_defender_and_controller_change_reject_before_any_side_effect(self):
        for key,value in (("actor_ref","1"),("controller","director"),("ref","old")):
            w=deepcopy(self.work)
            w["presented_decision"][key]=value
            self.rejected("stale_decision",work=w,args=DODGE)

    def test_current_response_is_not_authorization_for_another_choice(self):
        self.rejected("player_choice_mismatch",work=self.new_work("fight_back"))
        self.rejected("read_only_question",work=self.new_work(request_kind="question"))
        self.state["actors"]["0"]["can_participate"]=False
        self.rejected("target_unavailable")

    def test_one_response_only_and_confirmation_is_not_response(self):
        old=deepcopy(self.work)
        self.respond()
        self.assertEqual(self.state["steps"][0]["exchange_ref"],old["presented_decision"]["ref"])
        self.rejected("stale_decision",work=old)
        self.rejected("no_pending_response")
        self.assertEqual(len(self.state["steps"]),1)
        self.assertEqual(self.state["rolls"],[])

    def test_second_exchange_same_people_late_first_reply_cannot_attach(self):
        self.sid,_=self.game.new("model","attack")
        self.state=self.store.state(self.sid)[1]
        def declare(op):
            w=self.new_work("attack",target_ref="1")
            self.game._tool(self.sid,self.state,w,"declare_melee_attack",{
                "actor_ref":"0","target_ref":"1","weapon_name":"徒手"},op)
            return w
        self.rejected("no_pending_response",work=self.new_work())
        first=declare("first")
        old=deepcopy(first)
        self.respond(work=first)
        self.game.engine.modify(self.sid,self.state)
        second=declare("second")
        current_id=second["presented_decision"]["ref"]
        self.assertNotEqual(old["presented_decision"]["ref"],current_id)
        self.rejected("stale_decision",work=old)
        self.respond(work=second,op="response2")
        self.assertEqual(self.state["steps"][0]["exchange_ref"],current_id)
        self.assertEqual(second["presented_decision"]["kind"],"confirmation")

    def test_modify_reuses_incoming_exchange_but_invalidates_old_card_and_version(self):
        sid,_=self.game.new("rules","defend")
        first=Command(command_id="a",expected_version=0,action="dodge")
        card=self.game.submit(sid,first)
        ref=card["confirmation"]["ref"]
        revised=self.game.submit(sid,Command(command_id="b",expected_version=card["version"],
                                             action="modify",confirmation_ref=ref))
        with self.assertRaises(DemoError):
            self.game.submit(sid,Command(command_id="late",expected_version=0,action="dodge"))
        final=self.game.submit(sid,Command(command_id="c",expected_version=revised["version"],action="fight_back"))
        self.assertNotEqual(final["confirmation"]["ref"],ref)
        saved=self.store.state(sid)
        self.assertEqual(saved[1]["steps"][0]["exchange_ref"],"a_opening")
        self.assertEqual(saved[1]["exchange"]["response"],"fight_back")
        self.assertEqual(self.game.submit(sid,first),card)
        with self.assertRaisesRegex(DemoError,"stale_confirmation"):
            self.game.submit(sid,Command(command_id="late_confirm",expected_version=final["version"],
                                         action="confirm",confirmation_ref=ref))
        self.assertEqual(self.store.state(sid),saved)
        self.assertFalse(saved[1]["rolls"])

    def pause(self):
        self.model.script=[ConnectionError("interrupted before response")]
        result=self.game.submit(self.sid,Command(command_id="original",action="dodge",expected_version=0))
        self.assertTrue(result["paused"])
        return result

    def test_restart_and_replay_attach_once(self):
        paused=self.pause()
        self.restart([tool_call(TOOL,DODGE),finish_call()])
        cmd=Command(command_id="continue1",action="continue",work_ref=paused["work_ref"],
                    expected_version=paused["version"])
        final=self.game.submit(self.sid,cmd)
        self.assertFalse(final["paused"])
        self.assertEqual(self.game.submit(self.sid,cmd),final)
        self.assertEqual(self.model.calls,2)
        state=self.store.state(self.sid)[1]
        self.assertEqual(len(state["steps"]),1)
        self.assertEqual(state["steps"][0]["exchange_ref"],"a_opening")
        self.assertFalse(state["rolls"])

    def test_restart_wont_rebind_paused_work_to_new_exchange(self):
        paused=self.pause()
        version,state=self.store.state(self.sid)
        state["exchange"]["id"]="other_exchange"
        version=self.store.save(self.sid,version,state)
        self.restart([tool_call(TOOL,DODGE)])
        with self.assertRaisesRegex(DemoError,"stale_decision"):
            self.game.submit(self.sid,Command(command_id="continue2",action="continue",
                              work_ref=paused["work_ref"],expected_version=version))
        self.assertEqual(self.model.calls,0)
        self.assertEqual(self.store.state(self.sid)[1],state)

    def test_duplicate_model_response_rejected_without_second_card(self):
        self.model.script=[tool_call(TOOL,DODGE,"first"),tool_call(TOOL,DODGE,"second"),finish_call()]
        final=self.game.submit(self.sid,Command(command_id="repeated",action="dodge",expected_version=0))
        self.assertFalse(final["paused"])
        self.assertIn("no_pending_response",self.model.messages[-1][-1]["content"])
        self.assertEqual(len(self.store.state(self.sid)[1]["steps"]),1)
        self.assertEqual(final["rolls"],[])
