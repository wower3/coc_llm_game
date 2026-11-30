"""Real run-memory transactions, isolation and races in an owned table group."""

from concurrent.futures import ThreadPoolExecutor
import os
import re
from threading import Barrier
import unittest
from uuid import uuid4

import pymysql

from src_test.config.settings import load_settings
from src_test.domain.game.access import AccessDenied
from src_test.domain.game.checks import CheckRequest
from src_test.domain.game.contracts import EvidenceReference
from src_test.domain.game.memory import KnowledgeInput, MemoryConflict, ProgressRevisionInput
from src_test.domain.game.storage import RollbackOnlyError
from src_test.domain.game.turns import TurnConflict
from src_test.infrastructure.database.migrations import PUBLICATION_MIGRATIONS as MIGRATIONS, MigrationRunner
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.service.check_service import CheckService
from src_test.service.memory_service import MemoryService
from src_test.service.room_state_service import RoomStateService
from src_test.service.turn_service import TurnService
from tests.check_fixtures import SequenceRandom
from tests.memory_fixtures import seed_memory_rooms, start_turn, statement
from tests.mysql_support import connection_attempts
from tests.test_mysql_turns import LostCommitResponse


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS") == "1", "explicit MySQL integration opt-in required")
class MySQLMemoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Remote test latency and deliberate room-lock contention can exceed
        # the production 10s query timeout. No statement/commit is retried.
        connect = connection_attempts(mysql_connection_factory(load_settings().database, read_timeout=180))
        def factory():
            connection = connect()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET SESSION innodb_lock_wait_timeout=180")
                return connection
            except Exception:
                connection.close()
                raise
        cls.factory = staticmethod(factory)
        cls.namespace = RuntimeNamespace("coc_test_" + uuid4().hex[:16] + "_")
        cls.names = tuple(cls.namespace.table(s) for s in ("schema_migrations",) + tuple(t.suffix for m in MIGRATIONS for t in m.tables))
        connection = cls.factory()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) AS n FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() "
                    "AND TABLE_NAME IN (" + ",".join(["%s"] * len(cls.names)) + ")", cls.names)
                if cursor.fetchone()["n"]:
                    raise RuntimeError("namespace collision; cleanup ownership not taken")
        finally:
            connection.close()
        cls.addClassCleanup(cls.cleanup_namespace)
        MigrationRunner(cls.factory, namespace=cls.namespace,migrations=MIGRATIONS).apply()

    @classmethod
    def cleanup_namespace(cls):
        connection = cls.factory()
        try:
            for name in reversed(cls.names):
                if not name.startswith(cls.namespace.prefix) or not re.fullmatch(
                    r"coc_test_[a-f0-9]{16}_(schema_migrations|sessions|state_records|game_events|outbox|users|auth_sessions|room_members|character_controls|turns|room_turns|confirmations|checks|jobs|preparation_tasks|preparation_results|scenario_releases|session_bindings)", name):
                    raise RuntimeError("refusing cleanup outside owned test namespace")
                with connection.cursor() as cursor:
                    cursor.execute("DROP TABLE IF EXISTS `" + name + "`")
            with connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) AS n FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() "
                    "AND TABLE_NAME IN (" + ",".join(["%s"] * len(cls.names)) + ")", cls.names)
                if cursor.fetchone()["n"]:
                    raise RuntimeError("memory cleanup incomplete")
                print("B005 owned namespace cleanup: 0 tables remain", flush=True)
        finally:
            connection.close()

    @classmethod
    def work(cls):
        return MySQLUnitOfWork(cls.factory, namespace=cls.namespace)

    def setUp(self):
        self.prefix = uuid4().hex[:12] + "-"
        self.room, self.other_room = self.prefix + "room-a", self.prefix + "room-b"
        with self.work() as work:
            self.owner, self.player, self.other = seed_memory_rooms(work, prefix=self.prefix)
            work.commit()
        self.run = start_turn(self.work, self.player, self.room)
        self.service, self.turns = MemoryService(self.work), TurnService(self.work)

    def handles(self, work, *, room=None, run=None):
        room, run = room or self.room, run or self.run
        guard = self.turns.for_settlement(work, room, run.turn_id,
            execution_id=run.execution_id, expected_revision=run.revision)
        editor = RoomStateService.for_turn(work, self.player, room, "actor-a", expected_state_version=1)
        return guard, editor, self.service.for_settlement(work, guard, editor)

    def grant(self):
        return KnowledgeInput(knowledge_id="known-1", source_event_id="occurrence-1", character_ids=("actor-a",),
                              disclosed_text="守墓人称见到影子，并相信那是鬼魂。")

    def revision(self):
        return ProgressRevisionInput(revision_id="revision-1", phase_id="phase_cemetery_visit",
            rationale="仍在当前阶段自由调查。", evidence=({"kind": "game_event", "id": "occurrence-1"},))

    def test_saved_records_source_check_and_private_knowledge_survive_new_instances(self):
        checks = CheckService(self.work, random_below=SequenceRandom(9, 9))
        result = checks.resolve(self.room, self.run.turn_id, execution_id=self.run.execution_id,
            expected_revision=self.run.revision, request=CheckRequest(action_id="check-1",
                plan={"kind": "percentile", "field": {"kind": "attribute", "key": "strength"}}))
        with self.work() as work:
            guard, editor, memory = self.handles(work)
            self.assertEqual(memory.resolve_evidence(EvidenceReference(kind="check_result", id=result.check_id)), result)
            memory.record_occurrence(statement())
            memory.record_occurrence(statement("occurrence-2"))
            memory.grant_knowledge(self.grant())
            memory.revise_progress(self.revision())
            self.assertEqual(len(memory.snapshot().recent_events), 2)
            self.assertEqual(memory.snapshot().confirmed_event_definition_ids, ("event_open_conversation",))
            checks.apply_in(work, guard, editor)
            guard.complete()
            work.commit()
        page = MemoryService(self.work).knowledge_for_character(self.player, self.room, "actor-a", limit=1)
        self.assertEqual(page.items[0].category, "npc_statement")
        self.assertNotIn("私密主持", page.model_dump_json())
        self.assertEqual(self.service.knowledge_for_character(self.other, self.room, "actor-b").items, ())
        self.assertEqual(self.service.knowledge_for_character(self.player, self.other_room, "actor-a").items, ())
        with self.assertRaises(AccessDenied):
            self.service.knowledge_for_character(self.owner, self.room, "actor-a")
        with self.work() as work:
            events = work.events.list(self.room, limit=2)
            following = work.events.list(self.room, after_sequence=events[-1].sequence)
            self.assertEqual([e.event_id for e in following], ["occurrence-2", "revision-1"])
            self.assertEqual([e.event_id for e in work.events.recent(self.room, limit=2)], ["occurrence-2", "revision-1"])
            self.assertIsNone(work.events.get(self.other_room, "occurrence-1"))
            self.assertIsNone(work.checks.get(self.other_room, result.check_id))
            self.assertEqual(work.states.list(self.room, "knowledge", after_entity_id="known-1"), ())
            self.assertEqual(work.sessions.get(self.other_room).state_version, 1)
            self.assertEqual(work.checks.get(self.room, result.check_id).applied_state_version, 2)

    def test_cross_room_evidence_and_late_sql_error_roll_back_whole_settlement(self):
        run = start_turn(self.work, self.player, self.other_room)
        with self.work() as work:
            guard, _, memory = self.handles(work, room=self.other_room, run=run)
            memory.record_occurrence(statement("other-event"))
            guard.complete()
            work.commit()
        with self.work() as work:
            _, _, memory = self.handles(work)
            with self.assertRaises(MemoryConflict):
                memory.record_occurrence(statement().model_copy(update={"evidence": (
                    EvidenceReference(kind="game_event", id="other-event"),)}))
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        checks = CheckService(self.work, random_below=SequenceRandom())
        result = checks.resolve(self.room, self.run.turn_id, execution_id=self.run.execution_id,
            expected_revision=self.run.revision, request=CheckRequest(action_id="spend", plan={"kind": "magic_spend", "points": 2}))
        with self.work() as work:
            guard, editor, memory = self.handles(work)
            checks.apply_in(work, guard, editor)
            memory.record_occurrence(statement())
            memory.grant_knowledge(self.grant())
            memory.revise_progress(self.revision())
            guard.complete()
            saved = work.events.get(self.room, "occurrence-1")
            with self.assertRaises(pymysql.IntegrityError):
                work.events.append(saved.model_copy(update={"sequence": None}))
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        with self.work() as work:
            self.assertIsNone(work.events.get(self.room, "occurrence-1"))
            self.assertIsNone(work.states.get(self.room, "knowledge", "known-1"))
            self.assertIsNone(work.checks.get(self.room, result.check_id).applied_state_version)
            self.assertEqual(work.states.get(self.room, "character", "actor-a").payload["current"]["sheet"]["vitals"]["magic_points"], 8)
            self.assertEqual(work.states.get(self.room, "progress", "current").payload["last_revision_event_id"], "initial-progress")
            self.assertEqual(work.sessions.get(self.room).state_version, 1)
            self.assertEqual(work.turns.get(self.room, self.run.turn_id).status, "processing")
            self.assertIsNone(work.jobs.for_turn(self.room, self.run.turn_id, "narration"))

    def test_two_workers_only_one_can_commit_same_turn_memory(self):
        barrier = Barrier(2)
        def settle():
            barrier.wait(timeout=10)
            with self.work() as work:
                try:
                    guard, _, memory = self.handles(work)
                    memory.record_occurrence(statement())
                    memory.grant_knowledge(self.grant())
                    guard.complete()
                    work.commit()
                    return "completed"
                except TurnConflict:
                    return "rejected"
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [f.result(timeout=300) for f in (pool.submit(settle), pool.submit(settle))]
        self.assertCountEqual(results, ["completed", "rejected"])
        with self.work() as work:
            self.assertEqual(len(work.events.list(self.room)), 2)
            self.assertEqual(len(work.states.list(self.room, "knowledge")), 1)
            self.assertEqual(work.sessions.get(self.room).state_version, 2)

    def test_lost_commit_ack_returns_existing_turn_and_does_not_duplicate_memory(self):
        def lost_work():
            return MySQLUnitOfWork(lambda: LostCommitResponse(self.factory()), namespace=self.namespace)
        with self.assertRaisesRegex(RuntimeError, "lost-commit-response"):
            with lost_work() as work:
                guard, _, memory = self.handles(work)
                memory.record_occurrence(statement())
                memory.grant_knowledge(self.grant())
                memory.revise_progress(self.revision())
                guard.complete()
                work.commit()
        with self.work() as work:
            turn = work.turns.get(self.room, self.run.turn_id)
            count = len(work.events.list(self.room))
            self.assertEqual(turn.status, "completed")
        view = TurnService(self.work).submit(self.player, self.room, "actor-a", turn.command)
        self.assertEqual((view.turn_id, view.status), (self.run.turn_id, "completed"))
        self.assertEqual(len(MemoryService(self.work).knowledge_for_character(self.player, self.room, "actor-a").items), 1)
        with self.work() as work:
            self.assertEqual(len(work.events.list(self.room)), count)
            self.assertEqual(work.sessions.get(self.room).state_version, 2)
