"""Real unified settlement. Review doubles test protocol, not AI judgment."""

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
from src_test.domain.game.memory import ProgressState
from src_test.domain.game.settlement import ConstraintViolation, SettlementConflict
from src_test.domain.game.storage import GameEventRecord
from src_test.infrastructure.database.migrations import PUBLICATION_MIGRATIONS as MIGRATIONS, MigrationRunner
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.service.check_service import CheckService
from src_test.service.job_service import JobService, job_id
from src_test.service.memory_service import MemoryService
from src_test.service.settlement_service import SettlementService, receipt_id
from src_test.service.turn_service import TurnService
from tests.check_fixtures import SequenceRandom
from tests.memory_fixtures import statement
from tests.mysql_support import connection_attempts
from tests.settlement_fixtures import TestReviewer, occurrence, proposal, revision, seed_settlement_rooms
from tests.test_mysql_turns import LostCommitResponse


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS")=="1", "explicit MySQL integration opt-in required")
class MySQLSettlementTests(unittest.TestCase):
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
                if cursor.fetchone()["n"]:raise RuntimeError("settlement cleanup incomplete")
                print("B008 owned namespace cleanup: 0 tables remain",flush=True)
        finally:connection.close()

    @classmethod
    def work(cls):return MySQLUnitOfWork(cls.factory,namespace=cls.namespace)

    def setUp(self):
        self.prefix=uuid4().hex[:12]+"-"
        self.room=self.prefix+"room-a"
        self.other_room=self.prefix+"room-b"
        with self.work() as work:
            self.owner,self.player,self.other=seed_settlement_rooms(work,prefix=self.prefix,
                actual=self._testMethodName.startswith("test_actual"))
            work.commit()
        turns=TurnService(self.work)
        view=turns.submit(self.player,self.room,"actor-a",PlayerCommand(command_id="command-1",
            expected_state_version=2,message="明确标记的统一结算程序测试"))
        # Remote multi-transaction test latency is unrelated to narrative rules.
        # Use the existing bounded lease setting; production default stays 300s.
        JobService(self.work).claim(self.room,job_id(self.room,view.turn_id,"director"),
            worker_id="test-settlement",ttl_seconds=900,expected_turn_revision=0)
        with self.work() as work:self.run=work.turns.get(self.room,view.turn_id)
        self.reviewer=TestReviewer()

    def settle(self,plan,*,factory=None,reviewer=None):
        return SettlementService(factory or self.work,reviewer=reviewer or self.reviewer).settle(
            self.player,self.room,self.run.turn_id,execution_id=self.run.execution_id,
            expected_revision=self.run.revision,proposal=plan)

    def test_actual_confirmed_slice_commit_private_output_and_restart_replay(self):
        value=statement().model_dump(mode="json")
        plan=proposal({"kind":"record_occurrence","value":value},
            {"kind":"grant_knowledge","value":{"knowledge_id":"known-1","source_event_id":"occurrence-1",
                "disclosed_text":"守墓人称见到影子，并相信那是鬼魂。","character_ids":["actor-a"]}},
            disclosures=[{"text":"批准的回应：守墓人描述了见闻。","character_ids":["actor-a"],"source_event_ids":["occurrence-1"]}])
        receipt=self.settle(plan)
        self.assertEqual(receipt.state_version,3)
        self.assertEqual(self.reviewer.calls,1)
        self.assertEqual(self.settle(plan,reviewer=TestReviewer(verdict="reject")),receipt)
        with self.work() as work:
            self.assertEqual(work.states.get(self.room,"progress","current").payload["confirmed_phase_id"],"phase_cemetery_visit")
            self.assertEqual(work.sessions.get(self.other_room).state_version,2)
            self.assertEqual(work.turns.get(self.room,self.run.turn_id).status,"completed")
        known=MemoryService(self.work).knowledge_for_character(self.player,self.room,"actor-a")
        self.assertEqual(known.items[0].category,"npc_statement")
        self.assertEqual(MemoryService(self.work).knowledge_for_character(self.other,self.room,"actor-b").items,())
        claim=JobService(self.work).claim(self.room,job_id(self.room,self.run.turn_id,"narration"),worker_id="test-narration",ttl_seconds=900)
        output=SettlementService(self.work).narration_input(claim).model_dump_json()
        self.assertNotIn("私密主持",output)
        self.assertNotIn("evidence",output)
        self.assertNotIn("keeper_notes",output)

    def test_sql_failure_rolls_back_then_lost_commit_response_reuses_receipt(self):
        check=CheckService(self.work,random_below=SequenceRandom()).resolve(self.room,self.run.turn_id,
            execution_id=self.run.execution_id,expected_revision=self.run.revision,
            request=CheckRequest(action_id="spend",plan={"kind":"magic_spend","points":2}))
        plan=proposal(occurrence(),{"kind":"update_world","elapsed_minutes":3,
            "evidence":[{"kind":"game_event","id":"actual-a"}]},checks=(check.check_id,))
        factory,namespace=self.factory,self.namespace
        class DuplicateReceiptWork(MySQLUnitOfWork):
            def __enter__(inner):
                super().__enter__()
                append=inner.events.append
                def late_failure(row):
                    result=append(row)
                    if row.payload.get("record_type")=="settlement_receipt":append(row)
                    return result
                inner.events.append=late_failure
                return inner
        with self.assertRaises(pymysql.IntegrityError):
            self.settle(plan,factory=lambda:DuplicateReceiptWork(factory,namespace=namespace))
        with self.work() as work:
            self.assertIsNone(work.events.get(self.room,"actual-a"))
            self.assertIsNone(work.events.get(self.room,receipt_id(self.room,self.run.turn_id)))
            self.assertEqual(work.sessions.get(self.room).state_version,2)
            self.assertEqual(work.states.get(self.room,"world","current").payload["elapsed_minutes"],0)
            self.assertEqual(work.states.get(self.room,"character","actor-a").payload["current"]["sheet"]["vitals"]["magic_points"],8)
            self.assertIsNone(work.checks.get(self.room,check.check_id).applied_state_version)
            self.assertEqual(work.turns.get(self.room,self.run.turn_id).status,"processing")
            self.assertIsNone(work.jobs.for_turn(self.room,self.run.turn_id,"narration"))
        def lost_work():return MySQLUnitOfWork(lambda:LostCommitResponse(factory()),namespace=namespace)
        with self.assertRaisesRegex(RuntimeError,"lost-commit-response"):
            self.settle(plan,factory=lost_work)
        receipt=self.settle(plan,reviewer=TestReviewer(verdict="reject"))
        self.assertEqual(receipt.state_version,3)
        with self.work() as work:
            self.assertEqual(work.states.get(self.room,"character","actor-a").payload["current"]["sheet"]["vitals"]["magic_points"],6)
            self.assertEqual(work.states.get(self.room,"world","current").payload["elapsed_minutes"],3)
            self.assertEqual(work.checks.get(self.room,check.check_id).applied_state_version,3)
            self.assertEqual(len(work.events.list(self.room)),3)

    def test_two_reviewed_workers_share_one_once_event_and_one_receipt(self):
        bad=proposal(occurrence(),revision("skip","phase_c","actual-a"))
        with self.assertRaises(ConstraintViolation):self.settle(bad)
        self.assertEqual(self.reviewer.calls,0)
        barrier=Barrier(2)
        reviewer=TestReviewer(hook=lambda context,plan:barrier.wait(timeout=180))
        plan=proposal(occurrence(),revision("enter-b","phase_b","actual-a"))
        with ThreadPoolExecutor(max_workers=2) as pool:
            first,second=[future.result(timeout=600) for future in (
                pool.submit(self.settle,plan,reviewer=reviewer),pool.submit(self.settle,plan,reviewer=reviewer))]
        self.assertEqual(first,second)
        self.assertEqual(reviewer.calls,2)
        with self.work() as work:
            self.assertEqual(work.sessions.get(self.room).state_version,3)
            self.assertEqual(len(work.events.list(self.room)),4)
            state=ProgressState.model_validate(work.states.get(self.room,"progress","current").payload)
            self.assertEqual(state.confirmed_event_definition_ids,("event_a",))
            self.assertEqual(state.confirmed_phase_id,"phase_b")
        with self.assertRaises(SettlementConflict):self.settle(proposal(occurrence(),key="different"))
