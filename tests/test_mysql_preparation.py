"""Real preparation persistence, isolated from every existing room and table."""

from concurrent.futures import ThreadPoolExecutor
import os
import re
from threading import Barrier
import unittest
from uuid import uuid4

import pymysql

from src_test.config.settings import load_settings
from src_test.domain.game.access import AccessDenied, Account, Principal
from src_test.domain.game.storage import SessionRecord
from src_test.domain.scenario.preparation import PreparationConflict
from src_test.infrastructure.database.migrations import PREPARATION_MIGRATIONS as MIGRATIONS, RUNTIME_MIGRATIONS, MigrationRunner
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.service.content_service import ContentService, PreparationExecutor, updated
from tests.mysql_support import connection_attempts
from tests.preparation_fixtures import FakePreparationModel, profile, request
from tests.test_mysql_turns import LostCommitResponse


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS") == "1", "explicit MySQL integration opt-in required")
class MySQLPreparationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.factory = staticmethod(connection_attempts(mysql_connection_factory(load_settings().database)))
        cls.namespace = RuntimeNamespace("coc_test_" + uuid4().hex[:16] + "_")
        cls.names = tuple(cls.namespace.table(suffix) for suffix in
            (("schema_migrations",) + tuple(t.suffix for m in MIGRATIONS for t in m.tables)))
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
        MigrationRunner(cls.factory, namespace=cls.namespace, migrations=RUNTIME_MIGRATIONS).apply()
        with cls.work() as work:
            work.sessions.add(SessionRecord(session_id="unchanged-room", scenario_id="preparation_test",
                scenario_version="test-only", rules_version="test-only"))
            work.states.put("unchanged-room", "world", "marker", {"unchanged": True})
            work.commit()
        cls.runner = MigrationRunner(cls.factory, namespace=cls.namespace,migrations=MIGRATIONS)
        cls.added = cls.runner.apply()

    @classmethod
    def work(cls):
        return MySQLUnitOfWork(cls.factory, namespace=cls.namespace)

    @classmethod
    def cleanup_namespace(cls):
        connection = cls.factory()
        try:
            for name in reversed(cls.names):
                if not re.fullmatch(r"coc_test_[a-f0-9]{16}_(schema_migrations|sessions|state_records|game_events|outbox|users|auth_sessions|room_members|character_controls|turns|room_turns|confirmations|checks|jobs|preparation_tasks|preparation_results)", name):
                    raise RuntimeError("refusing cleanup outside owned test namespace")
                if not name.startswith(cls.namespace.prefix):
                    raise RuntimeError("namespace ownership mismatch")
                with connection.cursor() as cursor:
                    cursor.execute("DROP TABLE IF EXISTS `" + name + "`")
            with connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) AS n FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() "
                    "AND TABLE_NAME IN (" + ",".join(["%s"] * len(cls.names)) + ")", cls.names)
                if cursor.fetchone()["n"]:
                    raise RuntimeError("preparation cleanup incomplete")
                print("E001 owned namespace cleanup: 0 tables remain", flush=True)
        finally:
            connection.close()

    def setUp(self):
        self.owner = Principal(user_id="owner-" + uuid4().hex)
        self.other = Principal(user_id="other-" + uuid4().hex)
        with self.work() as work:
            for user in (self.owner, self.other):
                work.accounts.add(Account(user_id=user.user_id, login=user.user_id, password_hash="test-only"))
            work.commit()
        self.profile = profile()
        self.service = ContentService(self.work, self.profile)

    def create(self, key="request-1", text=None):
        value = request(key) if text is None else request(key, text)
        view = self.service.create(self.owner, value)
        return value, view

    def claim(self, task_id):
        return self.service.claim(task_id, worker_id="worker", ttl_seconds=3600)

    def expire(self, claim):
        with self.work() as work:
            work.accounts.get(claim.owner_user_id, for_update=True)
            current = work.preparations.get(claim.task_id)
            work.preparations.save(updated(current, lease_until=work.preparations.now()-1), expected_revision=current.revision)
            work.commit()

    def test_upgrade_real_concurrent_request_and_claim_then_takeover(self):
        self.assertEqual(self.added, ("0006_scenario_preparation",))
        self.assertEqual(self.runner.apply(), ())
        value = request()
        barrier = Barrier(2)
        def create():
            barrier.wait(timeout=10)
            return ContentService(self.work, self.profile).create(self.owner, value)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(create) for _ in range(2)]
            first, second = [f.result(timeout=180) for f in futures]
        self.assertEqual(first.task_id, second.task_id)
        barrier = Barrier(2)
        def claim():
            barrier.wait(timeout=10)
            return self.claim(first.task_id)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(claim) for _ in range(2)]
            claims = [f.result(timeout=180) for f in futures]
        self.assertEqual(sum(c is not None for c in claims), 1)
        old = next(c for c in claims if c is not None)
        model = FakePreparationModel(self.profile)
        output = model.extract(old, self.service.context(old))
        self.expire(old)
        new = self.claim(first.task_id)
        with self.assertRaises(PreparationConflict):
            self.service.record(old, output)
        self.service.record(new, output)
        with self.work() as work:
            self.assertEqual(work.states.get("unchanged-room", "world", "marker").payload, {"unchanged": True})
            self.assertEqual(work.sessions.get("unchanged-room").state_version, 0)

    def test_committed_response_loss_restores_multi_chunk_results_without_repeating_model(self):
        _, view = self.create(text="原文片段提供几种不同的调查线索。" * 30)
        claim = self.claim(view.task_id)
        model = FakePreparationModel(self.profile)
        output = model.extract(claim, self.service.context(claim))
        def lost_work():
            return MySQLUnitOfWork(lambda: LostCommitResponse(self.factory()), namespace=self.namespace)
        with self.assertRaisesRegex(RuntimeError, "lost-commit-response"):
            ContentService(lost_work, self.profile).record(claim, output)
        self.assertEqual(self.service.record(claim, output).completed_chunks, 1)
        restarted = ContentService(self.work, self.profile)
        executor = PreparationExecutor(restarted, model, ttl_seconds=3600)
        for _ in range(6):
            if not executor.run_once(task_id=view.task_id):
                break
        draft = restarted.draft(self.owner, view.task_id)
        self.assertEqual(sum(index == 0 for _, index in model.calls), 1)
        self.assertEqual(restarted.get(self.owner, view.task_id).status, "awaiting_review")
        self.assertFalse(draft.human_confirmed)
        self.assertEqual(draft.package.status, "draft")
        with self.work() as work:
            self.assertEqual(len(work.preparations.results(view.task_id)), view.total_chunks + 1)

    def test_late_real_sql_failure_rolls_back_result_and_cursor_together(self):
        _, view = self.create()
        claim = self.claim(view.task_id)
        output = FakePreparationModel(self.profile).extract(claim, self.service.context(claim))
        factory, namespace = self.factory, self.namespace
        class FailSaveWork(MySQLUnitOfWork):
            def __enter__(inner):
                super().__enter__()
                def fail(record, **kwargs):
                    # Duplicate the result just inserted in this real transaction.
                    inner.preparations.add_result(inner.preparations.result(record.task_id, "chunk-0000"))
                inner.preparations.save = fail
                return inner
        def failing_work():
            return FailSaveWork(factory, namespace=namespace)
        with self.assertRaises(pymysql.IntegrityError):
            ContentService(failing_work, self.profile).record(claim, output)
        with self.work() as work:
            self.assertIsNone(work.preparations.result(view.task_id, "chunk-0000"))
            self.assertEqual(work.preparations.get(view.task_id).next_chunk, 0)
        self.assertEqual(self.service.record(claim, output).completed_chunks, 1)

    def test_owner_isolation_cancel_and_deactivation_prevent_late_results(self):
        _, view = self.create()
        with self.assertRaises(AccessDenied):
            self.service.get(self.other, view.task_id)
        claim = self.claim(view.task_id)
        output = FakePreparationModel(self.profile).extract(claim, self.service.context(claim))
        self.service.cancel(self.owner, view.task_id, expected_revision=claim.revision)
        with self.assertRaises(PreparationConflict):
            self.service.record(claim, output)
        _, second = self.create("request-2")
        claim = self.claim(second.task_id)
        with self.work() as work:
            with work._connection.cursor() as cursor:
                cursor.execute(self.namespace.render("UPDATE coc_users SET active=FALSE WHERE user_id=%s"), (self.owner.user_id,))
            work.commit()
        with self.assertRaises(AccessDenied):
            self.service.record(claim, output)
        self.expire(claim)
        self.assertIsNone(self.claim(second.task_id))
        with self.work() as work:
            self.assertEqual(work.preparations.get(second.task_id).error_code, "owner_inactive")
            self.assertIsNone(work.preparations.result(second.task_id, "chunk-0000"))


if __name__ == "__main__":
    unittest.main()
