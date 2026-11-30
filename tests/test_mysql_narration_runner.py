"""Actual durable draft/review/output transactions; all model judgments are doubles."""

import os
import unittest
from uuid import uuid4

from src_test.domain.game.narration_work import NarrationWork
from src_test.service.harness.narration_context import NarrationContextManager
from src_test.service.harness.narration_runner import NarrationRunner, work_id
from src_test.service.harness.runtime_budget import policy_id
from src_test.service.job_service import JobExecution, JobService
from src_test.service.runtime_history import read_history, read_states
from tests import test_mysql_director as storage_fixture
from tests.director_fixtures import ScriptedDirectorModel
from tests.narration_fixtures import seed_narration
from tests.test_narration_runner import verdict


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS")=="1","explicit MySQL integration opt-in required")
class MySQLNarrationRunnerTests(unittest.TestCase):
    setUpClass=classmethod(storage_fixture.MySQLDirectorTests.setUpClass.__func__)
    cleanup_namespace=classmethod(storage_fixture.MySQLDirectorTests.cleanup_namespace.__func__)
    work=classmethod(storage_fixture.MySQLDirectorTests.work.__func__)

    def test_reviewed_output_survives_reconstruction_without_new_settlement_or_duplicate_outbox(self):
        prefix=uuid4().hex[:12]+"-";room=prefix+"room-a"
        _,player,_,execution,receipt=seed_narration(self.work,prefix=prefix,actual=True,ttl=900)
        frame=NarrationContextManager(self.work).build(execution.claim,character_ids=("actor-a",))
        ref=frame.data["current_approved_disclosures"][0]["ref"]
        approved=frame.data["current_approved_disclosures"][0]["text"]
        model=ScriptedDirectorModel([{"content":"explicit test draft needing revision"},{"content":approved}])
        reviewer=ScriptedDirectorModel([verdict(ref,"revise"),verdict(ref)])
        runner=NarrationRunner(self.work,model,reviewer,render_mode='model_rewrite');runner.ttl_seconds=900
        with self.work() as work:before=(read_states(work,room),read_history(work,room))
        # Simulate response loss just before the output transaction. All actual
        # model precharges and the full saved approval remain in MySQL.
        finish=runner._finish
        runner._finish=lambda *args:(_ for _ in ()).throw(RuntimeError("explicit test interruption before output commit"))
        with self.assertRaises(RuntimeError):runner.run(execution)
        self.assertEqual((model.calls,reviewer.calls),(2,2))
        # Explicit worker recovery for this storage test, not elapsed-time sleep.
        jobs=JobService(self.work);jobs.retry(execution.claim)
        with self.work() as work:
            job=work.jobs.get(room,execution.claim.job_id)
            from src_test.service.job_service import revised
            work.jobs.save(revised(job,available_at=work.jobs.now()),expected_revision=job.revision);work.commit()
        claim=jobs.claim(room,execution.claim.job_id,worker_id="reconstructed-narrator",ttl_seconds=900)
        execution=JobExecution(jobs,claim)
        no_more=ScriptedDirectorModel([]);no_review=ScriptedDirectorModel([])
        rebuilt=NarrationRunner(self.work,no_more,no_review,render_mode='model_rewrite');rebuilt.ttl_seconds=900
        result=rebuilt.run(execution);again=rebuilt.run(execution)
        self.assertEqual(result,again)
        self.assertEqual((result.status,result.fallback_groups),("completed",0))
        self.assertEqual((no_more.calls,no_review.calls),(0,0))
        with self.work() as work:
            self.assertEqual((read_states(work,room),read_history(work,room)),before)
            saved=NarrationWork.model_validate(work.states.get(room,"director",work_id(receipt.turn_id)).payload)
            self.assertEqual((saved.reserved_calls,saved.revisions,len(saved.message_ids)),(4,1,1))
            self.assertIsNotNone(work.states.get(room,"director",policy_id(receipt.turn_id)))
            message=work.outbox.get(room,result.message_ids[0])
            self.assertEqual((message.payload["text"],message.audience),(approved,(player.user_id,)))
            self.assertEqual(len(work.outbox.pending(room)),1)
            self.assertEqual(work.jobs.for_turn(room,receipt.turn_id,"publication").input_refs["message_0"],message.message_id)
        print({"narration_output_saved":1,"world_settlements_repeated":0,"cached_review_rebilled":False,
            "private_model_reservations":4,"actual_model_or_transport_used":False},flush=True)
