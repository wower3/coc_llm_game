"""Real check persistence, concurrency and atomic resource application."""

from concurrent.futures import ThreadPoolExecutor
import os
import re
from threading import Barrier, Lock
import unittest
from uuid import uuid4

import pymysql

from src_test.config.settings import load_settings
from src_test.domain.game.access import AccessDenied
from src_test.domain.game.checks import CheckConflict, CheckRequest
from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.storage import GameEventRecord, RollbackOnlyError, SessionRecord
from src_test.domain.game.turns import ConfirmationReply
from src_test.infrastructure.database.migrations import ACCESS, INITIAL, RUNTIME_MIGRATIONS as MIGRATIONS, TURNS, MigrationRunner
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.service.check_service import CheckService, confirmation_binding
from src_test.service.room_state_service import RoomStateService
from src_test.service.session_service import SessionService
from src_test.service.turn_service import TurnService
from tests.check_fixtures import SequenceRandom, seed_check_rooms
from tests.mysql_support import connection_attempts
from tests.test_mysql_turns import LostCommitResponse


class CountingRandom:
    def __init__(self):
        self.lock = Lock()
        self.calls = 0

    def __call__(self, maximum):
        with self.lock:
            self.calls += 1
        return 4


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS") == "1", "explicit MySQL integration opt-in required")
class MySQLCheckTests(unittest.TestCase):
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
        MigrationRunner(cls.factory, namespace=cls.namespace, migrations=(INITIAL, ACCESS, TURNS)).apply()
        with cls.work() as work:
            work.sessions.add(SessionRecord(session_id="pre-upgrade", scenario_id="check_test",
                scenario_version="test-only", rules_version="test-only"))
            work.states.put("pre-upgrade", "world", "retained", {"value": "keep"})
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
        self.turns = TurnService(self.work, clock=lambda: 1000000)
        view = self.turns.submit(self.player, self.room, "actor-a",
            PlayerCommand(command_id="command-1", expected_state_version=1, message="测试动作"))
        self.run = self.turns.start(self.room, view.turn_id, expected_revision=0)

    def resolve(self, service, request, run=None):
        run = run or self.run
        return service.resolve(self.room, run.turn_id, execution_id=run.execution_id,
                               expected_revision=run.revision, request=request)

    def test_upgrade_concurrent_same_action_generates_one_committed_result(self):
        self.assertEqual(self.added, ("0004_trusted_checks", "0005_durable_jobs"))
        self.assertEqual(self.runner.apply(), ())
        with self.work() as work:
            self.assertEqual(work.states.get("pre-upgrade", "world", "retained").payload, {"value": "keep"})
        request = CheckRequest(action_id="action-1", plan={"kind": "dice", "expression": "1d6"}, hidden=True)
        random = CountingRandom()
        barrier = Barrier(2)
        def attempt():
            barrier.wait(timeout=10)
            return self.resolve(CheckService(self.work, random_below=random), request)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(attempt) for _ in range(2)]
            first, second = [future.result(timeout=120) for future in futures]
        self.assertEqual(first.check_id, second.check_id)
        self.assertEqual(first.outcome.value, 5)
        self.assertEqual(random.calls, 1)
        self.assertEqual(self.resolve(CheckService(self.work, random_below=SequenceRandom()), request), first)
        with self.assertRaises(CheckConflict):
            self.resolve(CheckService(self.work, random_below=SequenceRandom()),
                CheckRequest(action_id="action-1", plan={"kind": "dice", "expression": "1d8"}, hidden=True))

    def test_committed_but_lost_response_does_not_reroll(self):
        random = CountingRandom()
        request = CheckRequest(action_id="action-1", plan={"kind": "dice", "expression": "1d6"})
        def lost_work():
            return MySQLUnitOfWork(lambda: LostCommitResponse(self.factory()), namespace=self.namespace)
        with self.assertRaisesRegex(RuntimeError, "lost-commit-response"):
            self.resolve(CheckService(lost_work, random_below=random), request)
        result = self.resolve(CheckService(self.work, random_below=SequenceRandom()), request)
        self.assertEqual(result.outcome.value, 5)
        self.assertEqual(random.calls, 1)

    def test_resource_rollback_preserves_rolls_and_retry_debits_only_once(self):
        service = CheckService(self.work, random_below=SequenceRandom(0, 0, 8, 4, 0))
        first_request = CheckRequest(action_id="san-1", plan={"kind": "sanity", "success_loss": "0", "failure_loss": "1d6"})
        first = self.resolve(service, first_request)
        self.resolve(service, CheckRequest(action_id="mp-1", plan={"kind": "magic_spend", "points": 5}))
        second = self.resolve(service, CheckRequest(action_id="san-2", plan={"kind": "sanity", "success_loss": "0", "failure_loss": "1d6"}))
        self.assertEqual((first.outcome.effect.after, second.outcome.target, second.outcome.effect.after), (44, 44, 43))
        event = GameEventRecord(session_id=self.room, event_id="test-event", state_version=1,
                                category="observation", payload={"test": True})
        with self.work() as work:
            work.events.append(event)
            work.commit()
        with self.work() as work:
            guard = self.turns.for_settlement(work, self.room, self.run.turn_id,
                execution_id=self.run.execution_id, expected_revision=self.run.revision)
            editor = RoomStateService.for_turn(work, self.player, self.room, "actor-a", expected_state_version=1)
            service.apply_in(work, guard, editor)
            guard.complete()
            with self.assertRaises(pymysql.IntegrityError):
                work.events.append(event)
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        with self.work() as work:
            self.assertTrue(all(c.applied_state_version is None for c in work.checks.for_turn(self.room, self.run.turn_id)))
            self.assertEqual(work.turns.active(self.room).status, "processing")
        view = RoomStateService(self.work).character_view(self.player, self.room, "actor-a")
        self.assertEqual((view.sheet.vitals.sanity, view.sheet.vitals.magic_points), (50, 8))
        with self.work() as work:
            guard = self.turns.for_settlement(work, self.room, self.run.turn_id,
                execution_id=self.run.execution_id, expected_revision=self.run.revision)
            editor = RoomStateService.for_turn(work, self.player, self.room, "actor-a", expected_state_version=1)
            applied = service.apply_in(work, guard, editor)
            guard.complete()
            work.commit()
        self.assertTrue(all(c.applied_state_version == 2 for c in applied))
        view = RoomStateService(self.work).character_view(self.player, self.room, "actor-a")
        other = RoomStateService(self.work).character_view(self.player, self.prefix + "room-b", "actor-a")
        self.assertEqual((view.sheet.vitals.sanity, view.sheet.vitals.magic_points), (43, 3))
        self.assertEqual((other.sheet.vitals.sanity, other.sheet.vitals.magic_points), (50, 8))
        duplicate = self.resolve(CheckService(self.work, random_below=SequenceRandom()), first_request)
        self.assertEqual(duplicate.outcome, first.outcome)
        self.assertEqual(duplicate.applied_state_version, 2)

    def test_cancelled_confirmation_and_revoked_actor_cannot_authorize_new_roll(self):
        request = CheckRequest(action_id="action-1", plan={"kind": "dice", "expression": "1d6"})
        pending = self.turns.request_confirmation(self.room, self.run.turn_id, execution_id=self.run.execution_id,
            expected_revision=self.run.revision, public_prompt="确认本次检定吗？", private_payload=confirmation_binding(request))
        ready = self.turns.respond(self.player, self.room, self.run.turn_id,
            ConfirmationReply(request_id=pending.request_id, expected_state_version=1, decision="cancel"))
        resumed = self.turns.start(self.room, self.run.turn_id, expected_revision=ready.revision)
        random = CountingRandom()
        service = CheckService(self.work, random_below=random)
        with self.assertRaises(CheckConflict):
            self.resolve(service, request.model_copy(update={"confirmation_request_id": pending.request_id}), resumed)
        with self.assertRaises(CheckConflict):
            self.resolve(service, request, resumed)
        SessionService(self.work).remove_member(self.owner, self.room, self.player.user_id)
        with self.assertRaises(AccessDenied):
            self.resolve(service, request, resumed)
        self.assertEqual(random.calls, 0)


if __name__ == "__main__":
    unittest.main()
