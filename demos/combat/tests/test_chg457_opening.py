"""Isolated setup, round zero, saved cards and authority boundaries."""
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient
from src_test.domain.game.director import DirectorReply, DirectorToolCall
from demos.combat.src import setup, opening, runtime, weapons, names
from demos.combat.src.app import create_app, COOKIE_NAME
from demos.combat.src.contracts import DemoError, Maneuver


class Script:
    def __init__(self, *steps):
        self.steps = iter(steps)
        self.requests = []

    def respond(self, messages, tools):
        self.requests.append(([t["function"]["name"] for t in tools], str(messages)))
        step = next(self.steps)
        if step is None:
            raise RuntimeError("simulated connection loss")
        name, args = step
        call = DirectorToolCall(id=f"call_{len(self.requests)}", name=name, arguments=args)
        return DirectorReply(tool_calls=(call,), input_tokens=10, output_tokens=10)


class OpeningTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"test.db"
        self.digit = 1
        self.counter = 0
        self.connect()

    def connect(self, script=None):
        app = create_app(self.path, catalogue=weapons._catalogue(),
            randbelow=lambda n:self.digit % n,
            agent_factory=lambda store:runtime.Agent(store,model=script))
        self.combat = app.state.combat
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def state(self):
        store = self.combat.store
        return store.state(store.authenticate(self.client.cookies[COOKIE_NAME]))[1]

    def start(self, kind, mode="rules"):
        r = self.client.post("/api/new",json={"scenario":"warehouse","opening":kind,"mode":mode})
        self.assertEqual(r.status_code,200,r.text[:300])
        return r.json()

    def payload(self,v,action="confirm",**kw):
        self.counter += 1
        if action in ("modify","confirm"):
            kw.setdefault("confirmation_ref",v["confirmation"]["ref"])
        if action=="continue":
            kw["work_ref"]=v["work_ref"]
        return dict(expected_version=v["version"],command_id=f"step_{self.counter}",action=action,**kw)

    def act(self,v,action="confirm",**kw):
        r=self.client.post("/api/action",json=self.payload(v,action,**kw))
        self.assertEqual(r.status_code,200,r.text[:300])
        return r.json()

    def first(self,v,count):
        self.assertFalse(v["paused"],v["pause_reason"])
        self.assertEqual((v["round"],len(v["rolls"])),(1,count))
        s=self.state()
        self.assertNotIn("prelude",s)
        self.assertFalse(s["flow"]["G"]["opening"])
        self.assertEqual(s["flow"]["G"]["spent"],[])
        self.assertEqual(s["flow"]["ctx"]["currentPlayer"],"0")
        self.assertFalse(any(a["defenses"] for a in s["actors"].values()))

    def test_normal_and_each_noticed_direction(self):
        self.first(self.start("normal"),0)
        for kind,digit in (("defend",1),("attack",8)):
            self.digit=digit
            self.first(self.act(self.start(kind)),1)

    def test_unnoticed_is_only_an_opportunity_and_replay_is_idempotent(self):
        for digit,holder in ((1,"0"),(9,"1")):
            self.digit=1
            v=self.act(self.start("attack"))
            self.assertEqual((v["round"],v["confirmation"]["kind"]),(0,"opening_check"))
            self.assertEqual(self.state()["objects"]["item_1_0"]["holder"],"1")
            self.digit=digit
            cmd=self.payload(v)
            after=self.client.post("/api/confirm",json=cmd).json()
            self.first(after,2)
            self.assertEqual(self.client.post("/api/confirm",json=cmd).json(),after)
            self.assertEqual(self.state()["objects"]["item_1_0"]["holder"],holder)

    def test_cancel_notice_retry_and_stale_card(self):
        v=self.start("defend")
        old=v["confirmation"]["ref"]
        v=self.act(v,"modify")
        self.assertEqual((v["allowed"],v["rolls"],v["round"]),(["retry_opening"],[],0))
        self.assertGreaterEqual(self.client.post("/api/action",json=self.payload(v,"pass")).status_code,400)
        v=self.act(v,"retry_opening")
        self.assertNotEqual(v["confirmation"]["ref"],old)
        self.assertGreaterEqual(self.client.post("/api/confirm",json=self.payload(v,confirmation_ref=old)).status_code,400)
        self.digit=8
        self.first(self.act(v),2)

    def test_withdraw_only_unrolled_part(self):
        self.first(self.act(self.start("attack"),"modify"),0)
        self.first(self.act(self.act(self.start("attack")),"modify"),1)

    def test_model_handoff_restarts_after_material_read_and_after_dice(self):
        story,plan=setup.warehouse("defend")
        plan.keeper_notes="私有目标甲"
        story.materials["夜班看守"]="私有原文乙"
        finish=("finish_combat_reply",{"reply":"请根据现场作出选择。"})
        script=Script(("read_combat_setup_materials",{"names":["夜班看守"]}),None,
            ("submit_combat_setup",plan.model_dump()),
            ("assess_opening",dict(decision="check",roller="target",statistic="侦查",reason="私有细节丙")),
            finish,None,
            ("declare_combat_maneuver",dict(actor_ref="1",target_ref="0",goal="争夺账本",on_success={"description":"取得账本。"})),
            finish,finish)
        self.connect(script)
        v=self.client.post("/api/story",json=story.model_dump()).json()
        self.assertTrue(v["loading"] and v["paused"])
        self.assertNotIn("私有",str(v))
        token=self.client.cookies[COOKIE_NAME]
        self.connect(script)
        self.client.cookies.set(COOKIE_NAME,token)
        v=self.act(v,"continue")
        self.assertFalse(v["paused"],v["pause_reason"])
        self.assertEqual(script.requests[0][0],["read_combat_setup_materials","submit_combat_setup"])
        self.assertNotIn("私有原文乙",script.requests[0][1])
        self.assertIn("私有原文乙",script.requests[2][1])
        self.assertEqual(script.requests[3][0],["assess_opening"])
        self.assertIn("私有目标甲",script.requests[3][1])
        self.assertNotIn("私有原文乙",script.requests[3][1])
        self.assertEqual(len(script.requests),4)
        self.assertNotIn("争夺账本",str(v))
        self.assertNotIn("私有",str(v))
        card=v["confirmation"]
        v=self.act(v,"message",request_kind="question",message="现在轮到谁？")
        self.assertEqual(script.requests[4][0],["finish_combat_reply"])
        self.assertNotIn("私有",script.requests[4][1])
        self.assertEqual(v["confirmation"],card)
        self.digit=8
        v=self.act(v)
        self.assertTrue(v["paused"])
        self.assertEqual(len(v["rolls"]),1)
        self.first(self.act(v,"continue"),2)
        self.assertEqual(script.requests[6][0],["declare_combat_maneuver"])
        self.assertNotIn("assess_opening",script.requests[7][0])

    def test_prior_notice_and_single_actor_authority(self):
        story,plan=setup.warehouse("defend")
        story.prior_actor,story.prior_target="夜班看守","林岚"
        engine=self.combat.engine
        for verdict,kind in (("noticed","action"),("unnoticed","opening_action")):
            story.prior_notice=verdict
            s=setup.build(engine,story,plan,"model","seed")
            self.assertEqual(engine.decision(s)["kind"],kind)
            self.assertEqual(s["rolls"],[])
        with self.assertRaises(DemoError):
            engine.end_combat(s)
        with self.assertRaises(DemoError):
            opening.stage_attempt(engine,s,dict(attacker="0",defender="1",kind="maneuver"))
        plan.opening.actor="林岚"
        with self.assertRaises(DemoError):
            setup.build(engine,story,plan,"model","seed")

    def test_npc_auto_roll_and_early_end(self):
        story,plan=setup.warehouse("defend")
        e=self.combat.engine
        s=setup.build(e,story,plan,"model","stable")
        sid,_=self.combat.store.create(s)
        opening.assess(e,sid,s,opening.Assessment(decision="check",roller="actor",statistic="潜行",reason="突然伸手"),"op")
        self.assertEqual((len(s["rolls"]),e.decision(s)["kind"]),(1,"opening_action"))
        e._declare_maneuver(s,Maneuver(action_type="combat_maneuver",actor_ref="1",target_ref="0",
            goal="争夺账本",on_success={"description":"取到账本。"}),"attempt")
        e.drive(sid,s)
        self.assertIsNotNone(s["resolution"])
        e.end_combat(s)
        self.assertEqual(e.decision(s)["kind"],"ended")
        self.assertEqual(s["flow"]["G"]["spent"],[])

    def test_actual_values_and_seeded_templates(self):
        story,plan=setup.warehouse("normal")
        guard=story.people[1]
        guard.values["敏捷"]=85
        a=setup.build(self.combat.engine,story,plan,"model","fixed")
        b=setup.build(self.combat.engine,story,plan,"model","fixed")
        self.assertEqual(a["actors"],b["actors"])
        self.assertEqual(a["actors"]["1"]["dex"],85)
        self.assertEqual(a["flow"]["ctx"]["currentPlayer"],"1")
        self.assertEqual(names.statistic(a,"0","聆听"),"listen")
        self.assertNotIn("聆听",a["setup"]["skills"])
        guard.age=25
        del guard.values["敏捷"]
        observed={setup.generate(guard,"普通人",str(i))["敏捷"]-50 for i in range(2000)}
        self.assertEqual(observed,set(range(-8,9)))
        for name,template in setup.TEMPLATES.items():
            guard.age=89
            self.assertGreater(min(setup.generate(guard,name,"older").values()),0)

    def test_three_people_and_assessment_without_roll(self):
        story,plan=setup.warehouse("defend")
        companion=story.people[0].model_copy(deep=True)
        companion.name="周衡"
        companion.player=False
        companion.values["敏捷"]=60
        story.people[0].items=[]
        story.people.append(companion)
        plan.participants.append(setup.Participant(name="周衡",side="pc"))
        plan.opening.target="周衡"
        engine=self.combat.engine
        for choice in ("normal","unnoticed"):
            s=setup.build(engine,story,plan,"model","three")
            sid,_=self.combat.store.create(s)
            opening.assess(engine,sid,s,opening.Assessment(decision=choice,reason="已有事实"),"three")
            self.assertEqual(s["rolls"],[])
            self.assertEqual(s["objects"]["item_2_0"]["holder"],"2")
            self.assertEqual(s["flow"]["G"]["spent"],[])
            if choice=="unnoticed":
                self.assertEqual(s["prelude"]["target"],"2")
                self.assertEqual(engine.decision(s)["tool"],"declare_combat_maneuver")
            else:
                self.assertEqual(engine.decision(s)["actor_ref"],"0")
            with self.assertRaises(DemoError):
                opening.assess(engine,sid,s,opening.Assessment(decision=choice,reason="重复"),"again")

    def test_missing_skill_keeps_notice_unresolved(self):
        story,plan=setup.warehouse("defend")
        del story.people[1].values["潜行"]
        engine=self.combat.engine
        s=setup.build(engine,story,plan,"model","missing")
        with self.assertRaisesRegex(DemoError,"unsupported_statistic"):
            opening.assess(engine,"unused",s,opening.Assessment(decision="check",
                roller="target",statistic="侦查",reason="外面有动静"),"test")
        self.assertEqual(engine.decision(s)["kind"],"assessment")
        self.assertFalse(s["steps"] or s["rolls"])
