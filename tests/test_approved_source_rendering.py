"""Default rendering copies only approved Director text with zero extra model calls."""

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from pydantic import ValidationError

from src_test.adapter.runtime_services import assemble_harness
from src_test.config.settings import load_settings
from src_test.domain.game.narration_work import NarrationConflict,NarrationLimits,NarrationWork
from src_test.service.harness.narration_runner import NarrationRunner,work_id
from src_test.service.job_service import JobExecution,JobService
from src_test.service.session_service import SessionService
from tests.director_fixtures import ScriptedDirectorModel
from tests.narration_fixtures import memory_context


class ApprovedSourceRenderingTests(unittest.TestCase):
    def setUp(self):
        self.db,self.owner,self.player,_,self.execution,self.receipt=memory_context()
        self.models=(ScriptedDirectorModel([]),ScriptedDirectorModel([]))

    def runner(self,**options):return NarrationRunner(self.db.work,*self.models,**options)

    def record(self):
        return NarrationWork.model_validate(self.db.data['states'][('room-a','director',work_id(self.execution.claim.turn_id))].payload)

    def test_default_copies_director_approved_text_without_model_calls_or_review_metadata(self):
        before=deepcopy(self.db.data['events']);version=self.db.data['sessions']['room-a'].state_version
        result=self.runner().run(self.execution)
        self.assertEqual(result.status,'completed')
        self.assertEqual(result.fallback_groups,0)
        self.assertEqual([m.calls for m in self.models],[0,0])
        self.assertEqual(self.record().reserved_calls,0)
        self.assertEqual(self.record().groups[0].status,'approved_source')
        self.assertIsNone(self.record().groups[0].error_code)
        messages=list(self.db.data['outbox'].values())
        self.assertEqual(messages[0].payload['text'],self.receipt.proposal.disclosures[0].text)
        self.assertEqual(messages[0].audience,(self.player.user_id,))
        self.assertEqual(set(messages[0].payload),{'schema_version','turn_id','state_version','text'})
        self.assertEqual(self.db.data['events'],before)
        self.assertEqual(self.db.data['sessions']['room-a'].state_version,version)

    def test_two_disclosures_preserve_order_and_exact_content(self):
        disclosures=[{'text':s,'character_ids':['actor-a'],'source_event_ids':['current-private-event-id']}
            for s in ('  第一项批准文本。','第二项\n批准文本。')]
        self.db,_,_,_,self.execution,self.receipt=memory_context(disclosures=disclosures)
        expected='\n\n'.join(d.text for d in self.receipt.proposal.disclosures)
        self.runner().run(self.execution)
        self.assertEqual(list(self.db.data['outbox'].values())[0].payload['text'],expected)

    def test_completed_rendering_is_idempotent_without_duplicate_publication(self):
        runner=self.runner();first=runner.run(self.execution)
        again=runner.run(self.execution)
        self.assertEqual(first,again)
        self.assertEqual(len(self.db.data['outbox']),1)
        self.assertEqual(sum(j.kind=='publication' for j in self.db.data['jobs'].values()),1)
        self.assertEqual([m.calls for m in self.models],[0,0])

    def test_crash_after_preparing_text_can_resume_without_generation(self):
        runner=self.runner();runner._finish=lambda *args:(_ for _ in ()).throw(RuntimeError('controlled process loss'))
        with self.assertRaises(RuntimeError):runner.run(self.execution)
        self.assertEqual(self.record().groups[0].status,'approved_source')
        self.assertEqual(len(self.db.data['outbox']),0)
        expired=self.execution.claim.lease_until
        self.db.clock=lambda:expired
        claim=JobService(self.db.work).claim('room-a',self.execution.claim.job_id,worker_id='source-takeover',ttl_seconds=900)
        self.execution=JobExecution(JobService(self.db.work),claim)
        self.assertEqual(self.runner().run(self.execution).status,'completed')
        self.assertEqual(len(self.db.data['outbox']),1)
        self.assertEqual(self.record().reserved_calls,0)

    def test_render_mode_cannot_silently_change_an_existing_work_profile(self):
        self.runner(render_mode='model_rewrite')._start(self.execution)
        with self.assertRaises(NarrationConflict):self.runner().run(self.execution)
        self.assertEqual(len(self.db.data['outbox']),0)

    def test_revoked_recipient_prevents_output_even_without_second_review_call(self):
        runner=self.runner();finish=runner._finish
        def revoke(*args):
            SessionService(self.db.work).remove_member(self.owner,'room-a',self.player.user_id)
            return finish(*args)
        runner._finish=revoke
        result=runner.run(self.execution)
        self.assertEqual((result.status,result.error_code),('stopped','recipient_unavailable'))
        self.assertEqual(len(self.db.data['outbox']),0)

    def test_long_source_is_held_instead_of_truncated(self):
        self.db,_,_,_,self.execution,_=memory_context(disclosures=[{'text':'批准文本。'*60,
            'character_ids':['actor-a'],'source_event_ids':['current-private-event-id']}])
        result=self.runner(limits=NarrationLimits(max_output_chars=100)).run(self.execution)
        self.assertEqual(result.status,'needs_evidence')
        self.assertEqual(len(self.db.data['outbox']),0)
        self.assertEqual([m.calls for m in self.models],[0,0])

    def test_empty_source_finishes_without_placeholder_or_publication(self):
        self.db,_,_,_,self.execution,_=memory_context(disclosures=[])
        result=self.runner().run(self.execution)
        self.assertEqual((result.status,result.message_ids),('completed',()))
        self.assertEqual(len(self.db.data['outbox']),0)

    def test_settings_and_official_assembly_default_to_source_with_explicit_rewrite_option(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'missing.env'
            default=load_settings(path,environ={})
            self.assertEqual(default.narration_render_mode,'approved_source')
            harness=assemble_harness(self.db.work,default,director_model=self.models[0],review_model=self.models[1],
                narration_model=self.models[0],output_model=self.models[1])
            self.assertEqual(harness.narrator.render_mode,'approved_source')
            explicit=load_settings(path,environ={'COC_NARRATION_RENDER_MODE':'model_rewrite'})
            self.assertEqual(explicit.narration_render_mode,'model_rewrite')
            with self.assertRaises(ValueError):replace(default,narration_render_mode='unknown')
            with self.assertRaises(ValueError):load_settings(path,environ={'COC_NARRATION_RENDER_MODE':'unknown'})

    def test_tampered_or_unapproved_receipt_cannot_be_rendered(self):
        key=(self.receipt.session_id,self.receipt.receipt_id)
        row=self.db.data['events'][key]
        payload=deepcopy(row.payload)
        payload['review']['verdict']='reject'
        self.db.data['events'][key]=row.model_copy(update={'payload':payload})
        with self.assertRaises(ValidationError):self.runner().run(self.execution)
        self.assertEqual(len(self.db.data['outbox']),0)
        self.assertEqual([m.calls for m in self.models],[0,0])

    def test_receipt_version_mismatch_is_not_published(self):
        key=(self.receipt.session_id,self.receipt.receipt_id)
        row=self.db.data['events'][key]
        payload=deepcopy(row.payload);payload['state_version']+=1
        self.db.data['events'][key]=row.model_copy(update={'payload':payload})
        with self.assertRaises(ValidationError):self.runner().run(self.execution)
        self.assertEqual(len(self.db.data['outbox']),0)

    def test_formal_new_room_worker_uses_default_source_after_director_and_review(self):
        from tests.opening_fixtures import NewOpeningRoom
        from tests.reply_fixtures import reply_models
        from tests.fakes_runtime import MemoryDatabase
        db=MemoryDatabase();f=NewOpeningRoom(db.work)
        try:
            f.prepare();self.assertEqual(f.initialize().status_code,200)
            models=reply_models(f,{},database=db)
            with tempfile.TemporaryDirectory() as folder:
                config=load_settings(Path(folder)/'missing.env',environ={})
            harness=assemble_harness(db.work,config,director_model=models[0],review_model=models[1],
                narration_model=models[2],output_model=models[3],director_semantic_version=4)
            body={'command_id':'source-formal-command','expected_state_version':1,'message':'请核对当前已知进度。'}
            path=f.path+'/characters/'+f.character+'/commands'
            response=f.client.post(path,headers=f.player_headers,json=body)
            self.assertEqual(response.status_code,202)
            executor=harness.executor(worker_id='source-formal-worker')
            self.assertTrue(executor.run_once());self.assertTrue(executor.run_once())
            self.assertEqual([m.calls for m in models],[2,1,0,0])
            messages=list(db.data['outbox'].values());self.assertEqual(len(messages),1)
            with db.work() as work:
                receipts=[e for e in work.events.list(f.room,limit=1000) if e.payload.get('record_type')=='settlement_receipt']
            expected='\n\n'.join(d['text'] for d in receipts[-1].payload['proposal']['disclosures'])
            self.assertEqual(messages[0].payload['text'],expected)
            status=f.client.get(f.path+'/turns/'+response.json()['turn_id'],headers=f.player_headers).json()
            self.assertEqual((status['status'],status['processing']['publication']),('completed','queued'))
            replay=f.client.post(path,headers=f.player_headers,json=body)
            self.assertEqual(replay.status_code,202)
            self.assertEqual(replay.json()['turn_id'],response.json()['turn_id'])
            self.assertEqual([m.calls for m in models],[2,1,0,0])
            self.assertEqual(len(db.data['outbox']),1)
        finally:f.client.close()
