"""Public cards expose check mechanics, while outcome branches stay in the plan."""
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient
from demos.combat.src import runtime,setup,weapons
from demos.combat.src.app import create_app,COOKIE_NAME
from demos.combat.tests.test_chg457_opening import Script


class ConfirmationPrivacy(unittest.TestCase):
    def test_l10_pending_question_and_settled_branch(self):
        yes,no="合计核对完毕。","没有看清数额。"
        for digit,actual,unused in ((1,yes,no),(8,no,yes)):
            with self.subTest(digit=digit), tempfile.TemporaryDirectory() as tmp:
                story,plan=setup.warehouse("normal")
                story.people[0].values["会计"]=63
                check=("request_combat_check",dict(actor_ref="0",statistic="会计",difficulty="regular",
                    reason="查看账单。",uses_action=False,success_description=yes,failure_description=no))
                finish=("finish_combat_reply",{"reply":"请确认本次检定。"})
                done=("finish_combat_reply",{"reply":actual})
                model=Script(("submit_combat_setup",plan.model_dump()),check,finish,finish,done,done)
                app=create_app(Path(tmp)/"test.db",catalogue=weapons._catalogue(),randbelow=lambda n:digit%n,
                    agent_factory=lambda store:runtime.Agent(store,model=model))
                with TestClient(app) as client:
                    store=app.state.combat.store
                    v=client.post("/api/story",json=story.model_dump()).json()
                    sid=store.authenticate(client.cookies[COOKIE_NAME])
                    def step(route,command,**fields):
                        res=client.post("/api/"+route,json=dict(expected_version=v["version"],
                            command_id=route,action=command,**fields))
                        self.assertEqual(res.status_code,200)
                        self.assertFalse(res.json()["paused"])
                        return res.json()
                    v=step("action","message",message="用会计核对账单。")
                    card=v["confirmation"]
                    self.assertEqual((card["base_target"],card["target"],card["reasons"]),(63,63,["查看账单。"]))
                    self.assertFalse({"success","failure","on_success"}.intersection(card))
                    plan_step=store.state(sid)[1]["steps"][0]
                    self.assertEqual((plan_step["success_description"],plan_step["failure_description"]),(yes,no))
                    q=step("question","message",request_kind="question",message="现在要确认什么？")
                    self.assertEqual(model.requests[-1][0],["finish_combat_reply"])
                    for payload in (v,q,client.get("/api/state").json(),model.requests[-1][1]):
                        self.assertNotIn(yes,str(payload))
                        self.assertNotIn(no,str(payload))
                    self.assertEqual(q["confirmation"],card)
                    self.assertEqual(q["rolls"],[])
                    v=q
                    v=step("confirm","confirm",confirmation_ref=card["ref"])
                    self.assertEqual(len(v["rolls"]),1)
                    self.assertIn(actual,store.state(sid)[1]["results"][card["ref"]]["text"])
                    self.assertNotIn(unused,str(v))

    def test_notice_and_retry_have_no_preview(self):
        with tempfile.TemporaryDirectory() as tmp:
            app=create_app(Path(tmp)/"test.db",catalogue=weapons._catalogue())
            with TestClient(app) as client:
                v=client.post("/api/new",json=dict(mode="rules",scenario="warehouse",opening="defend")).json()
                first=v["confirmation"]
                v=client.post("/api/modify",json=dict(action="modify",command_id="cancel",
                    expected_version=v["version"],confirmation_ref=first["ref"])).json()
                v=client.post("/api/action",json=dict(action="retry_opening",command_id="retry",
                    expected_version=v["version"])).json()
                for card in (first,v["confirmation"]):
                    self.assertFalse({"success","failure","on_success"}.intersection(card))
                    self.assertEqual(card["label"],"侦查检定")
                self.assertEqual(v["rolls"],[])
