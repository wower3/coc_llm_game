"""Opt-in isolated 0008 persistence, concurrency and lost-commit-response checks."""

from concurrent.futures import ThreadPoolExecutor
import os
from threading import Barrier
import unittest
from unittest.mock import patch
from uuid import uuid4

from src_test.config.settings import load_settings
from src_test.domain.game.access import Account, Principal
from src_test.domain.scenario.authoring import ConfirmDraftRequest, EditDraftRequest, ForkDraftRequest, PublishDraftRequest
from src_test.domain.scenario.releases import CreateSessionRequest, ScenarioConflict
from src_test.infrastructure.database.authoring_repository import MySQLAuthoring
from src_test.infrastructure.database.migrations import MIGRATIONS, PUBLICATION_MIGRATIONS, MigrationRunner
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.service.authoring_service import AuthoringService
from src_test.service.session_service import SessionService
from tests.authoring_fixtures import mutation, prepared_draft
from tests.mysql_support import connection_attempts
from tests.test_mysql_turns import LostCommitResponse


@unittest.skipUnless(os.getenv('COC_RUN_MYSQL_TESTS')=='1','explicit MySQL integration opt-in required')
class MySQLAuthoringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.factory=staticmethod(connection_attempts(mysql_connection_factory(load_settings().database)))
        cls.namespace=RuntimeNamespace('coc_test_'+uuid4().hex[:16]+'_')
        cls.suffixes=('schema_migrations',)+tuple(t.suffix for m in MIGRATIONS for t in m.tables)
        cls.names=tuple(cls.namespace.table(s) for s in cls.suffixes)
        connection=cls.factory()
        try:
            with connection.cursor() as cursor:
                cursor.execute('SELECT COUNT(*) AS n FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() '
                    'AND TABLE_NAME IN ('+','.join(['%s']*len(cls.names))+')',cls.names)
                if cursor.fetchone()['n']:raise RuntimeError('namespace collision; ownership not acquired')
        finally:connection.close()
        cls.addClassCleanup(cls.cleanup_namespace)
        MigrationRunner(cls.factory,namespace=cls.namespace,migrations=PUBLICATION_MIGRATIONS).apply()
        cls.runner=MigrationRunner(cls.factory,namespace=cls.namespace)
        cls.added=cls.runner.apply()

    @classmethod
    def work(cls):return MySQLUnitOfWork(cls.factory,namespace=cls.namespace)

    @classmethod
    def cleanup_namespace(cls):
        connection=cls.factory()
        try:
            for suffix,name in reversed(tuple(zip(cls.suffixes,cls.names))):
                if name!=cls.namespace.table(suffix) or not name.startswith(cls.namespace.prefix):
                    raise RuntimeError('cleanup ownership mismatch')
                with connection.cursor() as cursor:cursor.execute('DROP TABLE IF EXISTS `'+name+'`')
            with connection.cursor() as cursor:
                cursor.execute('SELECT COUNT(*) AS n FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() '
                    'AND TABLE_NAME IN ('+','.join(['%s']*len(cls.names))+')',cls.names)
                if cursor.fetchone()['n']:raise RuntimeError('authoring cleanup incomplete')
            print('E002 owned namespace cleanup: 0 tables remain',flush=True)
        finally:connection.close()

    def setUp(self):
        self.owner=Principal(user_id='author-'+uuid4().hex)
        with self.work() as work:
            work.accounts.add(Account(user_id=self.owner.user_id,login=self.owner.user_id,password_hash='test-only'))
            work.commit()
        self.service=AuthoringService(self.work)
        self.request=prepared_draft(self.work,self.owner)
        self.view=self.service.create(self.owner,self.request)

    def confirmed(self):
        body=ConfirmDraftRequest(**mutation(self.view,'confirm',scope='slice',review_statement='Explicit protocol test action.'))
        return self.service.confirm(self.owner,self.view.draft_id,body)

    def test_upgrade_roundtrip_publish_and_derived_version_keep_original_room_binding(self):
        self.assertEqual(self.added,('0008_scenario_authoring',))
        self.assertEqual(self.runner.apply(),())
        self.assertEqual(AuthoringService(self.work).create(self.owner,self.request),self.view)
        confirmed=self.confirmed()
        publish=PublishDraftRequest(**mutation(confirmed,'publish',confirmation_id=confirmed.confirmation_id))
        published=AuthoringService(self.work).publish(self.owner,self.view.draft_id,publish)
        self.assertEqual(AuthoringService(self.work).publish(self.owner,self.view.draft_id,publish),published)
        rooms=SessionService(self.work)
        room=rooms.create_from_release(self.owner,CreateSessionRequest(request_id='room',
            scenario_id=published.scenario_id,scenario_version=published.version))
        fork=ForkDraftRequest(**mutation(published,'derive',new_version='next-version'))
        derived=self.service.fork(self.owner,published.draft_id,fork)
        self.assertEqual(self.service.fork(self.owner,published.draft_id,fork),derived)
        self.assertEqual((derived.status,derived.confirmation_id),('draft',None))
        self.assertEqual(rooms.scenario(self.owner,room.session_id).release_id,published.release_id)
        self.assertEqual(len(self.service.confirmations(self.owner,published.draft_id)),1)

    def test_concurrent_edit_has_one_winner_and_no_overwritten_revision(self):
        package=self.service.get(self.owner,self.view.draft_id).material.draft.package.model_dump(mode='json')
        gate=Barrier(2)
        def save(index):
            edited={**package,'title':'edit-'+str(index)}
            body=EditDraftRequest(**mutation(self.view,'edit-'+str(index),package=edited))
            gate.wait(timeout=10)
            try:return AuthoringService(self.work).edit(self.owner,self.view.draft_id,body).revision
            except ScenarioConflict:return 'conflict'
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(save,(1,2)))
        self.assertCountEqual(results,[1,'conflict'])
        self.assertEqual(len(self.service.revisions(self.owner,self.view.draft_id)),2)

    def test_publish_rollback_and_lost_commit_response_are_atomic_and_idempotent(self):
        confirmed=self.confirmed()
        body=PublishDraftRequest(**mutation(confirmed,'publish',confirmation_id=confirmed.confirmation_id))
        with patch.object(MySQLAuthoring,'save',side_effect=RuntimeError('explicit application failure')):
            with self.assertRaises(RuntimeError):self.service.publish(self.owner,self.view.draft_id,body)
        with self.work() as work:
            self.assertFalse(work.releases.list(self.owner.user_id))
            self.assertIsNone(work.authoring.receipt(self.owner.user_id,'publish'))
        def lossy():return MySQLUnitOfWork(lambda:LostCommitResponse(self.factory()),namespace=self.namespace)
        with self.assertRaises(RuntimeError):AuthoringService(lossy).publish(self.owner,self.view.draft_id,body)
        retried=AuthoringService(self.work).publish(self.owner,self.view.draft_id,body)
        self.assertEqual(retried.status,'published')
        with self.work() as work:self.assertEqual(len(work.releases.list(self.owner.user_id)),1)


if __name__=='__main__':unittest.main()
