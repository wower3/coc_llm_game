"""Check the program's verdict at the exact point the director sees it."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from demos.combat.src.contracts import Command, Propose
from demos.combat.src.context_view import model_exchange, render_context
from demos.combat.src.runtime import Combat
from demos.combat.src.storage import Store
from demos.combat.tests.test_combat_demo import Sequence

NOTE="对方失去平衡，重新站稳之前行动受限。"


def prepare(engine,sid,s,kind="combat_maneuver",response="fight_back"):
    def propose(op,**fields):
        a=Propose.model_validate({"action":fields}).action
        engine.propose(sid,s,a,op)
    plan={"description":NOTE}
    extra={"goal":"让对方失去平衡","on_success":plan} if kind=="combat_maneuver" else {"weapon_ref":s["actors"]["0"]["weapon_ref"]}
    propose("declare",action_type=kind,actor_ref="0",target_ref="1",**extra)
    extra={"weapon_ref":s["actors"]["1"]["weapon_ref"]} if response=="fight_back" else {}
    propose("response",action_type=response,respond_to=s["exchange"]["id"],**extra)
    return engine.confirmation(s)


def digits(a,b):
    return a%10,a//10%10,b%10,b//10%10


class VerdictTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.c=Combat(Store(Path(tmp.name)/"test.sqlite3"))

    def exchange(self,kind,response,a,b):
        c=self.c
        sid,_=c.new("rules","attack")
        _,s=c.store.state(sid)
        c.engine.randbelow=Sequence(*digits(a,b),0,0,0,0)
        card=prepare(c.engine,sid,s,kind,response)
        if kind=="combat_maneuver":
            self.assertIn("on_success",model_exchange(s))
            self.assertNotIn("on_success",card)
            self.assertEqual(card["goal"],"让对方失去平衡")
        c.engine.confirm(sid,s,card["ref"])
        self.assertNotIn("on_success",model_exchange(s))
        if kind=="combat_maneuver":
            self.assertIn("on_success",s["exchange"])  # only the projection changed
        cmd=Command(command_id="verify",expected_version=0,action="confirm",confirmation_ref=card["ref"])
        w=c._work(s,cmd,result_event_start=1,sid=sid)
        ctx=c.context(s,w)
        result=ctx["current_command_results"][0]
        self.assertEqual([r["value"] for r in result["rolls"]],[a,b])
        self.assertNotIn("target",result["rolls"][1])
        self.assertNotIn("exchange_reason",result)
        self.assertNotIn("on_success",render_context(ctx))
        self.assertEqual(s["results"][card["ref"]]["text"],result["text"])
        return s,ctx,result["text"]

    def test_original_double_failure_and_ordinary_followup(self):
        s,ctx,text=self.exchange("combat_maneuver","fight_back",79,70)
        self.assertIn("双方均未成功。战技未生效，反击未生效。",text)
        self.assertNotIn(NOTE,render_context(ctx))
        self.assertNotIn("active_situations",ctx)
        self.assertFalse(any(k.endswith("_outcome") for k in s["events"]))
        self.c.engine.finalize_resolution(s)
        self.assertEqual(self.c.engine.decision(s)["actor_ref"],"1")
        question=Command(command_id="q",action="message",request_kind="question",message="发生了什么？",expected_version=0)
        q=self.c.context(s,self.c._work(s,question))
        self.assertEqual(q["public_state"]["exchange_results"],[text])

    def test_success_is_already_applied_exactly_once(self):
        s,ctx,text=self.exchange("combat_maneuver","fight_back",32,70)
        self.assertIn("战技成功，反击未生效",text)
        self.assertIn("下一位尚未行动",ctx["resolution"]["scope"])
        self.assertNotIn("scope",s["resolution"])
        self.assertEqual(sum(NOTE in e["text"] for e in ctx["current_command_results"]),1)

    def test_restart_after_double_failure_keeps_one_verdict_and_no_effect(self):
        from demos.combat.src.runtime import Agent
        from demos.combat.tests.test_tactics_runtime import InterruptAfterAction, EquipmentModel

        store=self.c.store
        def run(model,draw):
            return Combat(store,agent=Agent(store,model=model),randbelow=draw)
        c=run(InterruptAfterAction(),Sequence(*digits(79,70)))
        sid,_=c.new("model","attack")
        version,s=store.state(sid)
        card=prepare(c.engine,sid,s)
        store.save(sid,version,s)
        cmd=Command(command_id="confirm",expected_version=store.state(sid)[0],
                    action="confirm",confirmation_ref=card["ref"])
        paused=c.submit(sid,cmd)
        self.assertTrue(paused["paused"])
        self.assertEqual([r["value"] for r in paused["rolls"]],[79,70])
        restored=run(EquipmentModel(),lambda _:self.fail("unexpected reroll"))
        resume=Command(command_id="resume",expected_version=store.state(sid)[0],
                       action="continue",work_ref=paused["work_ref"])
        done=restored.submit(sid,resume)
        self.assertFalse(done["paused"])
        self.assertEqual(done["rolls"],paused["rolls"])
        self.assertEqual(restored.submit(sid,cmd),done)
        _,s=store.state(sid)
        self.assertNotIn(NOTE,str(s["results"]))
        self.assertEqual(sum("双方均未成功" in s["results"][r]["text"] for r in s["events"]),1)

    def test_health_outcomes_match_state(self):
        for action,roll,text,status,hp in (
            ("first_aid",10,"恢复1点生命值","active",1),
            ("first_aid",99,"未恢复生命值","dying",0),
            ("combat_damage",10,"保持清醒","active",6),
            ("combat_damage",99,"陷入昏迷","unconscious",6)):
            with self.subTest(action=action,roll=roll):
                sid,_=self.c.new("rules","attack","squad")
                _,s=self.c.store.state(sid)
                e=self.c.engine
                e.randbelow=Sequence(*digits(roll,0))
                if action=="first_aid":
                    actor=s["actors"]["1"]
                    actor.update(hp=0,status="dying",major_wound=True)
                    args=dict(action_type=action,actor_ref="0",target_ref="1")
                else:
                    actor=s["actors"]["0"]
                    actor.update(hp=12,max_hp=12)
                    args=dict(action_type=action,target_ref="0",amount={"fixed":6},reason="跌落")
                e.propose(sid,s,Propose.model_validate({"action":args}).action,"check")
                ref=e.confirmation(s)["ref"]
                e.confirm(sid,s,ref)
                self.assertIn(text,s["results"][ref]["text"])
                self.assertEqual((actor["status"],actor["hp"]),(status,hp))

    def test_verdict_matrix(self):
        for kind in ("combat_maneuver","melee_attack"):
            for response,a,b,expected in [
                ("fight_back",79,70,"双方均未成功"),("fight_back",100,100,"双方均未成功"),
                ("fight_back",40,31,"主动胜"),("fight_back",79,31,"反击命中"),
                ("fight_back",40,70,"主动胜"),("fight_back",40,10,"反击命中"),
                ("dodge",79,70,"双方均未成功"),("dodge",40,31,"闪避成功"),
                ("dodge",79,31,"闪避成功"),("dodge",40,70,"主动胜"),
                ("dodge",20,31,"主动胜"),("dodge",40,10,"闪避成功")]:
                with self.subTest(kind=kind,response=response,rolls=(a,b)):
                    s,ctx,text=self.exchange(kind,response,a,b)
                    win=expected=="主动胜"
                    maneuver=kind=="combat_maneuver"
                    if win:expected="战技成功" if maneuver else "攻击命中"
                    self.assertIn(expected,text)
                    self.assertEqual(NOTE in str(s["results"]),win and maneuver)
                    if not win:self.assertIn("战技未生效" if maneuver else "攻击未命中",text)
                    if win and not maneuver:
                        self.assertEqual(ctx["confirmation"]["kind"],"damage")
                        self.assertNotIn("造成",text)
