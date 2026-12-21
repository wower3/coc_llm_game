"""Real room transactions and Node flow. No live model, user database or browser."""
import json
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from demos.combat.src import weapons
from demos.combat.src.contracts import Command
from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.domain.game.feed import FeedAcknowledgement
from src_test.domain.game.opening import OpeningSpec
from src_test.domain.game.settlement import SettlementProposal
from src_test.domain.game.turns import RoomBusy
from src_test.service.combat_service import CombatService
from src_test.service.combat_handoff import current_combat
from src_test.service.job_service import JobExecution, JobService, job_id
from src_test.service.feed_service import FeedService
from tests import test_ending_flag as base
from tests.director_fixtures import ScriptedDirectorModel
from tests.fakes_runtime import MemoryDatabase
from tests.opening_fixtures import NewOpeningRoom
from tests.scene_mode_fixtures import scene_opening
from tests.test_director_actions import call
from pydantic import ValidationError


def opening(f):
    spec = scene_opening(f).model_dump(mode="json")
    spec["characters"][0]["sheet"] = dict(name="林岚",attributes=dict(strength=55,dexterity=95,
        constitution=55,size=50,power=55,appearance=50,intelligence=65,education=70),
        skills=dict(brawl=55,dodge=40,spot_hidden=60,first_aid=40),vitals=dict(
        hit_points=10,magic_points=11,sanity=55,luck=50))
    return OpeningSpec.model_validate(spec)


def proposal(flag=True, key="one", **more):
    settlement = dict(facts="守卫挥拳拦截。",scene_after="甲地", **more)
    if flag is not None:
        settlement["combat"] = flag
    return call("propose_turn", {"settlement":settlement,"reply":"守卫挥拳向你打来。"}, key)


def load_reply(**more):
    plan = dict(scene="门前对峙。",participants=[dict(name="林岚", side="pc"),
        dict(name="守卫",side="enemy",new_npc="拦门的普通守卫",goal="拦截",template="普通人")],
        skills=["闪避"],equipment_types=[])
    return {"content":json.dumps({**plan, **more},ensure_ascii=False)}


def publish(runtime, f, execution):
    jobs = JobService(f.factory)
    claim = jobs.claim(f.room,job_id(f.room,execution.claim.turn_id,"narration"),worker_id="test-narrator")
    assert runtime.narrator.run(JobExecution(jobs,claim)).status=="completed"
    feed = FeedService(f.factory)
    msg, = (m for m in feed.page(f.player, f.room).items if m.payload.turn_id == execution.claim.turn_id)
    feed.acknowledge(f.player, f.room, msg.message_id, FeedAcknowledgement(receipt_token=msg.receipt_token))
    return msg.payload.text


