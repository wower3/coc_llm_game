"""Offline model exchanges with actual SQLite evidence and restart boundaries."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from demos.combat.src import memory
from demos.combat.src.contracts import Command
from demos.combat.src.runtime import Agent, Combat
from demos.combat.src.storage import Store
from demos.combat.tests.test_chg384_matrix import ScriptedModel, finish_call, tool_call
from demos.combat.tests.text_input import read_messages
from src_test.domain.game.director import DirectorReply


def answer(n, tokens=98304):
    return finish_call(f"已听见第{n}句。", call_id=f"finish{n}").model_copy(
        update={"input_tokens":tokens, "reasoning_content":f"fixture-{n}"})


class MemoryTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "memory.sqlite3"
        self.open()
        self.sid, _ = self.game.new("model", "attack", "squad")

    def open(self):
        self.store = Store(self.path)
        self.model = ScriptedModel([])
        self.game = Combat(self.store, agent=Agent(self.store, model=self.model))

    def send(self, n, *script, action="message", **kwargs):
        self.model.script.extend(script)
        if action == "message":
            kwargs["message"] = f"独立玩家输入{n}。"
        version, _ = self.store.state(self.sid)
        command = Command(command_id=f"cmd{n}", expected_version=version, action=action, **kwargs)
        return self.game.submit(self.sid, command)

    def saved(self):
        return self.store.state(self.sid)[1]["director_memory"]

    def prepare(self, last=98304):
        for n in range(1, 5):
            self.assertFalse(self.send(n, answer(n, last if n == 4 else 98304))["paused"])
        self.assertEqual(self.model.calls, 4)
        return self.saved()

    def test_just_below_threshold_keeps_prefix_even_across_restart(self):
        self.assertEqual((memory.COMPRESSION_THRESHOLD,memory.KEEP_RECENT_TURNS), (98304,3))
        old = self.prepare(98303)
        self.open()
        self.assertFalse(self.send(5, answer(5))["paused"])
        self.assertEqual(self.model.messages[0][:-1], old["messages"])
        self.assertNotIn("[actors]", self.model.messages[0][-1]["content"])
        self.assertEqual(self.model.calls, 1)

    def test_exact_threshold_three_whole_turns_and_rolling_summary(self):
        old = self.prepare()
        pre = old["messages"]
        cut = old["turn_starts"][-3]
        self.open()
        result = self.send(5, DirectorReply(content="首次记忆"), answer(5))
        self.assertFalse(result["paused"])
        summary, director = self.model.messages
        self.assertEqual(self.model.seen_tools[0], self.model.seen_tools[1])
        self.assertEqual(summary[:-1], pre[:cut])
        self.assertEqual(director[2:-1], pre[cut:])
        self.assertEqual([m["reasoning_content"] for m in director if m["role"]=="assistant"],
                         ["fixture-2","fixture-3","fixture-4"])
        self.assertNotIn("独立玩家输入1。",str(director))
        self.assertNotIn("首次记忆",str(result))
        self.assertIn("首次记忆",director[1]["content"])
        self.assertIn("[actors]",director[-1]["content"])
        self.assertIn("[active_schedules]",director[-1]["content"])
        self.assertNotIn("[active_situations]",str(director))
        self.assertEqual(read_messages(director)["player_request"]["message"], "独立玩家输入5。")
        self.assertFalse(self.send(6,DirectorReply(content="合并后的记忆"),answer(6))["paused"])
        summary2, director2 = self.model.messages[-2:]
        self.assertIn("首次记忆",str(summary2))
        self.assertNotIn("首次记忆",str(director2))
        self.assertNotIn("独立玩家输入2。",str(director2))
        self.assertIn("独立玩家输入3。",str(director2))
        self.assertIn("合并后的记忆",str(director2))
        self.assertEqual(len(self.saved()["turn_starts"]),4)

    def test_cover_agreement_in_summary_then_newer_public_change_and_snapshot(self):
        first = "仓门已关，周衡听到铃声再补位。"
        later = "仓门重新打开，铃声约定取消。"
        for n,text in enumerate((first, later, "沈宁留在原地。", "林岚观察对面。"),1):
            reply = finish_call(text,call_id=f"f{n}").model_copy(update={"input_tokens":98304})
            self.assertFalse(self.send(n,reply)["paused"])
        self.open()
        old_memo = "早期记录：" + first
        self.assertFalse(self.send(5,DirectorReply(content=old_memo),answer(5))["paused"])
        summary,director = self.model.messages
        self.assertIn(first,str(summary))
        self.assertNotIn(later,str(summary))
        self.assertIn(old_memo,director[1]["content"])
        self.assertIn(later,str(director[2:-1]))
        self.assertIn("[active_schedules]",director[-1]["content"])
        self.assertNotIn("situations",self.store.state(self.sid)[1])
        self.send(6,answer(6),request_kind="question")
        question=self.model.messages[-1]
        self.assertIn(later,str(question))
        self.assertNotIn(old_memo,str(question))
        self.assertNotIn("history_summary",str(question))

    def test_old_note_cannot_write_history_before_corrected_reply(self):
        invalid = tool_call("finish_combat_reply",dict(reply="错误地说通路已封。",situations=[]))
        result = self.send(1,invalid,finish_call("守在门边，通路仍开放。"))
        self.assertFalse(result["paused"])
        self.assertEqual(self.model.calls,2)
        self.assertNotIn("通路已封",str(result["history"]))
        self.assertEqual(result["history"][-1]["text"],"守在门边，通路仍开放。")
        self.assertNotIn("situations",result)
        self.assertFalse(result["rolls"])

    def test_question_is_independent_and_only_public_turn_is_forwarded(self):
        old = self.prepare()
        result = self.send(5,answer(5),request_kind="question")
        self.assertFalse(result["paused"])
        self.assertEqual(self.saved(),old)
        self.assertEqual(self.model.seen_tools[-1], ["finish_combat_reply"])
        self.send(6,DirectorReply(content="概要"),answer(6))
        latest = self.model.messages[-1][-1]["content"]
        self.assertIn("已听见第5句",latest)
        self.assertNotIn("fixture-5",str(self.model.messages[-1]))

    def test_failed_director_after_summary_does_not_repeat_compaction(self):
        self.prepare()
        paused = self.send(5,DirectorReply(content="已整理"),ConnectionError())
        self.assertTrue(paused["paused"])
        prior = deepcopy(self.model.messages[-1])
        self.open()
        result = self.send(6,answer(5),action="continue",work_ref=paused["work_ref"])
        self.assertFalse(result["paused"])
        self.assertEqual(self.model.messages, [prior])
        self.assertEqual(len(self.saved()["turn_starts"]),4)

    def test_interrupted_summary_retries_only_pending_request(self):
        self.prepare()
        paused = self.send(5,ConnectionError())
        self.assertTrue(paused["paused"])
        prior = self.model.messages[-1]
        self.open()
        result = self.send(6,DirectorReply(content="接续后的概要"),answer(5),
                           action="continue",work_ref=paused["work_ref"])
        self.assertFalse(result["paused"])
        self.assertEqual(self.model.messages[0],prior)
        self.assertEqual(self.model.calls,2)
        self.assertEqual(result["model_calls"],7)

    def test_never_execute_a_tool_proposed_during_summary(self):
        old = self.prepare()
        result = self.send(5,finish_call("不应发布",end_combat=True),answer(5))
        self.assertFalse(result["paused"] or result["ended"])
        self.assertNotIn("不应发布",str(result))
        self.assertEqual(self.model.messages[-1][:-1],old["messages"])

    def test_empty_summary_preserves_all_messages(self):
        old = self.prepare()
        result = self.send(5,DirectorReply(content="  "),answer(5))
        self.assertFalse(result["paused"])
        self.assertEqual(self.model.messages[-1][:-1],old["messages"])

    def test_missing_meter_does_not_guess_or_discard_history(self):
        self.prepare()
        self.send(5,DirectorReply(content="已整理"),finish_call())
        old = self.saved()
        self.assertEqual(old["input_tokens"],0)
        self.send(6,answer(6))
        self.assertEqual(self.model.messages[-1][:-1],old["messages"])

    def test_multiple_tool_steps_never_split_a_turn(self):
        ask = tool_call("complete_action",{"actor_ref":"0","action_type":"invalid"},"invalid")
        self.send(1,ask,answer(1))
        for i in range(2,5):
            self.send(i,answer(i))
        self.send(5,DirectorReply(content="概要"),answer(5))
        early = self.model.messages[-2][:-1]
        self.assertEqual([m["role"] for m in early],
                         ["system","user","assistant","tool","assistant","tool"])
        self.assertNotIn("invalid",str(self.model.messages[-1][2:]))

    def request_card(self):
        for n in range(1,4):
            self.send(n,answer(n))
        check = tool_call("request_combat_check", dict(actor_ref="0", statistic="跳跃",
            difficulty="regular", reason="跳过水沟", uses_action=False,
            success_description="到达对面", failure_description="仍在原地"), "card")
        card = self.send(4,check,answer(4))["confirmation"]
        self.assertIsNotNone(card)
        return card["ref"]

    def test_cancel_is_forwarded_after_compaction_and_no_dice(self):
        ref = self.request_card()
        cancel = self.send(5,action="modify",confirmation_ref=ref)
        self.assertFalse(cancel["rolls"])
        self.assertEqual(self.model.calls,5)
        result = self.send(6,DirectorReply(content="开始准备过沟。"),answer(6))
        self.assertFalse(result["paused"] or result["rolls"])
        self.assertIn("已撤回",self.model.messages[-1][-1]["content"])
        self.assertIsNone(read_messages(self.model.messages[-1])["confirmation"])

    def test_confirm_does_not_trigger_compaction_or_repeat_the_roll(self):
        ref = self.request_card()
        prior = self.saved()["messages"]
        result = self.send(5,answer(5),answer(6),action="confirm",confirmation_ref=ref)
        self.assertEqual(len(result["rolls"]),1)
        self.assertFalse(result["paused"])
        self.assertEqual(prior,self.model.messages[5][:-1])
        self.assertNotIn(memory.SUMMARY_TASK,str(self.model.messages[5:]))
