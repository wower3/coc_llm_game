"""CHG465 behavior checks with isolated SQLite, real Flow and no provider."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from pydantic import ValidationError

from demos.combat.src import contracts, effects, opening, setup, tool_actions
from demos.combat.src.context_view import model_exchange
from demos.combat.src.runtime import Combat, check_round_report
from demos.combat.src.storage import Store
from demos.combat.tests.test_combat_demo import Sequence
from demos.combat.tests.test_chg401_verdict import digits
from demos.combat.tests import test_chg462_transfer as previous
from demos.combat.tests import test_response_binding as binding

FIND=dict(kind="acquire_item",actor_ref="0",name="红绸",reason="吧台上的红绸被抢到手里。")
YIELD=dict(response="yield")


class NarrativeContract(unittest.TestCase):
    def test_retired_fields_are_absent_and_rejected_by_every_tool(self):
        self.assertEqual(len(contracts.MODELS),11)
        for name,model in contracts.MODELS.items():
            with self.subTest(tool=name):
                self.assertNotIn("situation", str(model.model_json_schema()).lower())
                for field in ("situations","situation_updates"):
                    with self.assertRaises(ValidationError) as caught:
                        model.model_validate({field:[]})
                    self.assertIn(((field,),"extra_forbidden"),
                                  [(e["loc"],e["type"]) for e in caught.exception.errors()])



class NewConsequences(unittest.TestCase):
    setUp=previous.ManeuverTransfer.setUp
    declare=previous.ManeuverTransfer.declare
    respond=previous.ManeuverTransfer.respond
    resolve=previous.ManeuverTransfer.resolve

    def take(self):
        parsed=contracts.CombatResponse(**YIELD)
        d=self.engine.decision(self.s)
        a=tool_actions.action_for("respond_to_attack",parsed,self.s,self.engine.catalogue,response_decision=d)
        self.engine.propose(self.sid,self.s,a,"consent")

    def test_create_after_confirm_only(self):
        self.declare(FIND)
        card=self.respond()
        self.assertEqual(len(self.s["objects"]),1)
        self.assertNotIn("on_success",card)
        self.resolve(card)
        obj,=[o for o in self.s["objects"].values() if o["name"]=="红绸"]
        self.assertEqual(obj["holder"],"0")
        self.assertEqual(self.engine.decision(self.s)["kind"],"resolution")
        self.assertNotIn("on_success",model_exchange(self.s))
        with self.assertRaises(contracts.DemoError):
            self.resolve(card)
        self.assertEqual(len(self.s["objects"]),2)

    def test_failure_never_creates(self):
        self.declare(FIND)
        self.resolve(self.respond(),(88,11))
        self.assertEqual(list(self.s["objects"]),["book"])

    def test_withdraw_never_creates(self):
        self.declare(FIND)
        self.respond()
        self.engine.modify(self.sid,self.s)
        self.assertEqual(list(self.s["objects"]),["book"])
        self.assertEqual(self.s["rolls"],[])

    def test_duplicates_and_unknown_actor_rejected_before_roll(self):
        for parts in [(FIND,FIND),(dict(FIND,name="账本"),),(dict(FIND,actor_ref="42"),)]:
            with self.assertRaises(contracts.DemoError):
                self.declare(*parts)
            self.assertIsNone(self.s["exchange"])

    def test_yield_applies_once_without_defense_or_extra_action(self):
        self.declare(FIND,dict(kind="participation",actor_ref="1",can_participate=False,reason="门已扣牢。"))
        self.take()
        self.assertFalse(self.s["actors"]["1"]["can_participate"])
        self.assertEqual(self.s["actors"]["1"]["defenses"],0)
        self.assertEqual(self.s["rolls"],[])
        self.assertEqual(self.s["flow"]["G"]["pending"]["response"],"yield")
        self.assertEqual(self.s["flow"]["G"]["spent"],[])
        self.assertEqual(len(self.s["objects"]),2)
        with self.assertRaises(contracts.DemoError):
            self.take()
        self.engine.finalize_resolution(self.s)
        self.assertEqual(self.s["flow"]["G"]["round"],2)
        self.assertIsNone(self.s["exchange"])
        self.assertEqual(self.s["flow"]["G"]["disabled"],["1"])

    def test_harm_still_needs_initiator_check(self):
        self.declare(dict(kind="damage",target_ref="1",amount={"fixed":1},reason="跌倒。"))
        hp=self.s["actors"]["1"]["hp"]
        self.take()
        card=self.engine.confirmation(self.s)
        self.assertEqual(self.s["actors"]["1"]["hp"],hp)
        self.resolve(card,(88,11))
        self.assertEqual(self.s["actors"]["1"]["hp"],hp)
        self.assertEqual(len(self.s["rolls"]),1)

    def test_single_roll_and_cancel_when_no_defense(self):
        a=contracts.Propose.model_validate({"action":dict(action_type="melee_attack",
            actor_ref="0",target_ref="1",weapon_ref=self.s["actors"]["0"]["weapon_ref"])}).action
        self.engine.propose(self.sid,self.s,a,"declare")
        self.take()
        self.assertEqual(list(self.s["steps"][0]["checks"]),["0"])
        self.engine.modify(self.sid,self.s)
        self.assertIsNone(self.s["exchange"])
        self.assertEqual(self.s["rolls"],[])


class Authority(unittest.TestCase):
    setUp=binding.ResponseBindingTests.setUp
    restart=binding.ResponseBindingTests.restart
    new_work=binding.ResponseBindingTests.new_work
    respond=binding.ResponseBindingTests.respond
    rejected=binding.ResponseBindingTests.rejected

    def test_no_substitution_for_explicit_button(self):
        self.rejected("player_choice_mismatch",args=YIELD)
        self.rejected("player_choice_mismatch",args=YIELD,work=self.new_work("fight_back"))

    def test_defender_consent_requires_no_fictional_roll(self):
        self.game.engine.randbelow=Sequence(8,8)
        work=self.new_work(message="我不抵抗。")
        self.respond(work=work,args=YIELD)
        self.assertEqual([r["actor_ref"] for r in self.state["rolls"]],["1"])
        self.assertEqual(self.game.engine.decision(self.state)["kind"],"resolution")
        self.assertEqual(self.state["actors"]["0"]["defenses"],0)

    def test_prevent_premature_round_claim(self):
        before=len(self.state["history"])
        with self.assertRaisesRegex(contracts.DemoError,"round_mismatch"):
            self.game._tool(self.sid,self.state,self.work,"finish_combat_reply",
                {"reply":"灯仍是红的。\n\n**第 1 轮过去，还剩 2 轮。**"},"wrong")
        self.assertEqual(len(self.state["history"]),before)
        for text in ("等第三轮结束就开门。","第三轮结束时会开门。","第 1 轮，该你了。","这一轮结束，闸门就要开了。"):
            check_round_report(self.state,text)
        self.state["flow"]["G"]["round"]=2
        check_round_report(self.state,"第一轮结束。")
        with self.assertRaises(contracts.DemoError):
            check_round_report(self.state,"第二轮已经结束。")

    def test_unknown_field_as_tool_corrective_feedback(self):
        with self.assertRaisesRegex(contracts.DemoError,"unknown_tool"):
            self.game._tool(self.sid,self.state,self.work,"situations",{},"invalid")


class Handoff(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.game=Combat(Store(Path(tmp.name)/"game.db"))
        self.engine=self.game.engine
        self.note=contracts.Reminder(kind="reminder",after_rounds=3,description="闸门开启，核对能否登船。")

    def build(self,mode="normal",source=True,loaded=True):
        story,plan=setup.warehouse(mode)
        if source:story.reminders=[self.note]
        if loaded:plan.reminders=[self.note]
        return setup.build(self.engine,story,plan,"model","seed")

    def test_loader_or_explicit_handoff_no_duplicate(self):
        for source,loaded in ((True,False),(False,True),(True,True)):
            s=self.build("attack",source,loaded)
            self.assertIn("prelude",s)
            note,=effects.director_view(s)
            self.assertEqual(note["next_boundary"],3)
            self.assertFalse(effects.active(s))

    def test_actual_round_delivery_once_and_no_public_reminder(self):
        s=self.build()
        s["profile"]=self.game.agent.profile
        sid,_=self.game.store.create(s)
        for round_number in range(1,4):
            self.assertEqual(s["flow"]["G"]["round"],round_number)
            self.assertIsNone(s["resolution"])
            for actor in s["flow"]["G"]["order"]:
                self.engine._advance(s,actor)
        self.assertEqual(s["resolution"]["completed_round"],3)
        cmd=contracts.Command(command_id="show",expected_version=0,action="message",message="现在呢？")
        w=self.game._work(s,cmd,sid=sid)
        self.assertIn("due_reminders",str(w["messages"]))
        self.assertNotIn("due_reminders",self.game._present_context(s,w,sid=sid))
        self.assertFalse(effects.director_view(s))
        self.assertNotIn(self.note.description,str(self.game.public(sid)))
        self.engine.finalize_resolution(s)
        self.assertEqual(s["flow"]["G"]["round"],4)

    def test_initial_reminder_can_change_or_end(self):
        s=self.build()
        key,=s['effects']
        updated=self.note.model_copy(update=dict(after_rounds=2))
        effects.manage(s,"update",key,updated,"时间改变","change")
        self.assertEqual(s["effects"][key]["next_boundary"],2)
        effects.manage(s,"end",key,None,"故障取消","cancel")
        self.assertEqual(effects.at_round_end(s,2),([],[]))

    def test_no_reminder_if_unknown(self):
        self.assertFalse(self.build(source=False,loaded=False)["effects"])
