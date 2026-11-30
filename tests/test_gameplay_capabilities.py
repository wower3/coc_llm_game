from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from pydantic import ValidationError
from src_test.domain.game.access import AccessDenied
from src_test.domain.game.capabilities import Clock,GameplayState,GameplayError,GameplayOpening,TransferCash,SetCondition
from src_test.domain.game.checks import CheckConflict,CheckRequest
from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.opening import OpeningSpec
from src_test.domain.game.room_state import ItemHolder,StateInvariantError
from src_test.domain.game.settlement import ConstraintViolation,ReviewRejected
from src_test.service.check_service import CheckService
from src_test.service.settlement_service import SettlementService
from src_test.service.turn_service import TurnService
from src_test.service.opportunity_service import opportunity_status
from src_test.service.room_state_service import RoomStateService
from tests.fakes_runtime import MemoryDatabase,MemoryWork
from tests.check_fixtures import SequenceRandom
from tests.settlement_fixtures import seed_settlement_rooms,TestReviewer,occurrence,proposal
from tests.gameplay_capability_fixtures import enable_capabilities,evidence,cash_step,quantity_step

class GameplayCapabilityTests(unittest.TestCase):
    def setUp(self):
        self.db=MemoryDatabase()
        with self.db.work() as work:
            self.owner,self.player,self.other=seed_settlement_rooms(work)
            enable_capabilities(work,self.owner)
            work.commit()
        self.turns=TurnService(self.db.work)
        self.reviewer=TestReviewer(self.db)
        self.service=SettlementService(self.db.work,reviewer=self.reviewer)
        self.rng=SequenceRandom(*([1,1]*20))
        self.checks=CheckService(self.db.work,random_below=self.rng)
        self.index=0;self.begin()

    def begin(self):
        self.index+=1
        with self.db.work() as work:
            # These are state/check protocol tests, not publication tests.
            # Explicitly cancel unrelated queued output instead of bypassing its gate.
            if self.index>1:
                for job in work.jobs.for_turn_all('room-a',self.run.turn_id):
                    if job.kind in ('narration','publication') and job.status=='queued':
                        work.jobs.save(job.model_copy(update={'status':'cancelled','revision':job.revision+1}),expected_revision=job.revision)
                work.commit()
            self.version=work.sessions.get('room-a').state_version
        turn=self.turns.submit(self.player,'room-a','actor-a',PlayerCommand(
            command_id=f'command-{self.index}',expected_state_version=self.version,message='Explicit protocol action'))
        self.run=self.turns.start('room-a',turn.turn_id,expected_revision=turn.revision)

    def plan(self,*steps,checks=()):
        anchor=f'fact-{self.index}'
        steps=deepcopy(steps)
        for step in steps:
            for ref in step.get('evidence',[]):
                if ref==dict(kind='game_event',id='fact'):ref['id']=anchor
        return proposal(occurrence(anchor,None),*steps,checks=checks,version=self.version,key=f'plan-{self.index}')

    def settle(self,plan=None,service=None):
        return (service or self.service).settle(self.player,'room-a',self.run.turn_id,
            execution_id=self.run.execution_id,expected_revision=self.run.revision,proposal=plan or self.plan())

    def calculate(self,key='a',policy='once_check'):
        return self.checks.resolve('room-a',self.run.turn_id,execution_id=self.run.execution_id,
            expected_revision=self.run.revision,request=CheckRequest(action_id=key,opportunity_id=policy,
                plan=dict(kind='percentile',field=dict(kind='luck',key='luck'))))

    def current(self,namespace,key):
        with self.db.work() as work:return work.states.get('room-a',namespace,key).payload

    def advance(self,minutes,elapsed):
        return dict(kind='advance_time',expected_elapsed=elapsed,minutes=minutes,evidence=evidence())

    def test_cash_quantity_exchange_and_receipt_replay_conserve_resources(self):
        plan=self.plan(cash_step(),quantity_step())
        receipt=self.settle(plan);after=deepcopy(self.db.data)
        self.assertEqual(self.settle(plan),receipt)
        self.assertEqual(self.db.data,after)
        accounts=self.current('gameplay','current')['accounts']
        self.assertEqual([a['cents'] for a in accounts],[1800,200])
        self.assertEqual(self.current('inventory','stock')['quantity'],2)
        self.assertEqual(self.current('inventory','purchase')['quantity'],1)
        self.assertEqual(self.reviewer.calls,1)

    def test_failed_item_after_cash_prevents_all_changes_before_review(self):
        step=quantity_step();step['quantity']=4
        before=deepcopy(self.db.data)
        with self.assertRaises(ConstraintViolation):self.settle(self.plan(cash_step(),step))
        self.assertEqual(self.db.data,before);self.assertEqual(self.reviewer.calls,0)

    def test_insufficient_or_stale_cash_and_same_account_are_rejected(self):
        for changes in ({'cents':2001},{'expected_from_cents':1999},{'to_account':'player_cash'},
                        {'to_account':'unknown'}):
            step=cash_step();step.update(changes)
            with self.subTest(changes=changes),self.assertRaises(ConstraintViolation):self.settle(self.plan(step))
        self.assertEqual([a['cents'] for a in self.current('gameplay','current')['accounts']],[2000,0])

    def test_rejected_review_never_changes_cash_or_items(self):
        before=deepcopy(self.db.data)
        reject=SettlementService(self.db.work,reviewer=TestReviewer(self.db,verdict='reject'))
        with self.assertRaises(ReviewRejected):self.settle(self.plan(cash_step(),quantity_step()),reject)
        self.assertEqual(self.db.data,before)

    def test_write_failure_rolls_back_cash_items_and_receipt(self):
        # Inject at the final commit, after every operation, never during review.
        def fail_commit(work):raise RuntimeError('explicit commit failure')
        before=deepcopy(self.db.data)
        with patch.object(MemoryWork,'commit',fail_commit),self.assertRaises(RuntimeError):
            self.settle(self.plan(cash_step(),quantity_step()))
        self.assertEqual(self.db.data,before)

    def test_timed_condition_expires_at_game_time_and_preserves_baseline(self):
        step=dict(kind='set_condition',subject=dict(kind='character',id='actor-a'),condition='detained',
                  expected_present=False,present=True,until_elapsed=60,evidence=evidence())
        self.settle(self.plan(step,self.advance(59,0)))
        char=self.current('character','actor-a')
        self.assertIn('detained',char['current']['conditions'])
        baseline=deepcopy(char['baseline']);self.begin()
        self.settle(self.plan(self.advance(1,59)))
        char=self.current('character','actor-a')
        self.assertNotIn('detained',char['current']['conditions'])
        self.assertEqual(char['baseline'],baseline)
        self.assertEqual(self.current('gameplay','current')['timers'],[])

    def test_removed_timer_cannot_resurrect_condition(self):
        step=dict(kind='set_condition',subject=dict(kind='npc',id='npc-1'),condition='busy',
                  expected_present=False,present=True,until_elapsed=30,evidence=evidence())
        remove={**step,'expected_present':True,'present':False,'until_elapsed':None}
        self.settle(self.plan(step,remove,self.advance(60,0)))
        self.assertEqual(self.current('npc','npc-1')['conditions'],[])
        self.assertEqual(self.current('gameplay','current')['timers'],[])

    def test_clock_and_conditions_cannot_bypass_typed_operations(self):
        cases=[dict(kind='update_world',elapsed_minutes=60,evidence=evidence()),
            dict(kind='update_npc',npc_id='npc-1',location_id='loc_x',conditions=['invented'],evidence=evidence()),
            self.advance(10,1)]
        for step in cases:
            with self.subTest(step=step),self.assertRaises(ConstraintViolation):self.settle(self.plan(step))

    def test_other_character_conditions_and_inventory_are_denied(self):
        condition=dict(kind='set_condition',subject=dict(kind='character',id='actor-b'),condition='busy',
                       expected_present=False,present=True,evidence=evidence())
        item=quantity_step();item['expected_holder']=dict(kind='character',id='actor-b')
        for step in (condition,item):
            with self.subTest(step=step),self.assertRaises(AccessDenied):self.settle(self.plan(step))

    def test_once_opportunity_same_action_replays_new_key_cannot_reroll(self):
        first=self.calculate()
        self.assertEqual(self.calculate(),first)
        with self.assertRaises(CheckConflict):self.calculate('different')
        self.assertEqual(self.rng.calls,2)
        self.settle(self.plan(checks=[first.check_id]));self.begin()
        with self.assertRaises(CheckConflict):self.calculate('next-turn')

    def test_abandon_does_not_erase_attempted_opportunity(self):
        self.calculate()
        self.turns.abandon('room-a',self.run.turn_id,expected_revision=self.run.revision)
        self.begin()
        with self.assertRaises(CheckConflict):self.calculate('next-turn')

    def test_night_quota_crosses_midnight_and_new_night_becomes_available(self):
        first=self.calculate(policy='night_check')
        self.settle(self.plan(self.advance(120,0),checks=[first.check_id]));self.begin()
        with self.assertRaises(CheckConflict):self.calculate('after-midnight','night_check')
        self.settle(self.plan(self.advance(1440,120)));self.begin()
        second=self.calculate('next-night','night_check')
        self.assertNotEqual(first.check_id,second.check_id)
        self.assertEqual(self.rng.calls,4)

    def test_opportunity_counter_and_roll_rollback_together(self):
        before=deepcopy(self.db.data)
        with patch.object(MemoryWork,'commit',side_effect=RuntimeError('explicit commit failure')):
            with self.assertRaises(RuntimeError):self.calculate()
        self.assertEqual(self.db.data,before)
        self.assertIsNotNone(self.calculate())
        self.assertEqual(self.rng.calls,4)  # uncommitted random draws were never exposed

    def test_unknown_policy_is_rejected_before_randomness(self):
        with self.assertRaises(CheckConflict):self.calculate(policy='unknown')
        self.assertEqual(self.rng.calls,0)

    def test_daylight_is_not_a_new_night_opportunity(self):
        self.settle(self.plan(self.advance(600,0)));self.begin()
        with self.assertRaises(CheckConflict):self.calculate(policy='night_check')
        self.assertEqual(self.rng.calls,0)

    def test_status_query_agrees_with_consumed_opportunity(self):
        self.calculate()
        with self.db.work() as work:
            status=opportunity_status(work,'room-a','actor-a','once_check')
            self.assertEqual((status['used'],status['remaining'],status['available']),(1,0,False))

    def test_wrong_plan_cannot_consume_policy(self):
        request=CheckRequest(action_id='wrong',opportunity_id='once_check',plan=dict(kind='dice',expression='1d6'))
        with self.assertRaises(CheckConflict):self.checks.resolve('room-a',self.run.turn_id,
            execution_id=self.run.execution_id,expected_revision=self.run.revision,request=request)
        self.assertEqual(self.rng.calls,0)

    def test_committed_roll_lost_response_recovers_with_one_counter_use(self):
        original=MemoryWork.commit
        def lost(work):
            original(work)
            raise RuntimeError('explicit post-commit response loss')
        with patch.object(MemoryWork,'commit',lost),self.assertRaises(RuntimeError):self.calculate()
        result=self.calculate()
        self.assertEqual(self.rng.calls,2)
        with self.db.work() as work:
            self.assertEqual(len(work.checks.for_turn('room-a',self.run.turn_id)),1)
            status=opportunity_status(work,'room-a','actor-a','once_check')
            self.assertEqual(status['used'],1)
        self.assertIsNotNone(result.check_id)

    def test_committed_settlement_lost_response_recovers_without_second_transfer(self):
        original=MemoryWork.commit
        plan=self.plan(cash_step(),quantity_step())
        def lost(work):
            original(work)
            raise RuntimeError('explicit post-commit response loss')
        with patch.object(MemoryWork,'commit',lost),self.assertRaises(RuntimeError):self.settle(plan)
        committed=deepcopy(self.db.data)
        receipt=self.settle(plan)
        self.assertEqual(self.db.data,committed)
        self.assertEqual(self.reviewer.calls,1)
        self.assertEqual(receipt.state_version,self.version+1)

    def test_counter_usage_in_another_room_does_not_reduce_this_rooms_opportunity(self):
        with self.db.work() as work:
            row=work.states.get('room-a','gameplay','current')
            work.states.put('room-b','gameplay','current',row.payload)
            work.commit()
        self.calculate()
        with self.db.work() as work:
            status=opportunity_status(work,'room-b','actor-a','once_check')
            self.assertEqual((status['used'],status['remaining']),(0,1))

    def test_day_policy_renews_at_midnight_while_night_policy_does_not(self):
        first=self.calculate(policy='day_check')
        self.settle(self.plan(self.advance(120,0),checks=[first.check_id]));self.begin()
        second=self.calculate('next-day',policy='day_check')
        self.assertNotEqual(first.check_id,second.check_id)

    def test_clock_and_policy_definitions_cannot_change_after_opening(self):
        before=deepcopy(self.db.data)
        with self.assertRaises(StateInvariantError):
            with self.db.work() as work:
                editor=RoomStateService.for_initialization(work,self.owner,'room-a',expected_state_version=self.version)
                current=editor.gameplay()
                changed=current.value.model_copy(update={'opportunities':()})
                editor.put_gameplay(changed,expected_version=current.version)
                work.commit()
        self.assertEqual(self.db.data,before)

    def test_party_policy_is_shared_by_different_controllers(self):
        db=MemoryDatabase()
        with db.work() as work:
            owner,player,other=seed_settlement_rooms(work)
            enable_capabilities(work,owner,scope='party');work.commit()
        turns=TurnService(db.work);rng=SequenceRandom(1,1)
        for index,(actor,character) in enumerate(((player,'actor-a'),(other,'actor-b'))):
            view=turns.submit(actor,'room-a',character,PlayerCommand(command_id=f'party-{index}',expected_state_version=3,message='protocol'))
            turn=turns.start('room-a',view.turn_id,expected_revision=view.revision)
            request=CheckRequest(action_id=f'party-action-{index}',opportunity_id='once_check',
                                 plan=dict(kind='percentile',field=dict(kind='luck',key='luck')))
            if index:
                with self.assertRaises(CheckConflict):CheckService(db.work,random_below=rng).resolve('room-a',turn.turn_id,
                    execution_id=turn.execution_id,expected_revision=turn.revision,request=request)
            else:
                CheckService(db.work,random_below=rng).resolve('room-a',turn.turn_id,
                    execution_id=turn.execution_id,expected_revision=turn.revision,request=request)
                turns.abandon('room-a',turn.turn_id,expected_revision=turn.revision)
        self.assertEqual(rng.calls,2)

