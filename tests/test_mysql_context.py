"""Real fixed-source Director reads after an atomic confirmed-slice settlement."""

import os
from pathlib import Path
import re
import unittest
from unittest.mock import patch
from uuid import uuid4

from src_test.config.settings import load_settings
from src_test.domain.game.context import ContextError, RuntimeHistoryQuery, RuntimeRecordQuery, ScenarioIndexQuery, SourceRangeQuery
from src_test.domain.game.jobs import JobConflict
from src_test.infrastructure.database.migrations import PUBLICATION_MIGRATIONS as MIGRATIONS, MigrationRunner
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.service.harness.context_manager import ContextManager
from src_test.service.job_service import JobService
from src_test.service.settlement_service import SettlementService
from tests.context_fixtures import begin_director, finish_output
from tests.memory_fixtures import statement
from tests.mysql_support import connection_attempts
from tests.settlement_fixtures import TestReviewer, proposal, seed_settlement_rooms


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS")=="1","explicit MySQL integration opt-in required")
class MySQLContextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        connect=connection_attempts(mysql_connection_factory(load_settings().database,read_timeout=180))
        def factory():
            connection=connect()
            try:
                with connection.cursor() as cursor:cursor.execute("SET SESSION innodb_lock_wait_timeout=180")
                return connection
            except Exception:
                connection.close()
                raise
        cls.factory=staticmethod(factory)
        cls.namespace=RuntimeNamespace("coc_test_"+uuid4().hex[:16]+"_")
        cls.names=tuple(cls.namespace.table(s) for s in ("schema_migrations",)+tuple(t.suffix for m in MIGRATIONS for t in m.tables))
        connection=cls.factory()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) AS n FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() "
                    "AND TABLE_NAME IN ("+",".join(["%s"]*len(cls.names))+")",cls.names)
                if cursor.fetchone()["n"]:raise RuntimeError("namespace collision; cleanup ownership not taken")
        finally:connection.close()
        cls.addClassCleanup(cls.cleanup_namespace)
        MigrationRunner(cls.factory,namespace=cls.namespace,migrations=MIGRATIONS).apply()

    @classmethod
    def cleanup_namespace(cls):
        connection=cls.factory()
        try:
            for name in reversed(cls.names):
                if not name.startswith(cls.namespace.prefix) or not re.fullmatch(
                    r"coc_test_[a-f0-9]{16}_(schema_migrations|sessions|state_records|game_events|outbox|users|auth_sessions|room_members|character_controls|turns|room_turns|confirmations|checks|jobs|preparation_tasks|preparation_results|scenario_releases|session_bindings)",name):
                    raise RuntimeError("refusing cleanup outside owned test namespace")
                with connection.cursor() as cursor:cursor.execute("DROP TABLE IF EXISTS `"+name+"`")
            with connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) AS n FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() "
                    "AND TABLE_NAME IN ("+",".join(["%s"]*len(cls.names))+")",cls.names)
                if cursor.fetchone()["n"]:raise RuntimeError("context cleanup incomplete")
                print("C001 owned namespace cleanup: 0 tables remain",flush=True)
        finally:connection.close()

    @classmethod
    def work(cls):return MySQLUnitOfWork(cls.factory,namespace=cls.namespace)

    def test_director_context_reads_fixed_release_without_mutating_progress(self):
        prefix=uuid4().hex[:12]+"-"
        room=prefix+"room-a"
        with self.work() as work:
            owner,player,other=seed_settlement_rooms(work,prefix=prefix,actual=True)
            work.commit()
        first=begin_director(self.work,player,room,ttl=900)
        with self.work() as work:turn=work.turns.get(room,first.turn_id)
        plan=proposal({"kind":"record_occurrence","value":statement().model_dump(mode="json")},
            {"kind":"grant_knowledge","value":{"knowledge_id":"known-1","source_event_id":"occurrence-1",
                "disclosed_text":"守墓人称有影子，并把它解释成鬼魂。","character_ids":["actor-a"]}})
        SettlementService(self.work,reviewer=TestReviewer()).settle(player,room,turn.turn_id,
            execution_id=turn.execution_id,expected_revision=turn.revision,proposal=plan)
        finish_output(self.work,room,turn.turn_id,player)
        claim=begin_director(self.work,player,room,ttl=900)
        with self.work() as work:
            before=(work.sessions.get(room).state_version,work.states.get(room,"progress","current"),len(work.events.list(room)))
            binding=work.session_bindings.get(room)
            bundle=work.releases.by_id(binding.release_id).bundle
        manager=ContextManager(self.work)
        frame=manager.build(claim)
        self.assertEqual(frame.data["runtime_confirmed"]["progress"]["confirmed_phase_id"],"phase_cemetery_visit")
        self.assertEqual(frame.data["scenario_guide_not_history"]["current_phase"]["id"],"phase_cemetery_visit")
        self.assertEqual(frame.data["runtime_confirmed"]["recent_occurrences"][0]["category"],"npc_statement")
        self.assertEqual(frame.binding.bundle_hash,bundle.bundle_hash)
        self.assertTrue(frame.data["original_material_not_history"][0]["quote"]["text"])
        source=bundle.sources[0]
        with patch.object(Path,"open",side_effect=AssertionError("runtime source query must use saved snapshot")):
            block=manager.query(claim,frame.binding,SourceRangeQuery(document_id=source.document.id,max_chars=100))
        self.assertEqual(block.data["range"]["text"],source.text[:100])
        self.assertEqual(block.data["text_sha256"],source.text_sha256)
        catalog=manager.query(claim,frame.binding,ScenarioIndexQuery(collection="sources",limit=1))
        self.assertEqual(len(catalog.data["items"]),1)
        actual=manager.query(claim,frame.binding,RuntimeHistoryQuery(limit=1))
        self.assertEqual(actual.data["items"][0]["event_id"],"occurrence-1")
        known=manager.query(claim,frame.binding,RuntimeRecordQuery(collection="knowledge",record_id="known-1"))
        self.assertEqual(known.data["value"]["category"],"npc_statement")
        with self.assertRaises(ContextError):
            manager.query(claim,frame.binding.model_copy(update={"session_id":prefix+"room-b"}),SourceRangeQuery(document_id=source.document.id))
        fresh=JobService(self.work).heartbeat(claim,ttl_seconds=900)
        with self.assertRaises(JobConflict):manager.query(claim,frame.binding,RuntimeHistoryQuery())
        manager.query(fresh,frame.binding,SourceRangeQuery(document_id=source.document.id,max_chars=50))
        with self.work() as work:
            after=(work.sessions.get(room).state_version,work.states.get(room,"progress","current"),len(work.events.list(room)))
            self.assertEqual(before,after)
            self.assertEqual(work.sessions.get(prefix+"room-b").state_version,2)
