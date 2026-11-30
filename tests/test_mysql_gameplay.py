"""Opt-in isolated SQL transactions; synthetic policy and review fixtures only."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4
import os
import unittest

from src_test.domain.game.checks import CheckConflict,CheckRequest
from src_test.domain.game.contracts import PlayerCommand
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.service.check_service import CheckService
from src_test.service.turn_service import TurnService
from src_test.service.settlement_service import SettlementService
from src_test.service.opportunity_service import opportunity_status
from tests.check_fixtures import SequenceRandom
from tests.settlement_fixtures import seed_settlement_rooms,TestReviewer,proposal,occurrence
from tests.gameplay_capability_fixtures import enable_capabilities,cash_step,quantity_step,evidence
from tests import test_mysql_settlement as base
from tests.test_mysql_turns import LostCommitResponse

@unittest.skipUnless(os.getenv('COC_RUN_MYSQL_TESTS')=='1','explicit MySQL integration opt-in required')
class MySQLGameplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):base.MySQLSettlementTests.setUpClass.__func__(cls)
    @classmethod
    def cleanup_namespace(cls):base.MySQLSettlementTests.cleanup_namespace.__func__(cls)
    @classmethod
    def work(cls):return MySQLUnitOfWork(cls.factory,namespace=cls.namespace)

    def setUp(self):
        self.prefix=uuid4().hex[:12]+'-';self.room=self.prefix+'room-a'
        with self.work() as work:
            self.owner,self.player,self.other=seed_settlement_rooms(work,prefix=self.prefix)
            enable_capabilities(work,self.owner,self.room)
            work.commit()
        turns=TurnService(self.work)
        view=turns.submit(self.player,self.room,'actor-a',PlayerCommand(command_id='command',expected_state_version=3,message='SQL protocol fixture'))
        self.turn=turns.start(self.room,view.turn_id,expected_revision=view.revision)
        self.reviewer=TestReviewer()

    def settle(self,plan,factory=None):
        return SettlementService(factory or self.work,reviewer=self.reviewer).settle(self.player,self.room,self.turn.turn_id,
            execution_id=self.turn.execution_id,expected_revision=self.turn.revision,proposal=plan)

    def plan(self):
        return proposal(occurrence('fact',None),cash_step(),quantity_step(),
            dict(kind='set_condition',subject=dict(kind='character',id='actor-a'),condition='detained',
                 expected_present=False,present=True,until_elapsed=60,evidence=evidence()),
            dict(kind='advance_time',expected_elapsed=0,minutes=60,evidence=evidence()),version=3)

    def test_atomic_state_and_real_committed_lost_response_replay(self):
        def lost_work():return MySQLUnitOfWork(lambda:LostCommitResponse(self.factory()),namespace=self.namespace)
        plan=self.plan()
        with self.assertRaises(RuntimeError):self.settle(plan,lost_work)
        receipt=self.settle(plan)
        self.assertEqual(self.settle(plan),receipt)
        self.assertEqual(self.reviewer.calls,1)
        with self.work() as work:
            self.assertEqual([a['cents'] for a in work.states.get(self.room,'gameplay','current').payload['accounts']],[1800,200])
            self.assertEqual(work.states.get(self.room,'inventory','stock').payload['quantity'],2)
            self.assertEqual(work.states.get(self.room,'inventory','purchase').payload['quantity'],1)
            self.assertEqual(work.states.get(self.room,'world','current').payload['elapsed_minutes'],60)
            self.assertEqual(work.states.get(self.room,'character','actor-a').payload['current']['conditions'],[])
            self.assertEqual(work.sessions.get(self.prefix+'room-b').state_version,2)

    def test_two_connections_different_action_keys_only_one_can_use_opportunity(self):
        barrier=Barrier(2);rng=SequenceRandom(1,1)
        def calculate(key):
            barrier.wait(timeout=10)
            try:
                result=CheckService(self.work,random_below=rng).resolve(self.room,self.turn.turn_id,
                    execution_id=self.turn.execution_id,expected_revision=self.turn.revision,
                    request=CheckRequest(action_id=key,opportunity_id='once_check',plan=dict(kind='percentile',field=dict(kind='luck',key='luck'))))
                return ('passed',result.check_id)
            except CheckConflict:return ('exhausted',None)
        with ThreadPoolExecutor(max_workers=2) as executor:results=list(executor.map(calculate,('first','second')))
        self.assertEqual(sorted(r[0] for r in results),['exhausted','passed'])
        self.assertEqual(rng.calls,2)
        with self.work() as work:
            self.assertEqual(len(work.checks.for_turn(self.room,self.turn.turn_id)),1)
            self.assertEqual(opportunity_status(work,self.room,'actor-a','once_check')['used'],1)

    def test_real_rollback_prevents_partial_purchase_and_clock(self):
        class RefuseCommit:
            def __init__(self,connection):self.connection=connection
            def __getattr__(self,key):return getattr(self.connection,key)
            def commit(self):raise RuntimeError('explicit pre-commit failure')
        def failing():return MySQLUnitOfWork(lambda:RefuseCommit(self.factory()),namespace=self.namespace)
        with self.assertRaises(RuntimeError):self.settle(self.plan(),failing)
        with self.work() as work:
            self.assertEqual([a['cents'] for a in work.states.get(self.room,'gameplay','current').payload['accounts']],[2000,0])
            self.assertEqual(work.states.get(self.room,'inventory','stock').payload['quantity'],3)
            self.assertIsNone(work.states.get(self.room,'inventory','purchase'))
            self.assertEqual(work.states.get(self.room,'world','current').payload['elapsed_minutes'],0)
            self.assertEqual(work.sessions.get(self.room).state_version,3)

if __name__=='__main__':unittest.main()
