"""Ordered director calls, real rules/flow and SQLite. No model credentials."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from src_test.domain.game.director import DirectorReply, DirectorToolCall
from demos.combat.src.contracts import Command, DemoError
from demos.combat.src.runtime import Agent, Combat
from demos.combat.src.storage import Store
from demos.combat.tests.text_input import read_feedback
from demos.combat.tests.test_chg384_matrix import ScriptedModel, finish_call, tool_call
from demos.combat.tests.test_schedule import add, reminder, TOOL

FLAG="set_combat_participation"
END=("finish_combat_reply",{"reply":"本次安排已记录。"})
PAUSE=(FLAG,dict(actor_ref="1",can_participate=False,reason="门关上了"))
TIMER=(TOOL,add(reminder()))
BAD=(FLAG,dict(actor_ref="99",can_participate=False,reason="无此人"))

def batch(*calls):
    return DirectorReply(tool_calls=[DirectorToolCall(id=f"b{i}",name=name,arguments=args)
                                     for i,(name,args) in enumerate(calls)])

class BatchTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"test.sqlite3"
        self.open()
        self.sid,_=self.game.new("model","attack")
        self.cmd=Command(command_id="first",expected_version=0,action="message",message="我关上门。")

    def open(self,*script):
        self.store=Store(self.path)
        self.model=ScriptedModel(script)
        self.game=Combat(self.store,agent=Agent(self.store,model=self.model))

    def submit(self,*script):
        self.model.script.extend(script)
        p=self.game.submit(self.sid,self.cmd)
        self.assertFalse(p["paused"],p["pause_reason"])
        self.assertEqual(p,self.game.submit(self.sid,self.cmd))
        return p

    def state(self):
        return self.store.state(self.sid)[1]

    def feedback(self,n):
        messages=self.model.messages[1][-n:]
        self.assertEqual([m["tool_call_id"] for m in messages],[f"b{i}" for i in range(n)])
        return [m["content"] for m in messages]

    def test_two_changes_then_finish_one_model_reply(self):
        p=self.submit(batch(PAUSE,TIMER,END))
        self.assertEqual(self.model.calls,1)
        self.assertEqual(p["history"][-1]["text"],END[1]["reply"])
        s=self.state()
        self.assertFalse(s["actors"]["1"]["can_participate"])
        self.assertEqual(len(s["effects"]),1)
        self.assertEqual(len(set(s["events"][-2:])),2)

    def test_sibling_operations_have_stable_distinct_ids(self):
        self.submit(batch(TIMER,TIMER),finish_call())
        self.assertEqual(len(self.state()["effects"]),2)
        first,second=self.feedback(2)
        self.assertTrue(all("resolved" in t for t in (first,second)))
        self.assertNotIn("# 本次主持材料",first+second)
        self.assertNotIn("update",read_feedback(first))
        delta=read_feedback(second)["update"]
        self.assertEqual({e["id"] for e in delta["active_schedules"]},set(self.state()["effects"]))
        self.assertEqual(len(delta["current_command_results"]),2)

    def test_partial_failure_keeps_success_skips_tail_and_wrong_reply(self):
        p=self.submit(batch(TIMER,BAD,PAUSE,END),finish_call("我只记下了时间。"))
        self.assertTrue(self.state()["actors"]["1"]["can_participate"])
        self.assertEqual(len(self.state()["effects"]),1)
        self.assertEqual(p["history"][-1]["text"],"我只记下了时间。")
        for text,status in zip(self.feedback(4),["resolved","rejected","skipped","skipped"]):
            self.assertIn(status,text)

    def test_rejected_first_call_and_premature_finish(self):
        self.submit(batch(END,TIMER),batch(BAD,TIMER),finish_call())
        self.assertFalse(self.state()["effects"])
        self.assertIn("rejected",self.feedback(2)[0])
        self.assertIn("skipped",self.feedback(2)[1])

    def test_same_reply_cannot_answer_its_new_exchange(self):
        name=self.game.public(self.sid)["actors"][0]["weapon"]
        declare=("declare_melee_attack",dict(actor_ref="0",target_ref="1",weapon_name=name))
        response=("respond_to_attack",{"response":"dodge"})
        p=self.submit(batch(declare,response),tool_call(*response),finish_call())
        self.assertIn("skipped",self.feedback(2)[1])
        self.assertEqual(p["confirmation"]["kind"],"exchange_check")
        self.assertFalse(p["rolls"])

    def test_confirmation_blocks_tail_without_rolling(self):
        check=("request_combat_check",dict(actor_ref="0",statistic="跳跃",difficulty="regular",
            reason="跨过水沟",uses_action=False,success_description="跨过",failure_description="停下"))
        p=self.submit(batch(check,TIMER,END),finish_call("请确认。"))
        self.assertEqual(p["confirmation"]["kind"],"general_check")
        self.assertFalse(p["rolls"] or self.state()["effects"])
        self.assertTrue(all("skipped" in t for t in self.feedback(3)[1:]))

    def test_changed_turn_cannot_consume_another_actors_action(self):
        self.submit(batch(("complete_action",{"actor_ref":"0"}),("complete_action",{"actor_ref":"1"})),
                    tool_call("complete_action",{"actor_ref":"1"}),finish_call())
        self.assertIn("skipped",self.feedback(2)[1])
        self.assertEqual(self.state()["flow"]["G"]["round"],2)

    def test_question_cannot_modify_state(self):
        self.cmd=self.cmd.model_copy(update={"request_kind":"question","message":"门是否关着？"})
        before=self.game._combat_fingerprint(self.state())
        self.submit(batch(PAUSE,END),finish_call("门开着。"))
        self.assertEqual(before,self.game._combat_fingerprint(self.state()))
        self.assertIn("rejected",self.feedback(2)[0])

    def test_duplicate_id_never_reaches_provider_history(self):
        call=tool_call(*TIMER).tool_calls[0]
        self.submit(DirectorReply(tool_calls=[call,call]),finish_call())
        self.assertFalse(self.state()["effects"])
        self.assertFalse(any(m.get("tool_calls") for m in self.model.messages[1]))

    def test_interruption_mid_batch_reuses_saved_reply_then_commits_once(self):
        real=self.game._tool
        def interrupt(sid,state,work,name,args,op):
            if name==FLAG:
                raise DemoError("simulated",503)
            return real(sid,state,work,name,args,op)
        self.model.script.append(batch(TIMER,PAUSE))
        with patch.object(self.game,"_tool",side_effect=interrupt):
            paused=self.game.submit(self.sid,self.cmd)
        self.assertTrue(paused["paused"])
        self.open(finish_call())
        cmd=Command(command_id="resume",expected_version=paused["version"],action="continue",
                    work_ref=paused["work_ref"])
        p=self.game.submit(self.sid,cmd)
        self.assertFalse(p["paused"])
        self.assertEqual(self.model.calls,1)
        self.assertEqual(len(self.state()["effects"]),1)
        self.assertFalse(self.state()["actors"]["1"]["can_participate"])
        self.assertEqual(p,self.game.submit(self.sid,cmd))
        with self.store.connection() as db:
            rows=db.execute("SELECT value FROM evidence WHERE session=? AND slot LIKE 'tool_%'",(self.sid,))
            self.assertEqual([json.loads(row["value"])["status"] for row in rows].count("resolved"),2)
