"""Real durable recovery in an exclusively owned random table namespace."""

from concurrent.futures import ThreadPoolExecutor
import os
import re
from threading import Barrier
import unittest
from uuid import uuid4

import pymysql

from src_test.config.settings import load_settings
from src_test.domain.game.checks import CheckRequest
from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.jobs import JobConflict
from src_test.domain.game.storage import GameEventRecord, OutboxRecord, RollbackOnlyError
from src_test.domain.game.turns import ConfirmationRecord, TurnConflict, TurnRecord
from src_test.infrastructure.database.migrations import ACCESS, CHECKS, INITIAL, RUNTIME_MIGRATIONS as MIGRATIONS, TURNS, MigrationRunner
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.service.check_service import CheckService
from src_test.service.job_service import JobService, job_id, revised
from src_test.service.room_state_service import RoomStateService
from src_test.service.session_service import SessionService
from src_test.service.turn_service import TurnService, command_hash
from tests.check_fixtures import SequenceRandom, seed_check_rooms
from tests.mysql_support import connection_attempts
from tests.test_mysql_turns import LostCommitResponse


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS") == "1", "explicit MySQL integration opt-in required")
class MySQLJobTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.factory = staticmethod(connection_attempts(mysql_connection_factory(load_settings().database)))
        cls.namespace = RuntimeNamespace("coc_test_" + uuid4().hex[:16] + "_")
        cls.names = tuple(cls.namespace.table(suffix) for suffix in
            (("schema_migrations",) + tuple(t.suffix for m in MIGRATIONS for t in m.tables)))
        connection = cls.factory()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) AS n FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN (" + ",".join(["%s"] * len(cls.names)) + ")", cls.names)
                if cursor.fetchone()["n"]:
                    raise RuntimeError("namespace collision; cleanup ownership not taken")
        finally:
            connection.close()
        cls.addClassCleanup(cls.cleanup_namespace)
        MigrationRunner(cls.factory, namespace=cls.namespace, migrations=(INITIAL, ACCESS, TURNS, CHECKS)).apply()
        # Persist actual B-006-shaped turns BEFORE the new job table exists.
        with cls.work() as work:
            _, player, _ = seed_check_rooms(work, prefix="upgrade-")
            for room, status, turn_id in (("upgrade-room-a", "processing", "upgrade-processing"),
                                           ("upgrade-room-b", "waiting_input", "upgrade-waiting")):
                command = PlayerCommand(command_id="legacy-command", expected_state_version=1, message="旧回合测试")
                turn = TurnRecord(session_id=room, turn_id=turn_id, user_id=player.user_id, character_id="actor-a",
                    command=command, request_hash=command_hash(player, "actor-a", command), status=status, revision=1,
                    execution_id="old-unleased-run" if status == "processing" else None,
                    pending_request_id="legacy-request" if status == "waiting_input" else None)
                work.turns.add(turn)
                work.turns.claim_slot(room, turn_id)
                if status == "waiting_input":
                    work.confirmations.add(ConfirmationRecord(session_id=room, turn_id=turn_id,
                        request_id="legacy-request", user_id=player.user_id, character_id="actor-a",
                        expected_state_version=1, public_prompt="继续吗？", expires_at=work.jobs.now() + 3600))
            work.commit()
        cls.runner = MigrationRunner(cls.factory, namespace=cls.namespace, migrations=MIGRATIONS)
        cls.added = cls.runner.apply()

    @classmethod
    def cleanup_namespace(cls):
        connection = cls.factory()
        try:
            for name in reversed(cls.names):
                if not re.fullmatch(r"coc_test_[a-f0-9]{16}_(schema_migrations|sessions|state_records|game_events|outbox|users|auth_sessions|room_members|character_controls|turns|room_turns|confirmations|checks|jobs)", name):
                    raise RuntimeError("refusing cleanup outside owned test namespace")
                if not name.startswith(cls.namespace.prefix):
                    raise RuntimeError("namespace ownership mismatch")
                with connection.cursor() as cursor:
                    cursor.execute("DROP TABLE IF EXISTS `" + name + "`")
            with connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) AS n FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN (" + ",".join(["%s"] * len(cls.names)) + ")", cls.names)
                if cursor.fetchone()["n"]:
                    raise RuntimeError("test cleanup incomplete")
                print("B009 owned namespace cleanup: 0 tables remain", flush=True)
        finally:
            connection.close()

    @classmethod
    def work(cls):
        return MySQLUnitOfWork(cls.factory, namespace=cls.namespace)

    def setUp(self):
        self.prefix = uuid4().hex[:12] + "-"
        self.room = self.prefix + "room-a"
        with self.work() as work:
            self.owner, self.player, self.other = seed_check_rooms(work, prefix=self.prefix)
            work.commit()
        self.turns, self.jobs = TurnService(self.work), JobService(self.work)
        self.view = self.turns.submit(self.player, self.room, "actor-a", PlayerCommand(
            command_id="command-1", expected_state_version=1, message="测试动作"))
        self.key = job_id(self.room, self.view.turn_id, "director")

    def claim(self, worker="worker-a"):
        return self.jobs.claim(self.room, self.key, worker_id=worker, ttl_seconds=3600)

    def expire(self, claim):
        # Explicit test-only expiry on a locked, owned row; no wall-clock sleep.
        with self.work() as work:
            work.sessions.lock(claim.session_id)
            current = work.jobs.get(claim.session_id, claim.job_id)
            work.jobs.save(revised(current, lease_until=work.jobs.now() - 1), expected_revision=current.revision)
            work.commit()

    def resolve(self, claim, request, *, random=None):
        run = self.jobs.context(claim).turn
        return CheckService(self.work, random_below=random or SequenceRandom()).resolve(self.room, run.turn_id,
            execution_id=run.execution_id, expected_revision=run.revision, request=request)

    def test_upgrade_and_real_concurrent_claim_then_expired_takeover(self):
        self.assertEqual(self.added, ("0005_durable_jobs",))
        self.assertEqual(self.runner.apply(), ())
        self.assertEqual(self.jobs.reconcile(), 2)
        with self.work() as work:
            self.assertEqual(work.turns.get("upgrade-room-a", "upgrade-processing").status, "ready")
            self.assertIsNone(work.turns.get("upgrade-room-a", "upgrade-processing").execution_id)
            waiting = work.turns.get("upgrade-room-b", "upgrade-waiting")
            self.assertEqual(waiting.pending_request_id, "legacy-request")
            self.assertEqual(work.jobs.for_turn("upgrade-room-b", "upgrade-waiting", "director").status, "waiting")
            self.assertEqual(work.states.get("upgrade-room-a", "character", "actor-a").payload["current"]["sheet"]["vitals"]["magic_points"], 8)
        barrier = Barrier(2)
        def attempt(worker):
            barrier.wait(timeout=10)
            return self.claim(worker)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [future.result(timeout=180) for future in (pool.submit(attempt, "one"), pool.submit(attempt, "two"))]
        self.assertEqual(sum(result is not None for result in results), 1)
        first = next(result for result in results if result is not None)
        first = self.jobs.heartbeat(first, ttl_seconds=3600, checkpoint_refs={"proposal_id": "proposal-1"})
        old = self.jobs.context(first).turn
        self.expire(first)
        with self.assertRaises(JobConflict):
            self.jobs.heartbeat(first)
        second = self.claim("takeover")
        self.assertNotEqual(first.lease_id, second.lease_id)
        self.assertEqual(second.checkpoint_refs, {"proposal_id": "proposal-1"})
        with self.work() as work:
            with self.assertRaises(TurnConflict):
                self.turns.for_settlement(work, self.room, old.turn_id,
                    execution_id=old.execution_id, expected_revision=old.revision)
            with self.assertRaises(RollbackOnlyError):
                work.commit()

    def test_lost_claim_response_recovers_saved_result_without_reroll(self):
        first = self.claim()
        request = CheckRequest(action_id="dice-1", plan={"kind": "dice", "expression": "1d6"}, hidden=True)
        result = self.resolve(first, request, random=SequenceRandom(4))
        self.expire(first)
        def lost_work():
            return MySQLUnitOfWork(lambda: LostCommitResponse(self.factory()), namespace=self.namespace)
        with self.assertRaisesRegex(RuntimeError, "lost-commit-response"):
            JobService(lost_work).claim(self.room, self.key, worker_id="lost-response", ttl_seconds=3600)
        saved = self.jobs.get(self.room, self.key)
        self.assertEqual(saved.status, "running")
        self.assertEqual(saved.attempts, 2)
        self.assertIsNone(self.claim("duplicate-claim"))
        self.expire(saved)
        recovered = self.claim("new-process")
        context = self.jobs.context(recovered)
        self.assertEqual(context.checks, (result,))
        self.assertEqual(self.resolve(recovered, request), result)

    def test_settlement_rollback_then_narration_and_publication_recover_once(self):
        first = self.claim()
        self.resolve(first, CheckRequest(action_id="mp-1", plan={"kind": "magic_spend", "points": 3}))
        run = self.jobs.context(first).turn
        event = GameEventRecord(session_id=self.room, event_id="existing", state_version=1,
            category="observation", payload={"test": True})
        with self.work() as work:
            work.events.append(event)
            work.commit()
        def settle(claim, *, fail=False):
            run = self.jobs.context(claim).turn
            with self.work() as work:
                guard = self.turns.for_settlement(work, self.room, run.turn_id,
                    execution_id=run.execution_id, expected_revision=run.revision)
                editor = RoomStateService.for_turn(work, self.player, self.room, "actor-a", expected_state_version=1)
                CheckService(self.work).apply_in(work, guard, editor)
                guard.complete()
                if fail:
                    with self.assertRaises(pymysql.IntegrityError):
                        work.events.append(event)
                    with self.assertRaises(RollbackOnlyError):
                        work.commit()
                else:
                    work.commit()
        settle(first, fail=True)
        with self.work() as work:
            self.assertEqual(work.turns.active(self.room).status, "processing")
            self.assertIsNone(work.jobs.for_turn(self.room, run.turn_id, "narration"))
            self.assertIsNone(work.checks.for_turn(self.room, run.turn_id)[0].applied_state_version)
        self.expire(first)
        second = self.claim("takeover")
        settle(second)
        next_turn = self.turns.submit(self.player, self.room, "actor-a", PlayerCommand(
            command_id="command-2", expected_state_version=2, message="下一步"))
        next_key = job_id(self.room, next_turn.turn_id, "director")
        self.assertIsNone(self.jobs.claim(self.room, next_key, worker_id="next-director"))
        self.assertNotIn(next_key, {j.job_id for j in self.jobs.due()})
        narration_id = job_id(self.room, run.turn_id, "narration")
        narration = self.jobs.claim(self.room, narration_id, worker_id="narrator", ttl_seconds=3600)
        self.jobs.retry(narration, delay_seconds=1)
        # Database roundtrips already take longer than the one-second backoff.
        resumed = self.jobs.claim(self.room, narration_id, worker_id="narrator-2", ttl_seconds=3600)
        if resumed is None:
            with self.work() as work:
                work.sessions.lock(self.room)
                queued = work.jobs.get(self.room, narration_id)
                work.jobs.save(revised(queued, available_at=work.jobs.now()), expected_revision=queued.revision)
                work.commit()
            resumed = self.jobs.claim(self.room, narration_id, worker_id="narrator-2", ttl_seconds=3600)
        context = self.jobs.context(resumed)
        self.assertIsNone(context.turn)
        self.assertEqual((context.checks, context.confirmations), ((), ()))
        message = OutboxRecord(session_id=self.room, message_id="message-1", topic="narration.ready",
            payload={"text": "test-only approved text"}, audience=(self.player.user_id,))
        with self.work() as work:
            self.jobs.finish_narration_in(work, resumed, approved_narration_id="narration-1", approved_messages=(message,))
            with self.assertRaises(pymysql.IntegrityError):
                work.outbox.append(message)
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        self.assertEqual(self.jobs.get(self.room, narration_id).status, "running")
        with self.work() as work:
            _, publication = self.jobs.finish_narration_in(work, resumed,
                approved_narration_id="narration-1", approved_messages=(message,))
            work.commit()
        publish = self.jobs.claim(self.room, publication.job_id, worker_id="publisher", ttl_seconds=3600)
        self.expire(publish)
        republish = self.jobs.claim(self.room, publication.job_id, worker_id="publisher-2", ttl_seconds=3600)
        self.assertEqual(republish.input_refs, publish.input_refs)
        with self.work() as work:
            with self.assertRaises(JobConflict):
                self.jobs.finish_in(work, publish, result_refs={})
        with self.work() as work:
            self.jobs.finish_in(work, republish, result_refs={"message_id": message.message_id})
            work.commit()
        self.assertIsNotNone(self.jobs.claim(self.room, next_key, worker_id="next-director"))
        with self.work() as work:
            card = work.states.get(self.room, "character", "actor-a").payload
            self.assertEqual((card["baseline"]["sheet"]["vitals"]["magic_points"], card["current"]["sheet"]["vitals"]["magic_points"]), (8, 5))
            self.assertEqual(work.states.get(self.prefix + "room-b", "character", "actor-a").payload["current"]["sheet"]["vitals"]["magic_points"], 8)
            self.assertEqual(len(work.outbox.pending(self.room)), 1)
            self.assertEqual(work.sessions.get(self.room).state_version, 2)
            self.assertEqual(work.turns.get(self.room, run.turn_id).status, "completed")

    def test_confirmation_expiry_is_not_consent_and_revocation_stops_takeover(self):
        claim = self.claim()
        run = self.jobs.context(claim).turn
        request = self.turns.request_confirmation(self.room, run.turn_id, execution_id=run.execution_id,
            expected_revision=run.revision, public_prompt="继续吗？")
        self.assertEqual(self.jobs.get(self.room, self.key).status, "waiting")
        # Owned-row fixture: force expiry of the persisted request, not app time.
        with self.work() as work:
            work.sessions.lock(self.room)
            with work._connection.cursor() as cursor:
                cursor.execute(self.namespace.render("UPDATE coc_confirmations SET expires_at=UNIX_TIMESTAMP()-1 "
                    "WHERE session_id=%s AND request_id=%s"), (self.room, request.request_id))
            work.commit()
        self.assertIn(self.key, {j.job_id for j in self.jobs.due()})
        resumed = self.claim("after-expiry")
        context = self.jobs.context(resumed)
        self.assertIsNone(context.confirmations[0].decision)
        self.assertEqual(context.job.checkpoint_refs["expired_request_id"], request.request_id)
        SessionService(self.work).remove_member(self.owner, self.room, self.player.user_id)
        self.expire(resumed)
        self.assertIsNone(self.claim("revoked"))
        failed = self.jobs.get(self.room, self.key)
        self.assertEqual((failed.status, failed.error_code), ("failed", "actor_unavailable"))


if __name__ == "__main__":
    unittest.main()
