"""Real coordination checks in an exclusively owned table namespace."""

from concurrent.futures import ThreadPoolExecutor
import os
import re
from threading import Barrier
import unittest
from uuid import uuid4

import pymysql

from src_test.config.settings import load_settings
from src_test.domain.game.access import AccessDenied
from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.storage import GameEventRecord, RollbackOnlyError, SessionRecord
from src_test.domain.game.turns import ConfirmationReply, RoomBusy, TurnConflict
from src_test.infrastructure.database.migrations import ACCESS, INITIAL, RUNTIME_MIGRATIONS as MIGRATIONS, MigrationRunner
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.service.turn_service import TurnService
from tests.mysql_support import connection_attempts
from tests.turn_fixtures import seed_turn_rooms


class LostCommitResponse:
    """Real server commit, then an application-visible lost response simulation."""
    def __init__(self, connection):
        self.connection = connection

    def __getattr__(self, key):
        return getattr(self.connection, key)

    def commit(self):
        self.connection.commit()
        raise RuntimeError("test-only-lost-commit-response")


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS") == "1", "explicit MySQL integration opt-in required")
class MySQLTurnTests(unittest.TestCase):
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
                    raise RuntimeError("namespace collision; no cleanup ownership taken")
        finally:
            connection.close()
        cls.addClassCleanup(cls.cleanup_namespace)
        MigrationRunner(cls.factory, namespace=cls.namespace, migrations=(INITIAL, ACCESS)).apply()
        with cls.work() as work:
            work.sessions.add(SessionRecord(session_id="pre-upgrade", scenario_id="turn_test",
                scenario_version="test-only", rules_version="test-only"))
            work.states.put("pre-upgrade", "world", "retained", {"value": "keep"})
            work.commit()
        cls.runner = MigrationRunner(cls.factory, namespace=cls.namespace, migrations=MIGRATIONS)
        cls.added = cls.runner.apply()

    @classmethod
    def work(cls):
        return MySQLUnitOfWork(cls.factory, namespace=cls.namespace)

    @classmethod
    def cleanup_namespace(cls):
        connection = cls.factory()
        try:
            for name in reversed(cls.names):
                if not re.fullmatch(r"coc_test_[a-f0-9]{16}_(schema_migrations|sessions|state_records|game_events|outbox|users|auth_sessions|room_members|character_controls|turns|room_turns|confirmations|checks|jobs)", name):
                    raise RuntimeError("refusing cleanup outside owned namespace")
                if not name.startswith(cls.namespace.prefix):
                    raise RuntimeError("namespace ownership mismatch")
                with connection.cursor() as cursor:
                    cursor.execute("DROP TABLE IF EXISTS `" + name + "`")
            with connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) AS n FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN (" + ",".join(["%s"] * len(cls.names)) + ")", cls.names)
                if cursor.fetchone()["n"]:
                    raise RuntimeError("test cleanup incomplete")
        finally:
            connection.close()

    def setUp(self):
        self.prefix = uuid4().hex[:12] + "-"
        self.room = self.prefix + "room-a"
        with self.work() as work:
            self.owner, self.player, self.other = seed_turn_rooms(work, prefix=self.prefix)
            work.commit()
        self.service = TurnService(self.work, clock=lambda: 1000000)

    def command(self, key="command-1", version=0):
        return PlayerCommand(command_id=key, expected_state_version=version, message="观察四周")

    def submit(self, command=None):
        return self.service.submit(self.player, self.room, "actor-a", command or self.command())

    def processing(self):
        turn = self.submit()
        return self.service.start(self.room, turn.turn_id, expected_revision=0)

    def test_required_confirmation_roundtrips_without_schema_change(self):
        run = self.processing()
        request = self.service.request_confirmation(self.room, run.turn_id, execution_id=run.execution_id,
            expected_revision=run.revision, public_prompt="已触发理智影响，请掷骰。", required=True, ttl_seconds=1)
        restarted = TurnService(self.work, clock=lambda: 1001000)
        view = restarted.get(self.player, self.room, run.turn_id)
        self.assertTrue(view.pending.required)
        reply = ConfirmationReply(request_id=request.request_id, expected_state_version=0, decision="cancel")
        with self.assertRaises(TurnConflict):
            restarted.respond(self.player, self.room, run.turn_id, reply)
        with self.work() as work:
            saved = work.confirmations.get(self.room, request.request_id)
            self.assertTrue(saved.required)
            self.assertIsNone(saved.decision)
        result = restarted.respond(self.player, self.room, run.turn_id, reply.model_copy(update={"decision": "confirm"}))
        self.assertEqual(result.status, "ready")

    def test_upgrade_lost_commit_response_dedup_and_completion(self):
        self.assertEqual(self.added, ("0003_turn_coordination", "0004_trusted_checks", "0005_durable_jobs"))
        self.assertEqual(self.runner.apply(), ())
        with self.work() as work:
            self.assertEqual(work.states.get("pre-upgrade", "world", "retained").payload, {"value": "keep"})
        def lost_work():
            return MySQLUnitOfWork(lambda: LostCommitResponse(self.factory()), namespace=self.namespace)
        with self.assertRaisesRegex(RuntimeError, "lost-commit-response"):
            TurnService(lost_work).submit(self.player, self.room, "actor-a", self.command())
        first = self.submit()
        self.assertEqual(TurnService(self.work).submit(self.player, self.room, "actor-a", self.command()), first)
        run = self.service.start(self.room, first.turn_id, expected_revision=first.revision)
        with self.work() as work:
            guard = self.service.for_settlement(work, self.room, run.turn_id,
                execution_id=run.execution_id, expected_revision=run.revision)
            work.states.put(self.room, "world", "test", {"value": "committed"})
            work.sessions.advance_version(self.room, 0)
            guard.complete()
            work.commit()
        duplicate = self.submit()
        self.assertEqual(duplicate.status, "completed")
        self.assertEqual(duplicate.result_state_version, 1)
        with self.work() as work:
            self.assertIsNone(work.turns.active(self.room))
        self.assertEqual(self.submit(self.command("next", version=1)).status, "accepted")

    def test_concurrent_same_id_deduplicates_and_different_id_is_busy(self):
        def concurrent(keys):
            barrier = Barrier(2)
            def attempt(key):
                barrier.wait(timeout=10)
                try:
                    return TurnService(self.work).submit(self.player, self.room, "actor-a", self.command(key))
                except RoomBusy:
                    return "busy"
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(attempt, key) for key in keys]
                return [future.result(timeout=90) for future in futures]
        first, second = concurrent(("same", "same"))
        self.assertEqual(first.turn_id, second.turn_id)
        self.service.abandon(self.room, first.turn_id, expected_revision=0)
        results = concurrent(("different-1", "different-2"))
        self.assertEqual(results.count("busy"), 1)
        accepted = next(value for value in results if value != "busy")
        with self.work() as work:
            self.assertEqual(work.turns.active(self.room).turn_id, accepted.turn_id)

    def test_confirmation_bindings_persistence_and_private_projection(self):
        run = self.processing()
        request = self.service.request_confirmation(self.room, run.turn_id, execution_id=run.execution_id,
            expected_revision=run.revision, public_prompt="继续这次尝试吗？", private_payload={"test-private": "hidden"})
        fresh = TurnService(self.work, clock=lambda: 1000000)
        view = fresh.get(self.player, self.room, run.turn_id)
        self.assertEqual(view.pending.request_id, request.request_id)
        self.assertNotIn("hidden", view.model_dump_json())
        reply = ConfirmationReply(request_id=request.request_id, expected_state_version=0, decision="cancel")
        with self.assertRaises(AccessDenied):
            fresh.respond(self.other, self.room, run.turn_id, reply)
        answered = fresh.respond(self.player, self.room, run.turn_id, reply)
        self.assertEqual(answered.status, "ready")
        self.assertEqual(fresh.respond(self.player, self.room, run.turn_id, reply), answered)
        with self.assertRaises(TurnConflict):
            fresh.respond(self.player, self.room, run.turn_id, reply.model_copy(update={"decision": "confirm"}))
        resumed = fresh.start(self.room, run.turn_id, expected_revision=answered.revision)
        self.assertNotEqual(resumed.execution_id, run.execution_id)
        with self.work() as work:
            answers = work.confirmations.for_turn(self.room, run.turn_id)
            self.assertEqual(len(answers), 1)
            self.assertEqual(answers[0].decision, "cancel")
            self.assertEqual(answers[0].private_payload, {"test-private": "hidden"})

    def test_late_failure_rolls_back_completion_and_old_turn_cannot_clear_new_slot(self):
        run = self.processing()
        event = GameEventRecord(session_id=self.room, event_id="test-event", state_version=0,
                                category="observation", payload={"test": True})
        with self.work() as work:
            work.events.append(event)
            work.commit()
        with self.work() as work:
            guard = self.service.for_settlement(work, self.room, run.turn_id,
                execution_id=run.execution_id, expected_revision=run.revision)
            work.states.put(self.room, "world", "partial", {"not_committed": True})
            work.sessions.advance_version(self.room, 0)
            guard.complete()
            with self.assertRaises(pymysql.IntegrityError):
                work.events.append(event)
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        with self.work() as work:
            self.assertEqual(work.turns.active(self.room).status, "processing")
            self.assertIsNone(work.states.get(self.room, "world", "partial"))
            self.assertEqual(work.sessions.get(self.room).state_version, 0)
        self.service.abandon(self.room, run.turn_id, expected_revision=run.revision)
        newer = self.submit(self.command("new-turn"))
        with self.assertRaises(TurnConflict):
            self.service.abandon(self.room, run.turn_id, expected_revision=run.revision)
        with self.work() as work:
            with self.assertRaises(TurnConflict):
                self.service.for_settlement(work, self.room, run.turn_id,
                    execution_id=run.execution_id, expected_revision=run.revision)
        with self.work() as work:
            self.assertEqual(work.turns.active(self.room).turn_id, newer.turn_id)


if __name__ == "__main__":
    unittest.main()
