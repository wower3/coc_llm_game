"""The Director's ending declaration: contract, review evidence and case closure."""

import json
import unittest
from hashlib import sha256
from uuid import uuid4

from pydantic import ValidationError

from src_test.domain.game.settlement import SettlementProposal
from src_test.domain.scenario.models import SceneScenarioPackage
from src_test.domain.scenario.preparation import digest
from src_test.domain.scenario.releases import ConfirmedScenario
from src_test.service.harness.case_status import case_closed
from src_test.service.harness.review_packet import ending_material
from src_test.service.harness.short_tools import FinishedSceneSettlement, SubmitRoutedSceneSettlement
from src_test.service.memory_service import MemoryReader
from tests.director_fixtures import ScriptedDirectorModel
from tests.fakes_runtime import MemoryDatabase
from tests.opening_fixtures import NewOpeningRoom
from tests.review_fixtures import review_reply
from tests.scene_mode_fixtures import scene_bundle, scene_opening
from tests.test_director_actions import call
from tests.test_investigation_orders import settings

ENDING_TEXT = "调查员可以自由查访居民，收集关于失踪事件的线索。"


def ending_bundle():
    """A scene package whose authored materials include an `ending` entry."""
    old = scene_bundle()
    data = old.definition.model_dump(mode="json")
    data["materials"]["ending"] = {"title": "尾声", "description": "结案方式。", "refs": ["quote"]}
    definition = SceneScenarioPackage.model_validate(data)
    confirmation = old.confirmation.model_copy(update={
        "package_content_sha256": digest(definition.model_dump(mode="json")),
        "package_file_sha256": sha256(json.dumps(definition.model_dump(mode="json"), ensure_ascii=False).encode()).hexdigest()})
    return ConfirmedScenario(definition=definition, confirmation=confirmation, sources=old.sources)


def execution(f, message, version):
    from src_test.domain.game.contracts import PlayerCommand
    from src_test.service.job_service import JobExecution, JobService, job_id
    from src_test.service.turn_service import TurnService
    view = TurnService(f.factory).submit(f.player, f.room, f.character,
        PlayerCommand(command_id="ending-" + uuid4().hex[:8], expected_state_version=version, message=message))
    jobs = JobService(f.factory)
    claim = jobs.claim(f.room, job_id(f.room, view.turn_id, "director"), worker_id="ending-worker",
                       ttl_seconds=900, expected_turn_revision=0)
    return JobExecution(jobs, claim)


class EndingFlagContract(unittest.TestCase):
    def test_scene_settlement_carries_the_flag_and_rejects_other_values(self):
        self.assertEqual(FinishedSceneSettlement(facts="x", scene_after="甲地").ending_flag, 0)
        self.assertEqual(RoutedSceneSettlement_flag(), 1)
        with self.assertRaises(ValidationError):
            FinishedSceneSettlement(facts="x", scene_after="甲地", ending_flag=2)

    def test_zero_flag_is_not_serialised_so_earlier_hashes_hold(self):
        plain = SettlementProposal(proposal_id="p", expected_state_version=1)
        declared = SettlementProposal(proposal_id="p", expected_state_version=1, ending_flag=1)
        self.assertNotIn("ending_flag", plain.model_dump(mode="json"))
        self.assertEqual(declared.model_dump(mode="json")["ending_flag"], 1)
        self.assertNotEqual(plain.content_hash, declared.content_hash)


def RoutedSceneSettlement_flag():
    return SubmitRoutedSceneSettlement(
        settlement={"facts": "调查员说完结论。", "scene_after": "甲地", "ending_flag": 1},
        reply="你把结论说完了。").settlement.ending_flag


class EndingMaterial(unittest.TestCase):
    def test_closing_receipt_is_the_only_closure_marker(self):
        from types import SimpleNamespace
        from src_test.service.harness.case_status import closed_turn
        idle = SimpleNamespace(payload={"record_type": "settlement_receipt",
                                        "turn_id": "turn-1", "proposal": {"steps": []}})
        closing = SimpleNamespace(payload={"record_type": "settlement_receipt",
                                           "turn_id": "turn-2", "proposal": {"ending_flag": 1}})
        self.assertIsNone(closed_turn([idle]))
        self.assertEqual(closed_turn([idle, closing]), "turn-2")

    def test_ending_text_comes_from_the_authored_material(self):
        bundle = ending_bundle()
        self.assertEqual(ending_material(bundle), ENDING_TEXT)

    def test_release_without_an_ending_material_yields_nothing(self):
        self.assertIsNone(ending_material(scene_bundle()))


