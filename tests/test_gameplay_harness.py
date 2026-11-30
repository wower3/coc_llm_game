"""Opening and model-tool protocol checks; all AI replies/reviews are doubles."""
from copy import deepcopy
import json
import unittest

from src_test.domain.game.capabilities import GameplayOpening
from src_test.domain.game.access import AccessDenied
from src_test.domain.game.context import RuntimeRecordQuery,ContextRecordUnavailable
from src_test.domain.game.opening import OpeningConflict
from src_test.service.opening_service import OpeningService
from src_test.service.harness.context_manager import ContextManager
from src_test.service.harness.director_actions import DirectorActions
from src_test.service.harness.director_runner import DirectorRunner
from src_test.service.harness.director_settlement import DirectorSettlement
from src_test.service.harness.narration_context import NarrationContextManager
from src_test.service.job_service import JobExecution,JobService
from src_test.service.check_service import CheckService
from tests.fakes_runtime import MemoryDatabase
from tests.context_fixtures import begin_director
from tests.director_fixtures import ScriptedDirectorModel,draft_data
from tests.opening_fixtures import NewOpeningRoom
from tests.settlement_fixtures import seed_settlement_rooms,TestReviewer,occurrence
from tests.check_fixtures import SequenceRandom
from tests.gameplay_capability_fixtures import enable_capabilities,capability_state,cash_step,quantity_step

class GameplayHarnessTests(unittest.TestCase):
    def setUp(self):
        self.db=MemoryDatabase()
        with self.db.work() as work:
            self.owner,self.player,self.other=seed_settlement_rooms(work)
            enable_capabilities(work,self.owner)
            work.commit()
        claim=begin_director(self.db.work,self.player,'room-a',ttl=900)
        self.execution=JobExecution(JobService(self.db.work),claim)

    def run_model(self,replies):
        model=ScriptedDirectorModel(replies,database=self.db)
        rng=SequenceRandom(1,1)
        actions=DirectorActions(self.db.work,checks=CheckService(self.db.work,random_below=rng))
        result=DirectorRunner(self.db.work,model,actions=actions).run(self.execution)
        return result,model,rng

    def test_tool_aliases_purchase_and_gift_are_reviewed_then_applied_once(self):
        split=quantity_step()
        gift=dict(kind='transfer_item',item_id='purchase',expected_holder=dict(kind='character',id='actor-a'),
                  destination=dict(kind='npc',id='npc-1'),evidence=split['evidence'])
        steps=[occurrence('fact',None),cash_step(),split,gift]
        response=dict(tool_calls=[dict(id='propose',name='propose_settlement',arguments=dict(steps=steps))])
        result,_,_=self.run_model([response,dict(content=json.dumps(draft_data(),ensure_ascii=False))])
        self.assertEqual(result.status,'draft_ready')
        with self.db.work() as work:
            self.assertEqual(work.states.get('room-a','inventory','stock').payload['quantity'],3)
            self.assertEqual(work.states.get('room-a','gameplay','current').payload['accounts'][0]['cents'],2000)
        service=DirectorSettlement(self.db.work,reviewer=TestReviewer(self.db))
        receipt=service.submit(self.execution)
        self.assertEqual(service.submit(self.execution),receipt)
        with self.db.work() as work:
            split_id=next(s.new_item_id for s in receipt.proposal.steps if s.kind=='transfer_quantity')
            self.assertNotEqual(split_id,'purchase')
            self.assertTrue(split_id.startswith('inventory-'))
            self.assertEqual(work.states.get('room-a','inventory',split_id).payload['holder'],dict(kind='npc',id='npc-1'))
            self.assertEqual(work.states.get('room-a','inventory','stock').payload['quantity'],2)
            self.assertEqual(work.states.get('room-a','gameplay','current').payload['accounts'][0]['cents'],1800)

    def test_model_opportunity_binding_blocks_new_key_without_reroll(self):
        args=dict(action_key='first',opportunity_id='once_check',plan=dict(kind='percentile',field=dict(kind='luck',key='luck')))
        calls=[dict(tool_calls=[dict(id='first',name='calculate_check',arguments=args)]),
               dict(tool_calls=[dict(id='second',name='calculate_check',arguments={**args,'action_key':'second'})]),
               dict(content=json.dumps(draft_data(),ensure_ascii=False))]
        result,model,rng=self.run_model(calls)
        self.assertEqual(result.status,'draft_ready')
        self.assertEqual(rng.calls,2)
        self.assertIn('rejected',model.requests[2][-1]['content'])
        with self.db.work() as work:
            self.assertEqual(len(work.checks.for_turn('room-a',result.turn_id)),1)
            self.assertEqual(work.checks.for_turn('room-a',result.turn_id)[0].request.opportunity_id,'once_check')

    def test_director_context_and_independent_read_scope_show_prepared_capabilities(self):
        manager=ContextManager(self.db.work)
        frame=manager.build(self.execution.claim)
        metadata=frame.data['runtime_confirmed']['gameplay_capabilities']
        self.assertTrue(metadata['enabled'])
        self.assertIn('once_check',metadata['opportunity_ids'])
        result=manager.query(self.execution.claim,frame.binding,RuntimeRecordQuery(
            collection='opportunity',record_id='night_check'))
        self.assertTrue(result.data['value']['available'])
        clock=manager.query(self.execution.claim,frame.binding,RuntimeRecordQuery(
            collection='gameplay',record_id='current',field_path=('clock',)))
        self.assertEqual(clock.data['value']['night_start'],1080)
        with self.assertRaises(ContextRecordUnavailable):
            manager.query(self.execution.claim,frame.binding,RuntimeRecordQuery(collection='gameplay',record_id='foreign-record'))

    def test_narrator_receives_only_approved_text_and_cannot_read_wallets(self):
        arguments=dict(steps=[occurrence('fact',None),cash_step()],disclosures=[
            dict(text='Approved public fixture.',character_ids=['actor-a'],source_event_ids=['fact'])])
        result,_,_=self.run_model([dict(tool_calls=[dict(id='propose',name='propose_settlement',arguments=arguments)]),
                                  dict(content=json.dumps(draft_data(),ensure_ascii=False))])
        self.assertEqual(result.status,'draft_ready')
        DirectorSettlement(self.db.work,reviewer=TestReviewer(self.db)).submit(self.execution)
        jobs=JobService(self.db.work)
        with self.db.work() as work:job=work.jobs.for_turn('room-a',result.turn_id,'narration')
        claim=jobs.claim('room-a',job.job_id,worker_id='test-narration',ttl_seconds=900)
        narrator=NarrationContextManager(self.db.work)
        frame=narrator.build(claim,character_ids=('actor-a',))
        body=json.dumps(frame.data)
        self.assertIn('Approved public fixture.',body)
        self.assertNotIn('player_cash',body)
        self.assertNotIn('night_check',body)
        with self.assertRaises(AccessDenied):narrator.invoke(claim,frame.binding,'runtime_record',dict(collection='gameplay',record_id='current'))
        with self.assertRaises(AccessDenied):ContextManager(self.db.work).build(claim)

