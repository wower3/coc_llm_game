from copy import deepcopy
import unittest

from src_test.domain.game.access import AccessDenied
from src_test.domain.game.checks import CheckRequest
from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.jobs import JobConflict
from src_test.domain.game.storage import OutboxRecord, RollbackOnlyError
from src_test.domain.game.turns import ConfirmationReply, TurnConflict
from src_test.service.check_service import CheckService
from src_test.service.job_service import DurableExecutor, JobService, job_id
from src_test.service.room_state_service import RoomStateService
from src_test.service.session_service import SessionService
from src_test.service.turn_service import TurnService
from tests.check_fixtures import SequenceRandom, seed_check_rooms
from tests.fakes_runtime import MemoryDatabase


class JobServiceTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        self.now = 1000000
        self.db.clock = lambda: self.now
        with self.db.work() as work:
            self.owner, self.player, self.other = seed_check_rooms(work)
            work.commit()
        self.jobs = JobService(self.db.work)
        self.turns = TurnService(self.db.work, clock=lambda: self.now)
        self.view = self.turns.submit(self.player, "room-a", "actor-a", PlayerCommand(
            command_id="command-1", expected_state_version=1, message="调查"))
        self.key = job_id("room-a", self.view.turn_id, "director")

    def claim(self, worker="worker-a", ttl=10):
        return self.jobs.claim("room-a", self.key, worker_id=worker, ttl_seconds=ttl)

    def context(self, claim):
        return self.jobs.context(claim)

    def settle(self, claim):
        run = self.context(claim).turn
        with self.db.work() as work:
            guard = self.turns.for_settlement(work, "room-a", run.turn_id,
                execution_id=run.execution_id, expected_revision=run.revision)
            editor = RoomStateService.for_turn(work, self.player, "room-a", "actor-a", expected_state_version=1)
            CheckService(self.db.work).apply_in(work, guard, editor)
            result = guard.complete()
            work.commit()
        return result

    def test_submit_job_is_atomic_and_duplicate_does_not_add_another(self):
        duplicate = self.turns.submit(self.player, "room-a", "actor-a", PlayerCommand(
            command_id="command-1", expected_state_version=1, message="调查"))
        self.assertEqual(duplicate, self.view)
        self.assertEqual(len(self.db.data["jobs"]), 1)
        original = self.db.work
        def broken_work():
            work = original()
            enter = work.__class__.__enter__
            class Broken(type(work)):
                def __enter__(inner):
                    enter(inner)
                    def fail(*args):
                        raise RuntimeError("test-job-write")
                    inner.jobs.add = fail
                    return inner
            return Broken(self.db)
        with self.assertRaises(RuntimeError):
            TurnService(broken_work).submit(self.player, "room-b", "actor-a", PlayerCommand(
                command_id="other", expected_state_version=1, message="观察"))
        self.assertIsNone(self.db.data["slots"].get("room-b"))

    def test_live_claim_is_exclusive_and_expiry_changes_execution_fence(self):
        first = self.claim()
        old = self.context(first).turn
        self.assertIsNone(self.claim("worker-b"))
        self.now += 10
        with self.assertRaises(JobConflict):
            self.jobs.heartbeat(first)
        with self.db.work() as work, self.assertRaises(TurnConflict):
            self.turns.for_settlement(work, "room-a", old.turn_id,
                execution_id=old.execution_id, expected_revision=old.revision)
        newer = JobService(self.db.work).claim("room-a", self.key, worker_id="worker-b")
        self.assertNotEqual(first.lease_id, newer.lease_id)
        self.assertEqual(newer.attempts, 2)
        self.assertGreater(self.context(newer).turn.revision, old.revision)
        with self.assertRaises(JobConflict):
            self.jobs.retry(first)

    def test_checkpoint_and_heartbeat_survive_restart_and_require_latest_revision(self):
        first = self.claim()
        saved = self.jobs.heartbeat(first, ttl_seconds=30, checkpoint_refs={"proposal_id": "proposal-1"})
        with self.assertRaises(JobConflict):
            self.jobs.heartbeat(first)
        self.now = saved.lease_until
        recovered = self.claim("new-process")
        self.assertEqual(recovered.checkpoint_refs, {"proposal_id": "proposal-1"})

    def test_lease_expiry_during_calculation_or_settlement_rolls_back_writes(self):
        claim = self.claim()
        run = self.context(claim).turn
        def slow_random(maximum):
            self.now = claim.lease_until
            return 4
        with self.assertRaises(TurnConflict):
            CheckService(self.db.work, random_below=slow_random).resolve("room-a", run.turn_id,
                execution_id=run.execution_id, expected_revision=run.revision,
                request=CheckRequest(action_id="dice-1", plan={"kind": "dice", "expression": "1d6"}))
        self.assertFalse(self.db.data["checks"])
        claim = self.claim("new-worker")
        run = self.context(claim).turn
        before = deepcopy(self.db.data)
        with self.db.work() as work:
            guard = self.turns.for_settlement(work, "room-a", run.turn_id,
                execution_id=run.execution_id, expected_revision=run.revision)
            work.states.put("room-a", "world", "uncommitted", {"test": True})
            self.now = claim.lease_until
            with self.assertRaises(TurnConflict):
                guard.complete()
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        self.assertEqual(before, self.db.data)

    def test_saved_check_and_confirmation_are_restored_without_another_roll(self):
        first = self.claim()
        run = self.context(first).turn
        request = CheckRequest(action_id="action-1", plan={"kind": "dice", "expression": "1d6"}, hidden=True)
        result = CheckService(self.db.work, random_below=SequenceRandom(4)).resolve("room-a", run.turn_id,
            execution_id=run.execution_id, expected_revision=run.revision, request=request)
        self.now = first.lease_until
        resumed = self.claim("new-worker")
        context = self.context(resumed)
        self.assertEqual(context.checks, (result,))
        same = CheckService(self.db.work, random_below=SequenceRandom()).resolve("room-a", run.turn_id,
            execution_id=context.turn.execution_id, expected_revision=context.turn.revision, request=request)
        self.assertEqual(result, same)
        with self.assertRaises(TurnConflict):
            CheckService(self.db.work, random_below=SequenceRandom()).resolve("room-a", run.turn_id,
                execution_id=run.execution_id, expected_revision=run.revision,
                request=CheckRequest(action_id="new-action", plan={"kind": "dice", "expression": "1d6"}))

    def test_wait_has_no_lease_and_answer_requeues_atomically(self):
        first = self.claim()
        run = self.context(first).turn
        request = self.turns.request_confirmation("room-a", run.turn_id, execution_id=run.execution_id,
            expected_revision=run.revision, public_prompt="继续吗？", private_payload={"secret": "gm-only"})
        self.assertEqual(self.jobs.get("room-a", self.key).status, "waiting")
        self.assertFalse(self.jobs.due())
        self.turns.respond(self.player, "room-a", run.turn_id, ConfirmationReply(request_id=request.request_id,
            expected_state_version=1, decision="cancel"))
        resumed = self.claim()
        self.assertEqual(resumed.attempts, 1)
        self.assertEqual(self.context(resumed).confirmations[0].decision, "cancel")
        with self.assertRaises(JobConflict):
            self.jobs.context(first)

    def test_expired_wait_resumes_with_expiry_reference_and_no_fabricated_consent(self):
        first = self.claim()
        run = self.context(first).turn
        request = self.turns.request_confirmation("room-a", run.turn_id, execution_id=run.execution_id,
            expected_revision=run.revision, public_prompt="继续吗？", ttl_seconds=5)
        self.now = request.expires_at
        self.assertEqual(len(self.jobs.due()), 1)
        resumed = self.claim()
        self.assertEqual(resumed.checkpoint_refs["expired_request_id"], request.request_id)
        context = self.context(resumed)
        self.assertIsNone(context.confirmations[0].decision)
        self.assertIsNone(context.turn.pending_request_id)

    def test_retry_is_delayed_and_bounded_without_releasing_room_or_changing_facts(self):
        before = deepcopy(self.db.data["states"])
        for attempt in range(3):
            claim = self.claim()
            result = self.jobs.retry(claim, delay_seconds=5)
            self.assertIsNone(self.claim())
            self.now += 5
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error_code, "retry_exhausted")
        self.assertFalse(self.jobs.due())
        self.assertEqual(self.db.data["states"], before)
        self.assertEqual(self.db.data["slots"]["room-a"], self.view.turn_id)

    def test_last_expired_attempt_is_fenced_and_stops(self):
        for attempt in range(3):
            claim = self.claim()
            self.now = claim.lease_until
        self.assertIsNone(self.claim())
        self.assertEqual(self.jobs.get("room-a", self.key).status, "failed")
        self.assertEqual(self.db.data["turns"][("room-a", self.view.turn_id)].status, "ready")

    def test_revoked_actor_and_changed_state_stop_recovery(self):
        first = self.claim()
        SessionService(self.db.work).remove_member(self.owner, "room-a", self.player.user_id)
        self.now = first.lease_until
        self.assertIsNone(self.claim())
        self.assertEqual(self.jobs.get("room-a", self.key).error_code, "actor_unavailable")
        self.turns.abandon("room-a", self.view.turn_id,
            expected_revision=self.db.data["turns"][("room-a", self.view.turn_id)].revision)
        self.assertEqual(self.jobs.get("room-a", self.key).status, "cancelled")

    def test_version_drift_blocks_claim(self):
        with self.db.work() as work:
            work.sessions.advance_version("room-a", 1)
            work.commit()
        self.assertIsNone(self.claim())
        self.assertEqual(self.jobs.get("room-a", self.key).error_code, "state_conflict")

    def test_settlement_narration_is_atomic_and_cannot_finish_director_separately(self):
        claim = self.claim()
        with self.db.work() as work:
            with self.assertRaises(JobConflict):
                self.jobs.finish_in(work, claim, result_refs={})
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        before = deepcopy(self.db.data)
        run = self.context(claim).turn
        with self.db.work() as work:
            guard = self.turns.for_settlement(work, "room-a", run.turn_id,
                execution_id=run.execution_id, expected_revision=run.revision)
            guard.complete()
        self.assertEqual(before, self.db.data)
        self.settle(claim)
        narration = self.jobs.get("room-a", job_id("room-a", run.turn_id, "narration"))
        self.assertEqual(narration.status, "queued")
        self.assertEqual(self.jobs.get("room-a", self.key).status, "succeeded")

    def test_post_settlement_retry_does_not_change_resources_or_expose_private_context(self):
        claim = self.claim()
        run = self.context(claim).turn
        CheckService(self.db.work).resolve("room-a", run.turn_id, execution_id=run.execution_id,
            expected_revision=run.revision, request=CheckRequest(action_id="mp-1", plan={"kind": "magic_spend", "points": 3}))
        self.settle(claim)
        before = deepcopy(self.db.data["states"])
        narration_id = job_id("room-a", run.turn_id, "narration")
        narration = self.jobs.claim("room-a", narration_id, worker_id="narrator")
        context = self.jobs.context(narration)
        self.assertIsNone(context.turn)
        self.assertEqual(context.checks, ())
        self.assertEqual(context.confirmations, ())
        self.jobs.retry(narration)
        self.now += 1
        resumed = self.jobs.claim("room-a", narration_id, worker_id="narrator-2")
        with self.db.work() as work:
            _, publication = self.jobs.finish_narration_in(work, resumed, approved_narration_id="narration-1",
                approved_messages=(OutboxRecord(session_id="room-a", message_id="message-1", topic="narration.ready",
                    payload={"text": "test-only approved text"}, audience=(self.player.user_id,)),))
            work.commit()
        self.assertEqual(publication.kind, "publication")
        self.assertEqual(self.db.data["states"], before)

    def test_publication_rejects_cross_room_or_missing_messages_and_poisoning_rolls_back_finish(self):
        self.settle(self.claim())
        key = job_id("room-a", self.view.turn_id, "narration")
        narration = self.jobs.claim("room-a", key, worker_id="narrator")
        with self.db.work() as work:
            with self.assertRaises(JobConflict):
                self.jobs.finish_narration_in(work, narration, approved_narration_id="narration-1",
                    approved_messages=(OutboxRecord(session_id="room-b", message_id="foreign", topic="test", payload={}, audience=()),))
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        self.assertEqual(self.jobs.get("room-a", key).status, "running")
        self.assertNotIn(("room-b", "foreign"), self.db.data["outbox"])

    def test_next_director_waits_for_prior_publication_and_failed_job_needs_explicit_retry(self):
        first = self.claim()
        self.settle(first)
        next_turn = self.turns.submit(self.player, "room-a", "actor-a", PlayerCommand(
            command_id="command-2", expected_state_version=1, message="下一步"))
        next_key = job_id("room-a", next_turn.turn_id, "director")
        self.assertIsNone(self.jobs.claim("room-a", next_key, worker_id="director"))
        self.assertNotIn(next_key, {j.job_id for j in self.jobs.due()})
        narration_key = job_id("room-a", self.view.turn_id, "narration")
        for _ in range(3):
            n = self.jobs.claim("room-a", narration_key, worker_id="narrator")
            failed = self.jobs.retry(n)
            self.now += 1
        self.assertIsNone(self.jobs.claim("room-a", next_key, worker_id="director"))
        retried = self.jobs.requeue_failed("room-a", narration_key, expected_revision=failed.revision)
        self.assertEqual(retried.attempts, 0)
        with self.assertRaises(JobConflict):
            self.jobs.requeue_failed("room-a", narration_key, expected_revision=failed.revision)
        n = self.jobs.claim("room-a", narration_key, worker_id="narrator")
        with self.db.work() as work:
            _, publication = self.jobs.finish_narration_in(work, n, approved_narration_id="approved-1",
                approved_messages=(OutboxRecord(session_id="room-a", message_id="message-1", topic="test", payload={}, audience=()),))
            work.commit()
        self.assertIsNone(self.jobs.claim("room-a", next_key, worker_id="director"))
        p = self.jobs.claim("room-a", publication.job_id, worker_id="publisher")
        with self.db.work() as work:
            self.jobs.finish_in(work, p, result_refs={"message_id": "message-1"})
            work.commit()
        self.assertIsNotNone(self.jobs.claim("room-a", next_key, worker_id="director"))

    def test_executor_releases_transactions_before_handler_and_redacts_failure(self):
        def fail(execution, context):
            self.assertEqual(self.db.active_works, 0)
            execution.heartbeat(checkpoint_refs={"proposal_id": "proposal-1"})
            raise RuntimeError("secret-model-context")
        executor = DurableExecutor(self.jobs, worker_id="worker", handlers={"director": fail})
        self.assertTrue(executor.run_once())
        saved = self.jobs.get("room-a", self.key)
        self.assertEqual(saved.status, "queued")
        self.assertNotIn("secret-model-context", saved.model_dump_json())
        executor.close()
        self.now += 1
        self.assertFalse(executor.run_once())
        self.assertEqual(saved, self.jobs.get("room-a", self.key))

    def test_executor_wait_transition_survives_restart(self):
        def wait(execution, context):
            run = context.turn
            self.turns.request_confirmation(run.session_id, run.turn_id, execution_id=run.execution_id,
                expected_revision=run.revision, public_prompt="继续吗？")
        self.assertTrue(DurableExecutor(self.jobs, worker_id="worker", handlers={"director": wait}).run_once())
        restarted = DurableExecutor(JobService(self.db.work), worker_id="new-worker", handlers={"director": wait})
        self.assertFalse(restarted.run_once())
        self.assertEqual(self.jobs.get("room-a", self.key).status, "waiting")

    def test_upgrade_reconciles_untracked_processing_and_preserves_waiting(self):
        first = self.claim()
        old = self.context(first).turn
        del self.db.data["jobs"][("room-a", self.key)]  # B-006 persisted turn before migration.
        self.assertEqual(JobService(self.db.work).reconcile(), 1)
        ready = self.db.data["turns"][("room-a", old.turn_id)]
        self.assertEqual(ready.status, "ready")
        self.assertIsNone(ready.execution_id)
        self.assertGreater(ready.revision, old.revision)
        new = self.claim()
        run = self.context(new).turn
        request = self.turns.request_confirmation("room-a", run.turn_id, execution_id=run.execution_id,
            expected_revision=run.revision, public_prompt="继续吗？")
        del self.db.data["jobs"][("room-a", self.key)]
        self.jobs.reconcile()
        self.assertEqual(self.jobs.get("room-a", self.key).status, "waiting")
        self.assertEqual(self.db.data["turns"][("room-a", run.turn_id)].pending_request_id, request.request_id)

    def test_room_b_claim_is_independent_and_cross_room_job_cannot_be_claimed(self):
        self.claim()
        with self.assertRaises(JobConflict):
            self.jobs.claim("room-b", self.key, worker_id="worker")
        view = self.turns.submit(self.player, "room-b", "actor-a", PlayerCommand(
            command_id="command-1", expected_state_version=1, message="调查"))
        other = self.jobs.claim("room-b", job_id("room-b", view.turn_id, "director"), worker_id="worker")
        self.assertEqual(other.status, "running")


if __name__ == "__main__":
    unittest.main()
