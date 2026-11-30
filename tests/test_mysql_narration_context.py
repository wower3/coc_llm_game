"""Real two-turn approved history projection; review/output are explicit doubles."""

import json
import os
import unittest
from uuid import uuid4

from src_test.domain.game.jobs import JobConflict
from src_test.domain.game.narration import NarrationHistoryQuery
from src_test.domain.game.storage import OutboxRecord
from src_test.service.harness.narration_context import NarrationContextManager
from src_test.service.job_service import JobExecution, JobService, job_id
from src_test.service.runtime_history import read_history, read_states
from src_test.service.settlement_service import SettlementService
from tests import test_mysql_director as storage_fixture
from tests.context_fixtures import begin_director
from tests.narration_fixtures import seed_narration
from tests.settlement_fixtures import TestReviewer, occurrence, proposal


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS")=="1", "explicit MySQL integration opt-in required")
class MySQLNarrationContextTests(unittest.TestCase):
    setUpClass=classmethod(storage_fixture.MySQLDirectorTests.setUpClass.__func__)
    cleanup_namespace=classmethod(storage_fixture.MySQLDirectorTests.cleanup_namespace.__func__)
    work=classmethod(storage_fixture.MySQLDirectorTests.work.__func__)

    def test_audience_scoped_history_survives_reconstruction_without_world_or_output_writes(self):
        prefix=uuid4().hex[:12]+"-"; room=prefix+"room-a"
        old=[{"text":text,"character_ids":audience,"source_event_ids":["current-private-event-id"]}
            for text,audience in (("先前只给甲的披露",["actor-a"]),("先前共同披露",["actor-a","actor-b"]))]
        _,player,_,execution,receipt=seed_narration(self.work,prefix=prefix,actual=True,disclosures=old,ttl=900)
        jobs=JobService(self.work)
        with self.work() as work:
            _,publication=jobs.finish_narration_in(work,execution.claim,approved_narration_id="test-only-no-real-review",
                approved_messages=(OutboxRecord(session_id=room,message_id="test-only-message",topic="test-only",
                    payload={"text":"explicit output fixture; no actual delivery"},audience=(player.user_id,)),))
            work.commit()
        sent=jobs.claim(room,publication.job_id,worker_id="test-only-no-transport",ttl_seconds=900)
        with self.work() as work:
            jobs.finish_in(work,sent,result_refs={"receipt_id":"test-only-no-transport"});work.commit()
        director=begin_director(self.work,player,room,ttl=900)
        with self.work() as work:
            turn=work.turns.get(room,director.turn_id)
        current=[{"text":text,"character_ids":audience,"source_event_ids":["second-private-event-id"]}
            for text,audience in (("甲当前批准内容",["actor-a"]),("乙当前批准内容",["actor-b"]),
                ("共同当前批准内容",["actor-a","actor-b"]))]
        plan=proposal(occurrence("second-private-event-id","event_open_conversation",
            evidence=[{"kind":"source_excerpt","id":"ex_arrival"}]),version=turn.command.expected_state_version,disclosures=current)
        receipt2=SettlementService(self.work,reviewer=TestReviewer()).settle(player,room,turn.turn_id,
            execution_id=turn.execution_id,expected_revision=turn.revision,proposal=plan)
        claim=jobs.claim(room,job_id(room,turn.turn_id,"narration"),worker_id="test-second-narrator",ttl_seconds=900)
        execution=JobExecution(jobs,claim)
        with self.work() as work:
            before=(read_states(work,room),read_history(work,room),work.outbox.pending(room))
        contexts=NarrationContextManager(self.work)
        frame=contexts.build(claim,character_ids=("actor-a","actor-b"))
        self.assertEqual([h["text"] for h in frame.data["approved_history_not_delivery_log"]],["先前共同披露"])
        self.assertEqual([h["text"] for h in frame.data["current_approved_disclosures"]],["共同当前批准内容"])
        a=contexts.build(claim,character_ids=("actor-a",))
        text=json.dumps(a.messages,ensure_ascii=False)
        self.assertIn("先前只给甲",text)
        for private in ("乙当前批准内容","test-private-event","test-private-npc","second-private-event-id",receipt2.review.reason):
            self.assertNotIn(private,text)
        recreated=NarrationContextManager(self.work)
        self.assertEqual(recreated.build(claim,character_ids=("actor-a","actor-b")),frame)
        execution.heartbeat(ttl_seconds=900)
        page=recreated.query(execution.claim,frame.binding,NarrationHistoryQuery())
        self.assertEqual([h.text for h in page.items],["先前共同披露"])
        with self.assertRaises(JobConflict):recreated.query(claim,frame.binding,NarrationHistoryQuery())
        with self.work() as work:
            after=(read_states(work,room),read_history(work,room),work.outbox.pending(room))
            self.assertEqual(work.sessions.get(room).state_version,receipt2.state_version)
        self.assertEqual(before,after)
        print({"narration_context":"two_actual_settlements_with_explicit_review_doubles",
            "private_audience_isolated":True,"context_reconstructed":True,"world_or_output_writes":0},flush=True)
