"""Real confirmation/resume, saved rule result and reviewed atomic settlement."""

import json
import os
import unittest
from uuid import uuid4

from src_test.service.harness.context_manager import ContextManager
from src_test.service.harness.director_actions import DirectorActions
from src_test.service.harness.director_runner import DirectorRunner
from src_test.service.harness.director_settlement import DirectorSettlement
from src_test.service.job_service import JobExecution, JobService
from src_test.service.turn_service import TurnService
from src_test.domain.game.turns import ConfirmationReply
from tests import test_mysql_director as storage_fixture
from tests.context_fixtures import begin_director
from tests.director_fixtures import ScriptedDirectorModel, draft_data
from tests.settlement_fixtures import TestReviewer, seed_settlement_rooms
from tests.test_director_actions import call, calculation


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS")=="1","explicit MySQL integration opt-in required")
class MySQLDirectorActionsTests(unittest.TestCase):
    # Reuse only lifecycle helpers, without inheriting or rerunning C-002 tests.
    setUpClass=classmethod(storage_fixture.MySQLDirectorTests.setUpClass.__func__)
    cleanup_namespace=classmethod(storage_fixture.MySQLDirectorTests.cleanup_namespace.__func__)
    work=classmethod(storage_fixture.MySQLDirectorTests.work.__func__)

    def test_confirm_resume_candidate_and_settlement_reuse(self):
        room=uuid4().hex[:12]+"-room-a";prefix=room[:-6]
        with self.work() as work:
            _,player,_=seed_settlement_rooms(work,prefix=prefix,actual=True)
            work.commit()
        jobs=JobService(self.work)
        execution=JobExecution(jobs,begin_director(self.work,player,room,ttl=900))
        args=calculation("spend",{"kind":"magic_spend","points":2})
        first=ScriptedDirectorModel([call("request_check_confirmation",args)])
        result=DirectorRunner(self.work,first,actions=DirectorActions(self.work)).run(execution)
        self.assertEqual(result.status,"waiting_input")
        with self.work() as work:
            turn=work.turns.get(room,result.turn_id)
            request=work.confirmations.get(room,turn.pending_request_id)
            self.assertFalse(work.checks.for_turn(room,turn.turn_id))
            self.assertEqual(work.sessions.get(room).state_version,2)
        TurnService(self.work).respond(player,room,turn.turn_id,
            ConfirmationReply(request_id=request.request_id,expected_state_version=2,decision="confirm"))
        execution=JobExecution(jobs,jobs.claim(room,execution.claim.job_id,worker_id="c003-resume",ttl_seconds=900))
        frame=ContextManager(self.work).build(execution.claim)
        excerpt=frame.data["original_material_not_history"][0]["excerpt_id"]
        intent={"steps":[{"kind":"record_occurrence","value":{"event_id":"action",
            "category":"observation","description":"明确测试替身的协议记录，不代表新增剧本确认。",
            "evidence":[{"kind":"source_excerpt","id":excerpt}]}},
            {"kind":"update_world","elapsed_minutes":1,"evidence":[{"kind":"game_event","id":"action"}]}]}
        duplicate={"tool_calls":[call("calculate_check",args,"calc-a")["tool_calls"][0],
            call("calculate_check",args,"calc-b")["tool_calls"][0]]}
        model=ScriptedDirectorModel([duplicate,call("propose_settlement",intent,"stage-a"),
            {"content":json.dumps(draft_data("phase_cemetery_visit",source_ids=(excerpt,)),ensure_ascii=False)}])
        candidate=DirectorRunner(self.work,model,actions=DirectorActions(self.work)).run(execution)
        self.assertEqual((candidate.status,candidate.reserved_calls),("draft_ready",4))
        with self.work() as work:
            self.assertEqual(len(work.checks.for_turn(room,turn.turn_id)),1)
            self.assertEqual(work.states.get(room,"character","actor-a").payload["current"]["sheet"]["vitals"]["magic_points"],8)
            self.assertEqual(work.sessions.get(room).state_version,2)
        execution.heartbeat(ttl_seconds=900)
        reviewer=TestReviewer()
        submit=DirectorSettlement(self.work,reviewer=reviewer)
        saved=submit.submit(execution)
        self.assertEqual(saved,DirectorSettlement(self.work,reviewer=reviewer).submit(execution))
        self.assertEqual(reviewer.calls,1)
        with self.work() as work:
            self.assertEqual(work.sessions.get(room).state_version,3)
            self.assertEqual(work.states.get(room,"character","actor-a").payload["current"]["sheet"]["vitals"]["magic_points"],6)
            self.assertEqual(work.states.get(room,"world","current").payload["elapsed_minutes"],1)
            self.assertEqual(work.states.get(room,"progress","current").payload["confirmed_phase_id"],"phase_cemetery_visit")
            self.assertEqual(work.turns.get(room,turn.turn_id).status,"completed")
            self.assertEqual(work.checks.for_turn(room,turn.turn_id)[0].applied_state_version,3)
