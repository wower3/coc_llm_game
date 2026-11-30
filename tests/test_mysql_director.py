"""Private Director work survives repository reconstruction, without world writes."""

import json
import os
import re
import unittest
from uuid import uuid4

from src_test.config.settings import load_settings
from src_test.domain.game.director import DirectorRun
from src_test.infrastructure.database.migrations import PUBLICATION_MIGRATIONS as MIGRATIONS,MigrationRunner
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.service.harness.context_manager import ContextManager
from src_test.service.harness.director_runner import DirectorRunner,work_id
from src_test.service.job_service import JobExecution,JobService
from src_test.service.runtime_history import read_history,read_states
from tests.context_fixtures import begin_director
from tests.director_fixtures import ScriptedDirectorModel,draft_data
from tests.mysql_support import connection_attempts
from tests.settlement_fixtures import seed_settlement_rooms


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS")=="1","explicit MySQL integration opt-in required")
class MySQLDirectorTests(unittest.TestCase):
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
                if cursor.fetchone()["n"]:raise RuntimeError("Director cleanup incomplete")
                print("C002 owned namespace cleanup: 0 tables remain",flush=True)
        finally:connection.close()

    @classmethod
    def work(cls):return MySQLUnitOfWork(cls.factory,namespace=cls.namespace)

    def test_read_tool_candidate_is_private_durable_and_reused(self):
        prefix=uuid4().hex[:12]+"-";room=prefix+"room-a"
        with self.work() as work:
            _,player,_=seed_settlement_rooms(work,prefix=prefix,actual=True)
            work.commit()
        claim=begin_director(self.work,player,room,ttl=900)
        execution=JobExecution(JobService(self.work),claim)
        frame=ContextManager(self.work).build(claim)
        excerpt=frame.data["original_material_not_history"][0]["excerpt_id"]
        model=ScriptedDirectorModel([
            {"tool_calls":[{"id":"read-1","name":"scenario_excerpt","arguments":{"excerpt_id":excerpt,"max_chars":100}}]},
            {"content":json.dumps(draft_data("phase_cemetery_visit",source_ids=(excerpt,)),ensure_ascii=False)}])
        def snapshot(work):
            return (work.sessions.get(room).state_version,read_states(work,room),
                work.states.get(room,"progress","current"),read_history(work,room))
        with self.work() as work:before=snapshot(work)
        first=DirectorRunner(self.work,model).run(execution)
        self.assertEqual((first.status,first.reserved_calls,first.tool_calls),("draft_ready",2,1))
        with self.work() as work:
            saved=DirectorRun.model_validate(work.states.get(room,"director",work_id(claim.turn_id)).payload)
            self.assertEqual(first,saved)
            self.assertEqual(before,snapshot(work))
            self.assertEqual(work.turns.get(room,claim.turn_id).status,"processing")
        second=DirectorRunner(self.work,model).run(execution)
        self.assertEqual(first,second)
        self.assertEqual(model.calls,2)
        later=ContextManager(self.work).build(execution.claim)
        self.assertNotIn("director-work-1",later.messages[1]["content"])
