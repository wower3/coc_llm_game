"""Fault boundaries with deterministic models; actual process exits are opt-in SQL tests."""

from copy import deepcopy
import json
import unittest

from pydantic import ValidationError

from src_test.domain.game.access import AccessDenied
from src_test.domain.game.jobs import JobConflict
from src_test.domain.game.checks import CheckRequest
from src_test.domain.game.turns import TurnConflict
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.service.game_service import GameService
from src_test.service.check_service import CheckService
from src_test.service.harness.director_runner import work_id as director_id
from src_test.service.harness.narration_runner import work_id as narration_id
from src_test.service.harness.semantic_reviewer import review_work_id
from src_test.service.job_service import JobExecution, JobService, job_id, revised
from src_test.service.session_service import SessionService
from tests.fakes_runtime import MemoryDatabase
from tests.mysql_recovery_support import RecoveryWork
from tests.recovery_fixtures import CheckpointExit, recovery_harness
from tests.recovery_process import ChildRequest
from tests.settlement_fixtures import seed_settlement_rooms


class RecoveryProtocolTests(unittest.TestCase):
    def setUp(self):
        from src_test.domain.game.contracts import PlayerCommand
        self.db = MemoryDatabase()
        with self.db.work() as work:
            self.owner, self.player, self.other = seed_settlement_rooms(work, actual=True)
            work.commit()
        self.game, self.jobs = GameService(self.db.work), JobService(self.db.work)
        self.turn = self.game.submit(self.player,"room-a","actor-a",PlayerCommand(
            command_id="recovery",expected_state_version=2,message="恢复协议验证。"))

    def execution(self, kind="director"):
        claim = self.jobs.claim("room-a",job_id("room-a",self.turn.turn_id,kind),worker_id="offline-recovery",ttl_seconds=900)
        self.assertIsNotNone(claim)
        return JobExecution(self.jobs,claim)

    def expire(self, execution):
        claim = self.jobs.get("room-a",execution.claim.job_id)
        with self.db.work() as work:
            work.sessions.lock("room-a")
            work.jobs.save(revised(claim,lease_until=work.jobs.now()-1),expected_revision=claim.revision)
            work.commit()

    def saved(self, key):
        return self.db.data["states"][("room-a","director",key)].payload

    def test_review_reservation_crash_keeps_proposal_private_and_requires_fresh_review(self):
        execution = self.execution()
        harness, models, random = recovery_harness(self.db.work,"crash_review",database=self.db)
        before = deepcopy(self.db.data["events"])
        with self.assertRaises(CheckpointExit) as error:
            harness.reviewed_director.run(execution)
        self.assertEqual(error.exception.code,71)
        self.assertEqual([m.calls for m in models],[3,1,0,0])
        self.assertEqual(random.calls,2)
        self.assertEqual(self.db.data["events"],before)
        self.assertEqual(self.db.data["sessions"]["room-a"].state_version,2)
        self.assertEqual(self.saved(director_id(self.turn.turn_id))["status"],"draft_ready")
        self.assertEqual(self.saved(review_work_id(self.turn.turn_id))["reserved_calls"],1)
        self.assertTrue(all(c.applied_state_version is None for c in self.db.data["checks"].values()))
        self.expire(execution)
        rebuilt, again, no_roll = recovery_harness(self.db.work,"finish_director",database=self.db)
        result = rebuilt.reviewed_director.run(self.execution())
        self.assertEqual(result.status,"completed")
        self.assertEqual([m.calls for m in again],[0,1,0,0])
        self.assertEqual(no_roll.calls,0)
        self.assertEqual(self.saved(review_work_id(self.turn.turn_id))["reserved_calls"],2)
        self.assertEqual(self.saved(director_id(self.turn.turn_id))["reserved_calls"],3)
        vitals = self.db.data["states"][("room-a","character","actor-a")].payload["current"]["sheet"]["vitals"]
        self.assertEqual(vitals["sanity"],49)
        with self.assertRaises(JobConflict):
            self.jobs.heartbeat(execution.claim)

    def settle(self):
        harness, _, _ = recovery_harness(self.db.work,"normal",database=self.db)
        result = harness.reviewed_director.run(self.execution())
        self.assertEqual(result.status,"completed")
        return result

    def test_output_approval_crash_recovers_without_regeneration_or_resource_reapply(self):
        self.settle()
        before = deepcopy(self.db.data["events"])
        execution = self.execution("narration")
        harness, models, _ = recovery_harness(self.db.work,"crash_output",database=self.db)
        with self.assertRaises(CheckpointExit) as error:
            harness.narrator.run(execution)
        self.assertEqual(error.exception.code,73)
        self.assertEqual([m.calls for m in models],[0,0,1,1])
        self.assertFalse(self.db.data["outbox"])
        self.assertEqual(self.saved(narration_id(self.turn.turn_id))["groups"][0]["status"],"approved")
        self.expire(execution)
        SessionService(self.db.work).assign_character(self.owner,"room-a","actor-a",self.other.user_id)
        resumed, no_more, _ = recovery_harness(self.db.work,"finish_output",database=self.db)
        claim = self.execution("narration")
        first = resumed.narrator.run(claim)
        self.assertEqual(first,resumed.narrator.run(claim))
        self.assertEqual([m.calls for m in no_more],[0,0,0,0])
        self.assertEqual(self.saved(narration_id(self.turn.turn_id))["reserved_calls"],2)
        self.assertEqual(self.db.data["events"],before)
        messages = list(self.db.data["outbox"].values())
        self.assertEqual(len(messages),1)
        self.assertEqual(messages[0].audience,(self.other.user_id,))
        with self.assertRaises(AccessDenied):
            self.game.get(self.player,"room-a",self.turn.turn_id)
        self.assertEqual(self.jobs.get("room-a",job_id("room-a",self.turn.turn_id,"publication")).status,"queued")

    def test_completed_director_replay_uses_receipt_and_zero_model_calls(self):
        first = self.settle()
        saved = deepcopy(self.db.data)
        harness, models, random = recovery_harness(self.db.work,"finish_director",database=self.db)
        completed = self.jobs.get("room-a",job_id("room-a",self.turn.turn_id,"director"))
        replay = harness.reviewed_director.run(JobExecution(self.jobs,completed))
        self.assertEqual(first,replay)
        self.assertEqual([m.calls for m in models],[0,0,0,0])
        self.assertEqual(random.calls,0)
        self.assertEqual(saved,self.db.data)

    def test_process_input_rejects_production_namespace_unknown_mode_and_extra_data(self):
        body = {"namespace":"coc_test_"+"a"*16+"_","room":"test-room","turn":"test-turn","mode":"finish_director"}
        for patch in ({"namespace":"coc_"},{"mode":"arbitrary_sql"},{"sql":"DROP TABLE something"}):
            with self.assertRaises(ValidationError):
                ChildRequest.model_validate({**body,**patch})
        with self.assertRaises(ValueError):
            RecoveryWork(lambda:None,namespace=RuntimeNamespace(),target_room="room",fault="lose_settlement_reply")

    def test_child_without_explicit_opt_in_does_not_load_database_settings(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        from tests import recovery_process
        with (patch.dict("os.environ",{},clear=True), patch.object(recovery_process,"load_settings") as settings,
                redirect_stdout(StringIO()) as output):
            self.assertEqual(recovery_process.main(),2)
        settings.assert_not_called()
        self.assertEqual(json.loads(output.getvalue()),{"error":"explicit_test_opt_in_required"})

    def test_old_execution_cannot_write_while_new_execution_is_still_running(self):
        old = self.execution()
        self.expire(old)
        current = self.execution()
        self.assertNotEqual(current.claim.lease_id,old.claim.lease_id)
        revision = self.jobs.context(current.claim).turn.revision
        with self.assertRaises(TurnConflict):
            CheckService(self.db.work).resolve("room-a",self.turn.turn_id,execution_id=old.claim.lease_id,
                expected_revision=revision,request=CheckRequest(action_id="late-old-result",plan={"kind":"dice","expression":"1d6"}))
        self.assertFalse(self.db.data["checks"])
        self.assertEqual(self.jobs.get("room-a",current.claim.job_id).status,"running")
        self.assertEqual(self.db.data["sessions"]["room-a"].state_version,2)
