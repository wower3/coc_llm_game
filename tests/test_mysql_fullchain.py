"""Opt-in actual owned SQL + HTTP + native JS recovery; models remain doubles."""
import json
import os
from pathlib import Path
import shutil
from hashlib import sha256
from time import monotonic
import unittest
from uuid import uuid4
from src_test.config.settings import load_settings
from src_test.domain.game.access import Member
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.infrastructure.database.connection_pool import ConnectionPool
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.read_snapshot import MySQLReadUnitOfWork
from src_test.service.auth_service import AuthService
from src_test.service.session_service import SessionService
from tests import test_mysql_director as sql_fixture
from tests.fullchain_support import fullchain_app,live_app
from tests.settlement_fixtures import seed_settlement_rooms
from tests.test_fullchain import node_client
from tests.latency_support import LatencyTrace,TimedHTTP


@unittest.skipUnless(os.getenv('COC_RUN_MYSQL_TESTS')=='1' and shutil.which('node'), 'explicit MySQL / Node opt-in required')
class MySQLFullchainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.started_at=monotonic()
        cls.trace=LatencyTrace()
        cls.observers=[]
        paths=('tests/test_mysql_fullchain.py','tests/fullchain_support.py','tests/js/fullchain_client.mjs',
            'src_test/infrastructure/database/connection_pool.py','src_test/infrastructure/database/runtime_repository.py',
            'src_test/service/game_service.py','src_test/service/turn_service.py','src_test/service/entry_service.py',
            'src_test/service/settlement_service.py','src_test/service/check_service.py',
            'src_test/infrastructure/database/access_repository.py',
            'src_test/infrastructure/database/release_repository.py','tests/latency_support.py','tests/presentation_fixtures.py',
            'src_test/infrastructure/database/read_snapshot.py','src_test/service/feed_service.py',
            'src_test/adapter/runtime_services.py','src_test/service/session_service.py','src_test/domain/game/history_view.py',
            'src_test/front/runtime/history-client.mjs','src_test/front/runtime/history-view.mjs',
            'src_test/front/runtime/read-retry-api.mjs',
            'src_test/infrastructure/database/job_repository.py','src_test/adapter/api/runtime_app.py',
            'src_test/front/runtime/effects-session.mjs','src_test/front/runtime/page-session.mjs')
        cls.source_hashes={p:sha256(Path(p).read_bytes()).hexdigest() for p in paths}
        sql_fixture.MySQLDirectorTests.setUpClass.__func__(cls)
        manifest=os.getenv('COC_D006_SQL_REPORT_PATH')
        if manifest:
            path=Path(manifest).resolve()
            if not path.is_relative_to((Path.cwd()/'.local/agent_evaluations').resolve()):raise ValueError('private report path required')
            path.parent.mkdir(parents=True,exist_ok=True)
            path.with_suffix('.ownership.json').write_text(json.dumps({'namespace':cls.namespace.prefix,
                'tables':cls.names,'purpose':'D006_owned_SQL_fullchain'}),encoding='utf-8')
        # Long migration/cleanup policies must never leak into HTTP business I/O.
        business_factory=mysql_connection_factory(load_settings().database)
        cls.pool=ConnectionPool(cls.trace.factory(business_factory,cls.namespace))
        cls.addClassCleanup(cls.pool.close)
    @classmethod
    def work(cls):
        return MySQLUnitOfWork(cls.pool,namespace=cls.namespace)
    @classmethod
    def read(cls):
        return MySQLReadUnitOfWork(cls.pool,namespace=cls.namespace)
    @classmethod
    def cleanup_namespace(cls):
        sql_fixture.MySQLDirectorTests.cleanup_namespace.__func__(cls)
        if os.getenv('COC_D006_SQL_REPORT_PATH'):
            target=Path(os.environ['COC_D006_SQL_REPORT_PATH']).resolve()
            if not target.is_relative_to((Path.cwd()/'.local/agent_evaluations').resolve()):raise ValueError('private report path required')
            target.parent.mkdir(parents=True,exist_ok=True)
            result=getattr(cls,'report_result',{'verification':'D006_actual_owned_SQL_HTTP_native_JS_reconstruction',
                'result':'failed_before_completion','provider_calls':0,'production_namespace_written':False})
            with target.open('x',encoding='utf-8') as file:json.dump({**result,'owned_namespace_remaining':0,
                'elapsed_seconds':round(monotonic()-cls.started_at,3),'source_sha256':cls.source_hashes,
                'business_connection_policy':{'connect_seconds':5,'read_seconds':10,'write_seconds':10,
                    'outer_retry':False,'production_factory_defaults':True},
                'setup_and_cleanup_factory':'existing_owned_fixture_long_timeouts_and_connect_retries',
                'projection_policy':'one_committed_read_only_snapshot;fresh_write_authorization_for_offer_and_ack',
                'live_feed_transport':'history_poll_with_fresh_offer_and_ack',
                'condition_wait_seconds':240,'native_client_process_timeout_seconds':480,
                'timings':cls.trace.summary(),**cls.trace.transaction_report(),
                'worker_error_types':[error for observer in cls.observers for error in observer.worker.errors]},file,ensure_ascii=False,indent=2)
    def test_http_client_reconstruction_reuses_one_actual_sql_settlement(self):
        try:self.exercise()
        except Exception as error:
            type(self).report_result={'verification':'D006_actual_owned_SQL_HTTP_native_JS_reconstruction',
                'result':'failed_before_completion','provider_calls':0,'production_namespace_written':False,
                'error_type':type(error).__name__,'client_diagnostics':getattr(error,'safe_diagnostics',None)}
            raise
    def exercise(self):
        prefix=uuid4().hex[:12]+'-';room=prefix+'room-a'
        with self.work() as work:
            owner,_,_=seed_settlement_rooms(work,prefix=prefix,actual=True)
            binding=work.session_bindings.get(room);work.commit()
        passwords=ScryptPasswords();auth=AuthService(self.work,passwords)
        login=prefix+'ui';player=auth.provision(login,'owned-sql-ui-test-only')
        with self.work() as work:
            work.members.save(Member(session_id=room,user_id=player.user_id,role='player'));work.commit()
        SessionService(self.work).assign_character(owner,room,'actor-a',player.user_id)
        scenes={(binding.release_id,binding.bundle_hash,'loc_y'):'archive-interior'}
        observer=fullchain_app(self.work,passwords,scene_bindings=scenes,asynchronous=True,observe=self.trace.section,read_work_factory=self.read)
        self.observers.append(observer)
        with live_app(TimedHTTP(observer,self.trace)) as origin:
            config={'server':origin,'login':login,'password':'owned-sql-ui-test-only','room':room,'action':'play','expected_sanity':48,
                'timeout_ms':240000,'process_timeout_seconds':480,'async_executor':True,'poll_ms':2000}
            first=node_client(config);port=int(origin.rsplit(':',1)[-1])
        # New UoW leases may reuse physical pooled connections; rows are committed SQL.
        second_observer=fullchain_app(self.work,passwords,scene_bindings=scenes,faults=False,asynchronous=True,observe=self.trace.section,read_work_factory=self.read)
        self.observers.append(second_observer)
        with live_app(TimedHTTP(second_observer,self.trace),port=port) as same_origin:
            second=node_client({**config,'server':same_origin,'action':'read','metadata':first['metadata']})
        self.assertEqual((first['sanity'],first['story_items'],first['knowledge_items'],first['dice_effects']),
            (second['sanity'],second['story_items'],second['knowledge_items'],second['dice_effects']))
        self.assertEqual(set(observer.replaced),{'commands','confirmations','ack'})
        self.assertEqual(observer.worker.errors,[]);self.assertEqual(second_observer.worker.errors,[])
        with self.work() as work:
            checks=[c for e in work.events.list(room,limit=100) if e.payload.get('record_type')=='settlement_receipt'
                for c in work.checks.for_turn(room,e.turn_id)]
            messages=work.outbox.list(room,limit=100)
            self.assertEqual(len(checks),1);self.assertEqual(len(messages),1)
            self.assertEqual(checks[0].outcome.effect.after,48)
            self.assertEqual(work.jobs.for_turn(room,checks[0].turn_id,'publication').status,'succeeded')
            self.assertEqual(work.outbox.pending(room),())
        self.assertEqual(sum(m=='POST' and p.endswith('/commands') for m,p,_ in observer.requests),1)
        self.assertEqual(sum(m=='POST' and p.endswith('/confirmations') for m,p,_ in observer.requests),1)
        self.assertFalse(any(m=='POST' and p.endswith(('/commands','/confirmations')) for m,p,_ in second_observer.requests))
        type(self).report_result={'verification':'D006_actual_owned_SQL_HTTP_native_JS_reconstruction','provider_calls':0,
            'result':'passed','asynchronous_synthetic_worker':True,'client_request_timeout_seconds':15,'poll_ms':2000,
            'model_and_semantic_review':'explicit_doubles','server_storage':'actual_unique_owned_MySQL_namespace',
            'real_browser':False,'new_http_app_instances':2,'new_native_client_processes':2,'checks':1,'messages':1,
            'bounded_connection_pool':True,
            'sanity_before':50,'sanity_after':48,'controlled_post_success_503':['commands','confirmations','ack'],
            'command_posts':1,'confirmation_posts':1,'recovered_live_effect_groups':second['live_effect_groups'],
            'database_server_restarted':False,'production_deployment_verified':False}
