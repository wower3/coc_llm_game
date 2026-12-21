"""CHG462: a declared item transfer is part of the successful maneuver."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pydantic import ValidationError

from demos.combat.src import contracts, tool_actions, names
from demos.combat.src.context_view import model_exchange
from demos.combat.src.runtime import Combat
from demos.combat.src.storage import Store
from demos.combat.tests.test_combat_demo import Sequence
from demos.combat.tests.test_chg401_verdict import digits
from demos.combat.tests import test_chg457_opening as opening


def transfer(name="账本", owner="1", recipient="0"):
    return dict(kind="take_item", item_name=name, from_holder=owner, actor_ref=recipient)


class ManeuverTransfer(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        game = Combat(Store(Path(tmp.name)/"demo.db"))
        self.sid, _ = game.new("rules", "attack")
        self.engine = game.engine
        _, self.s = game.store.state(self.sid)
        self.item = self.s["objects"]["book"] = dict(name="账本",holder="1",revision=0)

    def declare(self, *parts, description="争夺成功。"):
        name = "declare_combat_maneuver"
        req = contracts.MODELS[name].model_validate(dict(
            actor_ref="0", target_ref="1", goal="争取账本",
            on_success=dict(description=description, consequences=list(parts))))
        action = tool_actions.action_for(name, req, self.s, self.engine.catalogue)
        self.engine.propose(self.sid, self.s, action, "declare")

    def respond(self):
        action = contracts.Propose.model_validate({"action":dict(
            action_type="dodge",respond_to=self.s["exchange"]["id"])}).action
        self.engine.propose(self.sid,self.s,action,"response")
        return self.engine.confirmation(self.s)

    def resolve(self, card, rolls=(11,88)):
        self.engine.randbelow = Sequence(*digits(*rolls))
        self.engine.confirm(self.sid,self.s,card["ref"])

    def test_success_applies_once_with_other_effects_and_no_extra_turn(self):
        self.declare(transfer(), description="对方失去平衡。")
        card = self.respond()
        self.assertNotIn("on_success",card)
        self.assertEqual((self.item["holder"],self.item["revision"]),("1",0))
        self.resolve(card)
        self.assertEqual((self.item["holder"],self.item["revision"]),("0",1))
        self.assertEqual([self.s["actors"][k]["revision"] for k in ("0","1")],[1,1])
        self.assertIn("对方失去平衡。",str(self.s["results"]))
        self.assertNotIn("on_success",model_exchange(self.s))
        self.assertEqual(self.engine.decision(self.s)["kind"],"resolution")
        self.assertEqual(self.s["flow"]["G"]["spent"],[])
        with self.assertRaises(contracts.DemoError):
            self.resolve(card)
        self.assertEqual(self.item["revision"],1)

    def test_failure_keeps_original_owner(self):
        self.declare(transfer())
        self.resolve(self.respond(),(88,11))
        self.assertEqual((self.item["holder"],self.item["revision"]),("1",0))

    def test_cancel_invalidates_plan(self):
        self.declare(transfer())
        card = self.respond()
        self.engine.modify(self.sid,self.s)
        self.assertIsNone(self.s["exchange"])
        with self.assertRaises(contracts.DemoError):
            self.resolve(card)
        self.assertEqual((self.item["holder"],self.item["revision"],self.s["rolls"]),("1",0,[]))

    def test_invalid_plans_rejected_before_declaration(self):
        for parts in [[transfer("不存在")], [transfer(owner=None)], [transfer(owner="8")],
                      [transfer(recipient="8")], [transfer(recipient="1")],
                      [transfer(),transfer()], [transfer("徒手")]]:
            with self.subTest(parts=parts), self.assertRaises(contracts.DemoError):
                self.declare(*parts)
            self.assertIsNone(self.s["exchange"])
            self.assertEqual(self.s["steps"],[])
        with self.assertRaises(ValidationError):
            self.declare(dict(kind="take_item",actor_ref="0",item_name="账本"))
        self.assertEqual((self.s["rolls"],self.item["revision"]),([],0))

    def test_ambiguous_name_needs_label_and_resolves_one_instance(self):
        other = self.s["objects"]["book2"] = deepcopy(self.item)
        with self.assertRaises(contracts.DemoError):
            self.declare(transfer())
        label = names.item_labels(self.s,self.engine.catalogue,"1")["book2"]
        self.declare(transfer(label))
        self.resolve(self.respond())
        self.assertEqual([v["holder"] for v in (self.item,other)],["1","0"])

    def test_ground_pickup_uses_explicit_null(self):
        self.item["holder"] = None
        self.declare(transfer(owner=None))
        self.resolve(self.respond())
        self.assertEqual((self.item["holder"],self.item["revision"]),("0",1))

    def test_text_alone_does_not_infer_inventory_changes(self):
        self.declare(description="账本被拿走。")
        self.resolve(self.respond())
        self.assertEqual((self.item["holder"],self.item["revision"]),("1",0))


class OpeningTransfer(unittest.TestCase):
    def test_confirm_replay_and_cancel_via_http(self):
        api = opening.OpeningTests()
        api.setUp()
        self.addCleanup(api.doCleanups)
        for digit, cancel, result in [(1,False,("0",1)),(9,False,("1",0)),(1,True,("1",0))]:
            api.digit = 1
            v = api.act(api.start("attack"))
            state = api.state()
            self.assertEqual(state["exchange"]["on_success"]["consequences"],[transfer()])
            self.assertNotIn("take_item",str(v["confirmation"]))
            self.assertEqual(state["objects"]["item_1_0"]["holder"],"1")
            api.digit = digit
            cmd = api.payload(v,"modify" if cancel else "confirm")
            url = "/api/action" if cancel else "/api/confirm"
            after = api.client.post(url,json=cmd)
            self.assertEqual(after.status_code,200)
            api.first(after.json(),1 if cancel else 2)
            self.assertEqual(api.client.post(url,json=cmd).json(),after.json())
            item = api.state()["objects"]["item_1_0"]
            self.assertEqual((item["holder"],item["revision"]),result)

    def test_restart_after_transfer_reuses_result(self):
        api = opening.OpeningTests()
        api.setUp()
        self.addCleanup(api.doCleanups)
        story, plan = opening.setup.warehouse("attack")
        story.prior_notice = "unnoticed"
        story.prior_actor, story.prior_target = plan.opening.actor, plan.opening.target
        finish = ("finish_combat_reply",dict(reply="请确认当前行动。"))
        script = opening.Script(("submit_combat_setup",plan.model_dump()),
            ("declare_combat_maneuver",dict(actor_ref="0",target_ref="1",goal="争夺账本",
                on_success=dict(description="取得账本。",consequences=[transfer()]))),finish,None)
        api.connect(script)
        v = api.client.post("/api/story",json=story.model_dump()).json()
        before = api.state()["objects"]["item_1_0"]
        self.assertEqual((before["holder"],before["revision"]),("1",0))
        paused = api.act(v)
        self.assertTrue(paused["paused"])
        item = api.state()["objects"]["item_1_0"]
        self.assertEqual((item["holder"],item["revision"]),("0",1))
        cookie = api.client.cookies
        continuation = opening.Script(finish,("finish_combat_reply",dict(reply="账本已经在你手里。")))
        api.connect(continuation)
        api.client.cookies.update(cookie)
        api.first(api.act(paused,"continue"),1)
        s = api.state()
        self.assertEqual(s["objects"]["item_1_0"],item)
        self.assertEqual(sum("账本的持有人由" in s["results"][k]["text"] for k in s["events"]),1)
        self.assertIn("账本的持有人由",continuation.requests[0][1])
