"""Real HTTP handlers and Node flow, with scripted replies for loading edge cases."""
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from demos.combat.src import setup, runtime, weapons
from demos.combat.src.app import create_app, COOKIE_NAME
from demos.combat.tests.test_chg457_opening import Script

READ = "read_combat_setup_materials"
SUBMIT = "submit_combat_setup"


class LoaderTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "test.db"
        self.story, self.plan = setup.warehouse("normal")

    def start(self, *steps):
        self.script = Script(*steps, (SUBMIT,self.plan.model_dump()))
        self.connect()
        response = self.client.post("/api/story",json=self.story.model_dump())
        self.assertEqual(response.status_code,200)
        return response.json()

    def connect(self):
        app = create_app(self.db, catalogue=weapons._catalogue(),
                         agent_factory=lambda store: runtime.Agent(store,model=self.script))
        self.combat = app.state.combat
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_already_supplied_once_and_no_remaining_catalogue(self):
        self.story.cited = ["夜班看守","夜班看守"]
        self.assertFalse(self.start()["paused"])
        tools,text = self.script.requests[0]
        self.assertEqual(tools,[SUBMIT])
        self.assertNotIn("【可补读的剧本材料】",text)
        self.assertIn("【已提供的剧本材料】",text)
        self.assertEqual(text.count("看守只想留下账本。"),1)

    def test_no_materials(self):
        self.story.materials = {}
        self.assertFalse(self.start()["paused"])
        tools,text = self.script.requests[0]
        self.assertEqual(tools,[SUBMIT])
        self.assertNotIn("【可补读的剧本材料】",text)
        self.assertNotIn("【已提供的剧本材料】",text)

    def test_partial_read_duplicate_unknown_and_resume(self):
        self.story.materials={"已给":"先前已给的正文","新甲":"甲正文","新乙":"乙正文"}
        self.story.cited=["已给"]
        v=self.start((READ,{"names":["已给","新甲","新甲","不存在"]}),None,
                     (READ,{"names":["新甲","新乙"]}))
        self.assertTrue(v["paused"])
        cookie=self.client.cookies[COOKIE_NAME]
        self.connect()
        self.client.cookies.set(COOKIE_NAME,cookie)
        r=self.client.post("/api/continue",json=dict(action="continue",work_ref=v["work_ref"],
                               command_id="resume",expected_version=v["version"]))
        self.assertFalse(r.json()["paused"])
        calls=self.script.requests
        self.assertEqual([t for t,_ in calls],[[READ,SUBMIT]]*3+[[SUBMIT]])
        part=calls[0][1].split("【可补读的剧本材料】")[1].split("【")[0]
        self.assertIn("新甲",part)
        self.assertIn("新乙",part)
        self.assertNotIn("已给",part)
        for body in self.story.materials.values():
            self.assertEqual(calls[-1][1].count(body),1)
        self.assertIn("未找到该材料",calls[-1][1])
        self.assertIn("已提供全文",calls[-1][1])

    def test_player_goal_skipped_and_ally_not_lost(self):
        ally = self.story.people[0].model_copy(deep=True)
        ally.name,ally.player,ally.items="周衡",False,[]
        # The script covers loading only. Avoid a random initiative tie
        # that would require a second reply for the ally's regular turn.
        ally.values["敏捷"]=40
        self.story.people.insert(0,ally)
        self.plan.participants[0].goal="擅自替玩家决定的目标"
        self.plan.participants.insert(0,setup.Participant(name="周衡",side="pc",goal="保护同伴"))
        v=self.start()
        self.assertFalse(v["paused"])
        store=self.combat.store
        sid=store.authenticate(self.client.cookies[COOKIE_NAME])
        state=store.state(sid)[1]
        goals={state["actors"][key]["name"]:value for key,value in state["setup"]["goals"].items()}
        self.assertEqual(goals,{"周衡":"保护同伴","夜班看守":"留下账本"})
        self.assertEqual(len(self.script.requests),1)
        self.assertNotIn("擅自替玩家决定的目标",str(state))
        self.assertEqual(state["setup"]["initial_request"],self.story.player_message)
        schema=setup.TOOLS[-1]["function"]["parameters"]
        self.assertIn("玩家控制",schema["$defs"]["Participant"]["properties"]["goal"]["description"])