class CombatRoom(unittest.TestCase):
    harness = base.DeclaredEnding.harness
    version = base.DeclaredEnding.version

    def setUp(self):
        self.db = MemoryDatabase()
        self.f = f = NewOpeningRoom(self.db.work, bundle=base.ending_bundle(),spec_factory=opening)
        self.addCleanup(f.client.close)
        f.prepare()
        self.assertEqual(f.initialize().status_code,200)
        self.args = (f.player, f.room, f.character)
        self.loader = ScriptedDirectorModel([load_reply()], database=self.db)
        self.director = ScriptedDirectorModel([], database=self.db)
        self.service = self.new_service()

    def new_service(self):
        return CombatService(self.db.work, settings=base.settings().director, loader=self.loader,
                             director=self.director, catalogue=weapons._catalogue())

    def row(self):
        with self.db.work() as work:
            row = current_combat(work, self.f.room)
            return row and row.payload

    def settle(self, replies=None, revise=False):
        runtime, director, reviewer = self.harness(replies or [proposal()])
        if revise:
            reviewer.replies.insert(0,{"content":json.dumps(dict(verdict="revise",feedback="仅修正开战标志。"))})
        execution = base.execution(self.f,"强闯。",1)
        self.assertEqual(runtime.reviewed_director.run(execution).status,"completed")
        self.assertEqual(reviewer.calls,2 if revise else 1)
        self.assertEqual(runtime.reviewed_director.run(execution).status,"completed")
        self.assertEqual(self.loader.calls,0)
        self.assertEqual(self.service.view(*self.args),{"status":"none"})
        if self.row():
            with self.assertRaises(RoomBusy):
                self.service.prepare(*self.args,self.row()["id"])
        publish(runtime,self.f,execution)

    def test_published_only_once_and_visible_to_controller_only(self):
        self.settle()
        key = self.row()["id"]
        self.assertEqual(self.service.view(*self.args)["status"],"pending")
        with self.assertRaises(RoomBusy):
            base.execution(self.f,"重复剧情",self.version())
        with patch.object(self.loader, "respond", wraps=self.loader.respond) as model:
            view = self.service.prepare(*self.args,key)
            self.assertEqual(view["status"],"active")
            self.assertFalse(model.call_args.args[1])
        self.assertEqual(self.new_service().prepare(*self.args,key),view)
        self.assertEqual(self.loader.calls,1)
        self.assertEqual(view["combat"]["history"],[])
        self.assertEqual(view["combat"]["actors"][0]["hp"],10)
        self.assertNotIn("hp",view["combat"]["actors"][1])
        self.assertEqual(self.row()["bindings"]["0"],["character",self.f.character])
        self.assertEqual(self.row()["bindings"]["1"][0],"temporary")
        app = create_runtime_app(self.f.auth, combat_service=self.service)
        path = f"/sessions/{self.f.room}/characters/{self.f.character}/combat"
        with TestClient(app) as client:
            self.assertEqual(client.get(path,headers=self.f.owner_headers).status_code,403)
            self.assertEqual(client.get(path,headers=self.f.player_headers).json(),view)
            self.assertEqual(client.post(path+"/"+key+"/prepare",headers=self.f.player_headers).json(),view)

    def test_cancel_with_unchanged_text(self):
        self.settle([proposal(),proposal(False,"new")],True)
        self.assertIsNone(self.row())

    def test_omitted_flag_clears_request(self):
        self.settle([proposal(),proposal(None,"new")],True)
        self.assertIsNone(self.row())

    def test_add_only_flag(self):
        self.settle([proposal(False),proposal(True,"new")],True)
        self.assertEqual(self.row()["status"],"pending")

    def test_declared_ending_excludes_combat(self):
        self.settle([proposal(ending_flag=1),proposal(False,"new")])
        self.assertIsNone(self.row())

    def test_default_and_strict_bool(self):
        p = SettlementProposal(proposal_id="a",expected_state_version=1)
        self.assertNotIn("combat",p.model_dump())
        self.assertEqual(p.content_hash,p.model_copy(update={"combat":False}).content_hash)
        self.assertNotEqual(p.content_hash,p.model_copy(update={"combat":True}).content_hash)
        for value in ("true",1,0,None,{}):
            with self.assertRaises(ValidationError):
                base.FinishedSceneSettlement(facts="正面冲突",scene_after="甲地",combat=value)

    def test_resume_and_no_partial_load(self):
        self.settle()
        key = self.row()["id"]
        self.loader.replies.insert(0, RuntimeError("private transport details"))
        view = self.service.prepare(*self.args,key)
        self.assertEqual(view["status"],"paused")
        self.assertNotIn("state",self.row())
        self.assertNotIn("private",str(view))
        self.assertEqual(self.new_service().prepare(*self.args,key)["status"],"active")
        self.assertEqual(self.loader.calls,2)

    def test_duplicate_person_rejected_then_repaired(self):
        self.settle()
        self.loader.replies.insert(0,load_reply(participants=[
            dict(name="林岚",side="pc"),dict(name="林岚",side="enemy",new_npc="另一人")]))
        self.service.start_published(self.f.room)
        self.assertEqual(self.loader.calls,2)
        self.assertEqual(self.row()["status"],"active")

    def test_duplicate_claim_during_load(self):
        self.settle()
        key = self.row()["id"]
        observations = []
        def attempt(*_):
            observations.append(self.service.view(*self.args)["status"])
            with self.assertRaises(RoomBusy):
                self.new_service().prepare(*self.args, key)
        self.loader.hook = attempt
        self.assertEqual(self.service.prepare(*self.args, key)["status"], "active")
        self.assertEqual(observations, ["busy"])
        self.assertEqual(self.loader.calls, 1)

    def test_question_and_replay_via_room_api(self):
        self.settle()
        self.service.start_published(self.f.room)
        view = self.service.view(*self.args)
        key = view["id"]
        self.director.replies.append(call("finish_combat_reply", {"reply":"你手里没有武器。"}))
        app = create_runtime_app(self.f.auth, combat_service=self.service)
        path = f"/sessions/{self.f.room}/characters/{self.f.character}/combat/{key}/commands"
        command = Command(command_id="test-ask", expected_version=view["version"], action="message",
                          message="我拿着什么？", request_kind="question")
        with TestClient(app) as client:
            def post(c):
                return client.post(path, headers=self.f.player_headers, json=c.model_dump())
            answer = post(command)
            self.assertEqual(answer.status_code, 200)
            data = answer.json()["combat"]
            self.assertFalse(data["paused"])
            self.assertEqual(data["history"][-1]["text"], "你手里没有武器。")
            for field in ("round", "actors", "rolls", "allowed"):
                self.assertEqual(data[field], view["combat"][field])
            self.assertEqual(post(command).json(), answer.json())
            self.assertGreaterEqual(post(command.model_copy(update={"command_id":"test-stale"})).status_code,400)
            self.assertGreaterEqual(post(command.model_copy(update={"message":"同一标识不同正文"})).status_code,400)
        self.assertEqual(self.director.calls,1)

    def test_preserve_known_hp_above_template_ceiling(self):
        self.settle()
        key = self.row()["id"]
        with self.db.work() as work:
            row = current_combat(work, self.f.room, lock=True)
            data = row.payload
            data["people"].append(dict(kind="npc",actor="npc_test",items=[],
                value=dict(name="守卫",variables={"hp": 21})))
            work.states.put(self.f.room,"director","room-combat",data,expected_version=row.version)
            work.commit()
        self.loader.replies = [load_reply(participants=[dict(name="林岚",side="pc"),
            dict(name="守卫",side="enemy",goal="拦截",template="普通人")])]
        self.assertEqual(self.service.prepare(*self.args,key)["status"],"active")
        guard = self.row()["state"]["actors"]["1"]
        self.assertEqual(guard["hp"],21)
        self.assertGreaterEqual(guard["max_hp"],21)
        self.assertEqual(self.row()["bindings"]["1"], ["npc","npc_test"])

    def test_prior_notice_requires_approved_fact_and_same_pair(self):
        from src_test.service import combat_loader
        from demos.combat.src.contracts import DemoError
        self.settle()
        request = self.row()
        request["reply"] = "你从背后突然出手。"
        request["facts"] = "林岚偷袭守卫，已判定守卫没有察觉林岚的接近。"
        story = combat_loader.packet(request, self.service.catalogue)
        engine = self.service._engine(None).engine
        op = dict(actor="林岚",target="守卫",action="挥拳",situation="守卫背对林岚",kind="melee")
        prior = dict(actor="林岚",target="守卫",result="unnoticed",quote=story.facts)
        def build(notice):
            config = load_reply(opening=op, prior_notice=notice)
            plan = combat_loader.Plan.model_validate_json(config["content"])
            return combat_loader.build(engine,request,story,plan)[0]
        self.assertEqual(build(None)["prelude"]["stage"], "assess")
        self.assertEqual(build(prior)["prelude"]["stage"], "attempt")
        with self.assertRaises(DemoError):
            build({**prior,"quote":"守卫未发现林岚。"})
        with self.assertRaises(DemoError):
            build({**prior,"actor":"守卫","target":"林岚"})

    def test_long_scene_and_duplicate_material(self):
        from src_test.service import combat_loader
        self.settle()
        request = self.row()
        request["reply"] = "你迎上前。"
        original = "甲"*16000 + "末尾"
        request["context"].update(first={"a": original},extra=[
            {"text":original},{"text":original+"\n\n补充"},{"text":"补充"}])
        packet = combat_loader.packet(request, self.service.catalogue)
        self.assertEqual(packet.scene_text, original[:16000])
        self.assertEqual(list(packet.materials.values()), ["末尾","补充"])
        self.assertFalse(packet.unread_materials())

    def test_rollback_after_enqueuing_does_not_start_or_change_version(self):
        from src_test.service import combat_handoff
        enqueue = combat_handoff.enqueue
        observed = []
        def fail_after_write(work, turn, receipt):
            enqueue(work, turn, receipt)
            observed.append(current_combat(work, self.f.room).payload["status"])
            raise RuntimeError("injected before commit")
        runtime, _, reviewer = self.harness([proposal()])
        execution = base.execution(self.f, "强闯。", 1)
        with patch.object(combat_handoff, "enqueue", fail_after_write):
            try:
                result = runtime.reviewed_director.run(execution)
            except RuntimeError as err:
                self.assertEqual(str(err), "injected before commit")
            else:
                self.assertNotEqual(result.status, "completed")
        self.assertEqual(observed, ["pending"])
        self.assertEqual(reviewer.calls, 1)
        self.assertIsNone(self.row())
        self.assertEqual(self.version(), 1)
        self.service.start_published(self.f.room)
        self.assertEqual(self.loader.calls, 0)

    def test_declaring_another_location_does_not_approve_combat(self):
        draft = proposal()
        draft["tool_calls"][0]["arguments"]["settlement"]["scene_after"] = "乙地"
        self.settle([draft, proposal(False, "corrected")])
        self.assertIsNone(self.row())

    def test_expired_loading_lease_resumes_and_rejects_stale_writer(self):
        self.settle()
        key = self.row()["id"]
        stale = self.service._claim(*self.args,key,loading_only=True)
        from src_test.domain.game.storage import VersionConflict
        with patch("src_test.service.combat_service.time.time", return_value=self.row()["until"]+1):
            self.assertEqual(self.new_service().prepare(*self.args,key)["status"],"active")
        with self.assertRaises(VersionConflict):
            self.service._release(stale)
        self.assertEqual(self.loader.calls,1)

    def test_receipt_api_starts_loading_after_publication_and_only_once(self):
        runtime, _, _ = self.harness([proposal()])
        execution = base.execution(self.f, "强闯。", 1)
        self.assertEqual(runtime.reviewed_director.run(execution).status, "completed")
        jobs = JobService(self.f.factory)
        room = self.f.room
        claim = jobs.claim(room,job_id(room,execution.claim.turn_id,"narration"),worker_id="test-narrator")
        self.assertEqual(runtime.narrator.run(JobExecution(jobs,claim)).status,"completed")
        feed = FeedService(self.f.factory)
        msg, = feed.page(self.f.player, room).items
        self.assertEqual(self.loader.calls, 0)
        app = create_runtime_app(self.f.auth, feed_service=feed, combat_service=self.service)
        path = f"/sessions/{room}/feed/{msg.message_id}/ack"
        with TestClient(app) as client:
            for _ in range(2):
                result = client.post(path, headers=self.f.player_headers,
                                     json={"receipt_token":msg.receipt_token})
                self.assertEqual(result.status_code,200)
                self.assertEqual(self.loader.calls,1)
                self.assertEqual(self.service.view(*self.args)["status"],"active")