class GameplayContractTests(unittest.TestCase):
    def test_legacy_room_does_not_gain_new_operations_without_prepared_capabilities(self):
        db=MemoryDatabase()
        with db.work() as work:
            owner,player,_=seed_settlement_rooms(work);work.commit()
        turns=TurnService(db.work)
        view=turns.submit(player,'room-a','actor-a',PlayerCommand(command_id='legacy',expected_state_version=2,message='protocol'))
        turn=turns.start('room-a',view.turn_id,expected_revision=view.revision)
        plan=proposal(occurrence('fact',None),dict(kind='advance_time',expected_elapsed=0,minutes=1,evidence=evidence()))
        with self.assertRaises(ConstraintViolation) as error:
            SettlementService(db.work,reviewer=TestReviewer()).settle(player,'room-a',turn.turn_id,
                execution_id=turn.execution_id,expected_revision=turn.revision,proposal=plan)
        self.assertEqual(error.exception.code,'gameplay_not_enabled')
    def test_night_boundary_and_day_period_math(self):
        clock=Clock(start_minute=1380,night_start=1080,night_end=360)
        self.assertEqual(clock.period(0,'night'),clock.period(120,'night'))
        self.assertNotEqual(clock.period(0,'night'),clock.period(1440,'night'))
        self.assertNotEqual(clock.period(0,'day'),clock.period(120,'day'))
        with self.assertRaises(GameplayError):clock.period(600,'night')
        same_day=Clock(start_minute=100,night_start=60,night_end=180)
        self.assertEqual(same_day.period(0,'night'),'night:0')

    def test_invalid_clock_money_bool_and_expiry_are_rejected(self):
        with self.assertRaises(ValidationError):Clock(start_minute=0,night_start=60,night_end=60)
        data=cash_step();data['cents']=True
        with self.assertRaises(ValidationError):TransferCash.model_validate(data)
        with self.assertRaises(ValidationError):SetCondition(subject=ItemHolder(kind='location',id='loc_x'),
            condition='busy',present=True,expected_present=False,evidence=evidence())

if __name__=='__main__':unittest.main()