class DeclaredEnding(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        self.f = NewOpeningRoom(self.db.work, bundle=ending_bundle(), spec_factory=scene_opening)
        self.addCleanup(self.f.client.close)
        self.f.prepare()
        response = self.f.initialize()
        self.assertEqual(response.status_code, 200, response.text)

    def version(self):
        with self.db.work() as work:
            return work.sessions.get(self.f.room).state_version

    def harness(self, replies):
        from src_test.adapter.runtime_services import assemble_harness
        director = ScriptedDirectorModel(replies, database=self.db)
        raw = json.loads(review_reply("approve")["content"])
        raw.pop("issues", None)
        raw.pop("evidence", None)
        reviewer = ScriptedDirectorModel([{"content": json.dumps(raw, ensure_ascii=False)}], database=self.db)
        runtime = assemble_harness(self.db.work, settings(), director_model=director, review_model=reviewer,
            condition_model=ScriptedDirectorModel([], database=self.db),
            narration_model=ScriptedDirectorModel([], database=self.db),
            output_model=ScriptedDirectorModel([], database=self.db))
        return runtime, director, reviewer

    def closing_call(self):
        return call("propose_turn", {"settlement": {"facts": "调查员把调查结论全部交代清楚，委托人的问题得到答复。",
            "scene_after": "甲地", "ending_flag": 1}, "reply": "你把结论说完，屋里安静下来。",
            "evidence": ["quote"]}, key="closing")

    def test_declared_ending_is_reviewed_with_the_material_and_closes_the_case(self):
        runtime, director, reviewer = self.harness([self.closing_call()])
        result = runtime.reviewed_director.run(execution(self.f, "把调查结果全部告诉委托人。", self.version()))
        self.assertEqual(result.status, "completed")
        with self.db.work() as work:
            receipts = [row for row in work.events.recent(self.f.room, limit=50)
                        if row.payload.get("record_type") == "settlement_receipt"]
            self.assertEqual(receipts[-1].payload["proposal"]["ending_flag"], 1)
            self.assertTrue(case_closed(work, self.f.room))
        review_request = json.dumps(reviewer.requests[-1], ensure_ascii=False)
        self.assertIn(ENDING_TEXT, review_request)

    def test_closing_turn_still_publishes_its_approved_reply_and_acknowledges(self):
        from src_test.domain.game.feed import FeedAcknowledgement
        from src_test.service.feed_service import FeedService
        from src_test.service.game_service import GameService
        from src_test.service.job_service import JobExecution, JobService, job_id
        runtime, _, _ = self.harness([self.closing_call()])
        closing = execution(self.f, '交代调查结果。', self.version())
        self.assertEqual(runtime.reviewed_director.run(closing).status,'completed')
        game = GameService(self.db.work)
        self.assertEqual(game.play_view(self.f.player,self.f.room,self.f.character)['case_status'].status,'closing')
        jobs = JobService(self.db.work)
        claim = jobs.claim(self.f.room,job_id(self.f.room,closing.claim.turn_id,'narration'),worker_id='closing-narrator')
        narration = runtime.narrator.run(JobExecution(jobs,claim))
        self.assertEqual(narration.status,'completed')
        feeds = FeedService(self.db.work)
        page = feeds.page(self.f.player,self.f.room)
        self.assertEqual(len(page.items),1)
        message = page.items[0]
        self.assertEqual(message.payload.text,'你把结论说完，屋里安静下来。')
        feeds.acknowledge(self.f.player,self.f.room,message.message_id,
                          FeedAcknowledgement(receipt_token=message.receipt_token))
        self.assertEqual(game.play_view(self.f.player,self.f.room,self.f.character)['case_status'].status,'closed')
        self.assertEqual(feeds.history(self.f.player,self.f.room).items[0].payload.text,message.payload.text)