class GameplayOpeningTests(unittest.TestCase):
    def test_explicit_opening_preserves_legacy_shape_and_hides_configuration_from_players(self):
        db=MemoryDatabase();f=NewOpeningRoom(db.work);self.addCleanup(f.client.close)
        self.assertNotIn('gameplay',f.spec.model_dump(mode='json'))
        old=f.prepare()
        profile=capability_state(f.character,'guardian','ex_arrival').model_dump(include={'clock','accounts','opportunities'})
        f.spec=f.spec.model_copy(update={'gameplay':GameplayOpening.model_validate(profile)})
        new=f.prepare()
        self.assertNotEqual(old.content_hash,new.content_hash)
        self.assertEqual(f.initialize().status_code,200)
        with db.work() as work:
            value=work.states.get(f.room,'gameplay','current').payload
            self.assertEqual(value['accounts'][0]['cents'],2000)
        after=deepcopy(db.data);self.assertEqual(f.initialize().status_code,200);self.assertEqual(db.data,after)
        forbidden=f.client.get(f.path+'/opening/plans/'+new.plan_id,headers=f.player_headers)
        self.assertEqual(forbidden.status_code,403)
        turn=f.submit()
        self.assertEqual(turn.status_code,202)
        self.assertNotIn('accounts',turn.text);self.assertNotIn('night_start',turn.text)

    def test_unbound_opportunity_source_and_unknown_wallet_holder_fail_preparation(self):
        db=MemoryDatabase();f=NewOpeningRoom(db.work);self.addCleanup(f.client.close)
        base=capability_state(f.character,'guardian','ex_arrival').model_dump(include={'clock','accounts','opportunities'})
        for mode in ('source','holder'):
            values=deepcopy(base)
            if mode=='source':values['opportunities'][0]['source_refs']=['missing']
            else:values['accounts'][0]['holder']['id']='foreign-character'
            f.spec=f.spec.model_copy(update={'gameplay':GameplayOpening.model_validate(values)})
            with self.subTest(mode=mode),self.assertRaises(OpeningConflict):f.prepare()
        with db.work() as work:
            self.assertIsNone(work.states.get(f.room,'gameplay','current'))

if __name__=='__main__':unittest.main()
