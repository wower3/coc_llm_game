"""Real release, room-binding and lock-order checks in owned test tables."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
from threading import Barrier,Event
import unittest
from uuid import uuid4

import pymysql

from src_test.config.settings import load_settings
from src_test.domain.game.access import AccessDenied,Account,Principal
from src_test.domain.game.storage import SessionRecord
from src_test.domain.scenario.releases import ConfirmedScenario,CreateSessionRequest,ScenarioConflict
from src_test.infrastructure.database.migrations import PUBLICATION_MIGRATIONS as MIGRATIONS,PREPARATION_MIGRATIONS,MigrationRunner
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.service.scenario_service import ScenarioService
from src_test.service.session_service import SessionService
from tests.mysql_support import connection_attempts
from tests.release_fixtures import confirmed_bundle
from tests.test_mysql_turns import LostCommitResponse


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS")=="1","explicit MySQL integration opt-in required")
class MySQLReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.factory=staticmethod(connection_attempts(mysql_connection_factory(load_settings().database)))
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
        MigrationRunner(cls.factory,namespace=cls.namespace,migrations=PREPARATION_MIGRATIONS).apply()
        with cls.work() as work:
            work.sessions.add(SessionRecord(session_id="pre-upgrade",scenario_id="release_test",
                scenario_version="test-only",rules_version="test-only"))
            work.states.put("pre-upgrade","world","marker",{"retained":True})
            work.commit()
        cls.runner=MigrationRunner(cls.factory,namespace=cls.namespace,migrations=MIGRATIONS)
        cls.added=cls.runner.apply()

    @classmethod
    def work(cls):return MySQLUnitOfWork(cls.factory,namespace=cls.namespace)

    @classmethod
    def cleanup_namespace(cls):
        connection=cls.factory()
        try:
            for name in reversed(cls.names):
                if (not name.startswith(cls.namespace.prefix) or not re.fullmatch(
                    r"coc_test_[a-f0-9]{16}_(schema_migrations|sessions|state_records|game_events|outbox|users|auth_sessions|room_members|character_controls|turns|room_turns|confirmations|checks|jobs|preparation_tasks|preparation_results|scenario_releases|session_bindings)",name)):
                    raise RuntimeError("refusing cleanup outside owned test namespace")
                with connection.cursor() as cursor:cursor.execute("DROP TABLE IF EXISTS `"+name+"`")
            with connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) AS n FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() "
                    "AND TABLE_NAME IN ("+",".join(["%s"]*len(cls.names))+")",cls.names)
                if cursor.fetchone()["n"]:raise RuntimeError("release cleanup incomplete")
                print("B003 owned namespace cleanup: 0 tables remain",flush=True)
        finally:connection.close()

    def setUp(self):
        self.owner=Principal(user_id="release-owner-"+uuid4().hex)
        self.other=Principal(user_id="release-other-"+uuid4().hex)
        with self.work() as work:
            for actor in (self.owner,self.other):
                work.accounts.add(Account(user_id=actor.user_id,login=actor.user_id,password_hash="test-only"))
            work.commit()
        self.scenarios,self.rooms=ScenarioService(self.work),SessionService(self.work)
        self.bundle=confirmed_bundle()

    def request(self,key="request-1",version="test-1"):
        return CreateSessionRequest(request_id=key,scenario_id="release_protocol",scenario_version=version)

    def test_upgrade_actual_confirmed_sample_and_concurrent_import_and_creation(self):
        self.assertEqual(self.added,("0007_scenario_releases",))
        self.assertEqual(self.runner.apply(),())
        root=Path(__file__).resolve().parents[1]
        actual=ConfirmedScenario.model_validate_json((root/"scenarios/confirmed/cemetery_guardian_slice/0.1.0-draft.2/bundle.json").read_text(encoding="utf-8"))
        summary=self.scenarios.import_confirmed(self.owner,actual)
        self.assertEqual(summary.scope,"slice")
        with self.work() as work:
            stored=work.releases.by_id(summary.release_id)
            self.assertEqual(stored.bundle,actual)
            self.assertEqual(stored.bundle.confirmation.reviewer_reference,"project-owner-in-current-chat")
            self.assertEqual(stored.imported_by_user_id,self.owner.user_id)
            self.assertEqual(work.states.get("pre-upgrade","world","marker").payload,{"retained":True})
        barrier=Barrier(2)
        def publish():
            barrier.wait(timeout=10)
            return ScenarioService(self.work).import_confirmed(self.owner,self.bundle)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first,second=[f.result(timeout=180) for f in (pool.submit(publish),pool.submit(publish))]
        self.assertEqual(first,second)
        barrier=Barrier(2)
        def create():
            barrier.wait(timeout=10)
            return SessionService(self.work).create_from_release(self.owner,self.request())
        with ThreadPoolExecutor(max_workers=2) as pool:
            rooms=[f.result(timeout=180) for f in (pool.submit(create),pool.submit(create))]
        self.assertEqual(rooms[0].session_id,rooms[1].session_id)
        with self.work() as work:
            self.assertEqual(work.members.get(rooms[0].session_id,self.owner.user_id).role,"owner")
            self.assertEqual(work.session_bindings.get(rooms[0].session_id).release_id,first.release_id)

    def test_two_room_isolation_and_new_version_never_changes_old_binding(self):
        self.scenarios.import_confirmed(self.owner,self.bundle)
        first=self.rooms.create_from_release(self.owner,self.request())
        second=self.rooms.create_from_release(self.owner,self.request("request-2"))
        with self.work() as work:
            work.sessions.lock(first.session_id)
            work.states.put(first.session_id,"world","test",{"local":True})
            work.sessions.advance_version(first.session_id,0)
            work.commit()
        self.scenarios.import_confirmed(self.owner,confirmed_bundle("test-2"))
        self.assertEqual(self.rooms.scenario(self.owner,first.session_id).version,"test-1")
        replay=SessionService(self.work).create_from_release(self.owner,self.request())
        self.assertEqual((replay.session_id,replay.state_version),(first.session_id,1))
        with self.assertRaises(ScenarioConflict):self.rooms.create_from_release(self.owner,self.request(version="test-2"))
        with self.assertRaises(ScenarioConflict):self.scenarios.import_confirmed(self.owner,confirmed_bundle(title="changed"))
        with self.assertRaises(AccessDenied):self.rooms.create_from_release(self.other,self.request())
        with self.work() as work:
            self.assertIsNone(work.states.get(second.session_id,"world","test"))
            self.assertEqual(work.sessions.get(second.session_id).state_version,0)

    def test_lost_commit_responses_reuse_release_and_room_without_reset(self):
        def lost_work():return MySQLUnitOfWork(lambda:LostCommitResponse(self.factory()),namespace=self.namespace)
        with self.assertRaisesRegex(RuntimeError,"lost-commit-response"):
            ScenarioService(lost_work).import_confirmed(self.owner,self.bundle)
        summary=self.scenarios.import_confirmed(self.owner,self.bundle)
        self.assertEqual(len(self.scenarios.list(self.owner)),1)
        with self.assertRaisesRegex(RuntimeError,"lost-commit-response"):
            SessionService(lost_work).create_from_release(self.owner,self.request())
        room=self.rooms.create_from_release(self.owner,self.request())
        self.assertEqual(self.rooms.create_from_release(self.owner,self.request()),room)
        self.assertEqual(self.rooms.scenario(self.owner,room.session_id).release_id,summary.release_id)

    def test_late_binding_sql_failure_rolls_back_session_member_and_binding(self):
        self.scenarios.import_confirmed(self.owner,self.bundle)
        with self.work() as work:
            with work._connection.cursor() as cursor:
                cursor.execute(self.namespace.render("SELECT COUNT(*) AS n FROM coc_sessions"))
                before=cursor.fetchone()["n"]
        factory,namespace=self.factory,self.namespace
        class DuplicateBindingWork(MySQLUnitOfWork):
            def __enter__(inner):
                super().__enter__()
                add=inner.session_bindings.add
                def duplicate(row):
                    add(row)
                    add(row)
                inner.session_bindings.add=duplicate
                return inner
        with self.assertRaises(pymysql.IntegrityError):
            SessionService(lambda:DuplicateBindingWork(factory,namespace=namespace)).create_from_release(self.owner,self.request())
        with self.work() as work:
            self.assertIsNone(work.session_bindings.by_request(self.owner.user_id,"request-1"))
            with work._connection.cursor() as cursor:
                cursor.execute(self.namespace.render("SELECT COUNT(*) AS n FROM coc_sessions"))
                self.assertEqual(cursor.fetchone()["n"],before)
                cursor.execute(self.namespace.render("SELECT COUNT(*) AS n FROM coc_room_members WHERE user_id=%s"),(self.owner.user_id,))
                self.assertEqual(cursor.fetchone()["n"],0)
        room=self.rooms.create_from_release(self.owner,self.request())
        with self.work() as work:
            with work._connection.cursor() as cursor:
                cursor.execute(self.namespace.render("UPDATE coc_users SET active=FALSE WHERE user_id=%s"),(self.owner.user_id,))
            work.commit()
        with self.assertRaises(AccessDenied):self.rooms.create_from_release(self.owner,self.request())

    def test_room_replay_does_not_deadlock_against_normal_room_then_account_lock(self):
        self.scenarios.import_confirmed(self.owner,self.bundle)
        room=self.rooms.create_from_release(self.owner,self.request())
        room_locked,account_locked=Event(),Event()
        def normal_room_work():
            with self.work() as work:
                work.sessions.lock(room.session_id)
                room_locked.set()
                if not account_locked.wait(10):raise RuntimeError("creation account lock not observed")
                account=work.accounts.get(self.owner.user_id)
                return account.active
        factory,namespace=self.factory,self.namespace
        class ObserveAccountWork(MySQLUnitOfWork):
            def __enter__(inner):
                super().__enter__()
                get=inner.accounts.get
                def observe(user,**kwargs):
                    account=get(user,**kwargs)
                    if kwargs.get("for_update"):account_locked.set()
                    return account
                inner.accounts.get=observe
                return inner
        def replay():
            if not room_locked.wait(10):raise RuntimeError("normal room lock not observed")
            return SessionService(lambda:ObserveAccountWork(factory,namespace=namespace)).create_from_release(self.owner,self.request())
        with ThreadPoolExecutor(max_workers=2) as pool:
            normal=pool.submit(normal_room_work)
            created=pool.submit(replay)
            self.assertEqual(created.result(timeout=120).session_id,room.session_id)
            self.assertTrue(normal.result(timeout=120))


if __name__=="__main__":unittest.main()
