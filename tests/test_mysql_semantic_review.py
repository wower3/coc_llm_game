"""Real durable review/cache/revision and one atomic settlement, model doubles."""

import json
import os
import unittest
from uuid import uuid4

from src_test.domain.game.review import ReviewWork
from src_test.domain.game.settlement import ReviewRejected
from src_test.service.harness.context_manager import ContextManager
from src_test.service.harness.director_actions import DirectorActions
from src_test.service.harness.director_runner import DirectorRunner
from src_test.service.harness.director_settlement import DirectorSettlement
from src_test.service.harness.reviewed_director import ReviewedDirector
from src_test.service.harness.semantic_reviewer import SemanticReviewer,review_work_id
from src_test.service.job_service import JobExecution,JobService
from tests import test_mysql_director as storage_fixture
from tests.context_fixtures import begin_director
from tests.director_fixtures import ScriptedDirectorModel,draft_data
from tests.review_fixtures import review_reply
from tests.settlement_fixtures import seed_settlement_rooms
from tests.test_director_actions import call,calculation


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS")=="1","explicit MySQL integration opt-in required")
class MySQLSemanticReviewTests(unittest.TestCase):
    setUpClass=classmethod(storage_fixture.MySQLDirectorTests.setUpClass.__func__)
    cleanup_namespace=classmethod(storage_fixture.MySQLDirectorTests.cleanup_namespace.__func__)
    work=classmethod(storage_fixture.MySQLDirectorTests.work.__func__)

    def test_review_cache_revision_and_settlement_survive_reconstruction(self):
        prefix=uuid4().hex[:12]+"-";room=prefix+"room-a"
        with self.work() as work:
            _,player,_=seed_settlement_rooms(work,prefix=prefix,actual=True)
            work.commit()
        execution=JobExecution(JobService(self.work),begin_director(self.work,player,room,ttl=900))
        frame=ContextManager(self.work).build(execution.claim)
        source=frame.data["original_material_not_history"][0]["excerpt_id"]
        def intent(text):return {"steps":[{"kind":"record_occurrence","value":{"event_id":"talk",
            "category":"npc_statement","description":text,"evidence":[{"kind":"source_excerpt","id":source}]}},
            {"kind":"update_world","elapsed_minutes":1,"evidence":[{"kind":"game_event","id":"talk"}]}],
            "disclosures":[{"text":text,"character_ids":["actor-a"],"source_event_ids":["talk"]}]}
        end={"content":json.dumps(draft_data("phase_cemetery_visit",source_ids=(source,)),ensure_ascii=False)}
        director_model=ScriptedDirectorModel([call("calculate_check",calculation("spend",{"kind":"magic_spend","points":2})),
            call("propose_settlement",intent("测试中待修改的披露。"),"stage-1"),end,
            call("propose_settlement",intent("测试中已修订的披露。"),"stage-2"),end])
        director=DirectorRunner(self.work,director_model,actions=DirectorActions(self.work))
        # Remote test SQL latency only; production defaults remain unchanged.
        director.ttl_seconds=900
        director.run(execution)
        reviewer_model=ScriptedDirectorModel([review_reply("revise",source=source),review_reply(source=source)])
        reviewer=SemanticReviewer(self.work,reviewer_model);reviewer.ttl_seconds=900
        with self.assertRaises(ReviewRejected):DirectorSettlement(self.work,reviewer=reviewer.bind(execution)).submit(execution)
        recreated=SemanticReviewer(self.work,reviewer_model);recreated.ttl_seconds=900
        with self.assertRaises(ReviewRejected):DirectorSettlement(self.work,reviewer=recreated.bind(execution)).submit(execution)
        self.assertEqual(reviewer_model.calls,1)
        with self.work() as work:
            self.assertEqual(work.sessions.get(room).state_version,2)
            self.assertEqual(work.states.get(room,"character","actor-a").payload["current"]["sheet"]["vitals"]["magic_points"],8)
        workflow=ReviewedDirector(self.work,director,recreated)
        first=workflow.run(execution);again=workflow.run(execution)
        self.assertEqual(first,again);self.assertEqual(first.status,"completed")
        self.assertEqual(reviewer_model.calls,2);self.assertEqual(director_model.calls,5)
        with self.work() as work:
            record=ReviewWork.model_validate(work.states.get(room,"director",review_work_id(execution.claim.turn_id)).payload)
            self.assertEqual((record.reserved_calls,len(record.results),len(record.applied_feedback_ids)),(2,2,1))
            self.assertEqual(work.sessions.get(room).state_version,3)
            self.assertEqual(work.states.get(room,"character","actor-a").payload["current"]["sheet"]["vitals"]["magic_points"],6)
            self.assertEqual(work.states.get(room,"world","current").payload["elapsed_minutes"],1)
            self.assertEqual(len(work.checks.for_turn(room,execution.claim.turn_id)),1)
            self.assertEqual(work.turns.get(room,execution.claim.turn_id).status,"completed")
