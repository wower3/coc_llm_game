"""Opt-in committed snapshot/authorization boundary in one owned SQL namespace."""
import json,os,unittest
import pymysql
from hashlib import sha256
from pathlib import Path
from time import monotonic

from src_test.config.settings import load_settings
from src_test.domain.game.access import Account,CharacterControl,Member,Principal,AccessDenied
from src_test.domain.game.storage import SessionRecord,TransactionStateError
from src_test.infrastructure.database.connection_pool import ConnectionPool
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.infrastructure.database.read_snapshot import MySQLReadUnitOfWork
from src_test.service.session_service import SessionService
from tests import test_mysql_director as fixture


@unittest.skipUnless(os.getenv('COC_RUN_MYSQL_TESTS')=='1','explicit owned SQL opt-in required')
class MySQLReadSnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.started=monotonic();cls.completed=set()
        paths=('src_test/infrastructure/database/read_snapshot.py','src_test/infrastructure/database/unit_of_work.py',
            'src_test/infrastructure/database/access_repository.py',
            'src_test/infrastructure/database/release_repository.py',
            'src_test/infrastructure/database/runtime_repository.py','src_test/service/session_service.py',
            'tests/test_mysql_read_snapshot.py')
        cls.hashes={p:sha256(Path(p).read_bytes()).hexdigest() for p in paths}
        fixture.MySQLDirectorTests.setUpClass.__func__(cls)
        cls.pool=ConnectionPool(mysql_connection_factory(load_settings().database),size=2)
        cls.addClassCleanup(cls.pool.close)
        target=os.getenv('COC_D006_SNAPSHOT_REPORT_PATH')
        if target:
            path=cls.report_path(target)
            path.with_suffix('.ownership.json').write_text(json.dumps({'namespace':cls.namespace.prefix,
                'tables':cls.names,'purpose':'D006_owned_snapshot_boundary'}),encoding='utf-8')

    @classmethod
    def report_path(cls,value):
        path=Path(value).resolve()
        if not path.is_relative_to((Path.cwd()/'.local/agent_evaluations').resolve()):raise ValueError('private report required')
        path.parent.mkdir(parents=True,exist_ok=True)
        return path

    @classmethod
    def cleanup_namespace(cls):
        fixture.MySQLDirectorTests.cleanup_namespace.__func__(cls)
        if os.getenv('COC_D006_SNAPSHOT_REPORT_PATH'):
            with cls.report_path(os.environ['COC_D006_SNAPSHOT_REPORT_PATH']).open('x',encoding='utf-8') as file:
                json.dump({'verification':'D006_owned_SQL_snapshot_authorization_boundary',
                    'result':'passed' if cls.completed=={'shared_lock','snapshot'} else 'failed_before_completion',
                    'provider_calls':0,'production_namespace_written':False,'http_or_browser_verified':False,
                    'owned_namespace_remaining':0,'elapsed_seconds':round(monotonic()-cls.started,3),
                    'source_sha256':cls.hashes},file,indent=2)

    @classmethod
    def work(cls):return MySQLUnitOfWork(cls.pool,namespace=cls.namespace)

    @classmethod
    def read(cls):return MySQLReadUnitOfWork(cls.pool,namespace=cls.namespace)

    def test_shared_authority_lock_allows_readers_and_blocks_exclusive_upgrade(self):
        user='shared-lock-user'
        with self.work() as work:
            work.accounts.add(Account(user_id=user,login=user,password_hash='test-unused'))
            work.commit()
        with self.work() as first:
            self.assertTrue(first.accounts.get(user).active)
            with self.work() as second:
                self.assertTrue(second.accounts.get(user).active)
                # A separate connection is required while both pool leases are held.
                with MySQLUnitOfWork(self.factory,namespace=self.namespace) as writer:
                    with writer._connection.cursor() as cursor:
                        cursor.execute('SET SESSION innodb_lock_wait_timeout=1')
                    with self.assertRaises(pymysql.OperationalError) as caught:
                        writer.accounts.get(user,for_update=True)
                    self.assertEqual(caught.exception.args[0],1205)
        # Both shared readers have ended; a fresh transaction can now write-lock.
        with self.work() as writer:
            self.assertTrue(writer.accounts.get(user,for_update=True).active)
        type(self).completed.add('shared_lock')

    def test_uncommitted_write_never_leaks_and_new_snapshot_enforces_committed_revocation(self):
        actor=Principal(user_id='snapshot-user');room='snapshot-room'
        with self.work() as work:
            work.accounts.add(Account(user_id=actor.user_id,login='snapshot-user',password_hash='test-unused'))
            work.sessions.add(SessionRecord(session_id=room,scenario_id='test',scenario_version='1',rules_version='test',state_version=1))
            work.members.save(Member(session_id=room,user_id=actor.user_id,role='owner'))
            work.controls.add(CharacterControl(session_id=room,character_id='actor',controller_user_id=actor.user_id))
            work.commit()
        with self.work() as writer:
            writer.sessions.lock(room);writer.sessions.advance_version(room,1)
            writer.members.save(Member(session_id=room,user_id=actor.user_id,role='owner',active=False))
            with self.read() as snapshot:
                SessionService.require_actor(snapshot,actor,room,'actor')
                self.assertEqual(snapshot.sessions.get(room).state_version,1)
                writer.commit()
                self.assertTrue(snapshot.members.get(room,actor.user_id).active)
                # This is a fresh SQL SELECT, not the transaction-local row map.
                self.assertEqual(len(snapshot.members.list(room)),1)
                self.assertEqual(snapshot.sessions.get(room).state_version,1)
        with self.read() as snapshot:
            with self.assertRaises(AccessDenied):SessionService.require_actor(snapshot,actor,room,'actor')
            self.assertEqual(snapshot.sessions.get(room).state_version,2)
        with self.read() as snapshot:
            with self.assertRaises(TransactionStateError):snapshot.sessions.advance_version(room,2)
        # The most recently returned healthy snapshot connection is reused here.
        with self.work() as writer:
            writer.sessions.lock(room);writer.sessions.advance_version(room,2);writer.commit()
        with self.read() as snapshot:
            # Bypass the repository adapter only to prove the DB's second guard.
            with self.assertRaises(Exception) as caught:
                with snapshot._connection.connection.cursor() as cursor:
                    cursor.execute('UPDATE `'+self.namespace.table('sessions')+'` SET state_version=99 WHERE session_id=%s',(room,))
            self.assertEqual(caught.exception.args[0],1792)
        with self.work() as writer:
            writer.sessions.lock(room)
            self.assertEqual(writer.sessions.get(room).state_version,3)
            writer.sessions.advance_version(room,3);writer.commit()
        with self.read() as snapshot:self.assertEqual(snapshot.sessions.get(room).state_version,4)
        type(self).completed.add('snapshot')
