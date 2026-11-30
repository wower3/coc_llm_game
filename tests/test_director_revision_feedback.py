"""Revision recovery through real Harness boundaries; all model judgments are doubles."""

from contextlib import ExitStack
import json
import unittest

from pydantic import ValidationError

from src_test.domain.game.director import DirectorRun
from src_test.domain.game.review import ReviewFeedback
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
from src_test.service.harness.director_actions import DirectorActions
from src_test.service.harness.director_runner import DirectorRunner, encoded, work_id
from src_test.service.harness.reviewed_director import ReviewedDirector
from src_test.service.harness.semantic_reviewer import SemanticReviewer
from src_test.service.job_service import JobExecution, JobService
from tests.director_fixtures import ScriptedDirectorModel, draft_data, seed_director
from tests.fakes_runtime import MemoryDatabase
from tests.model_transport_fixtures import native_reply, wire_client
from tests.review_fixtures import review_context, review_reply
from tests.test_director_actions import call, calculation, final
from tests.test_model_connection_retry import settings


def intent(text):
    return {'steps':[{'kind':'record_occurrence','value':{
        'event_id':'talk','category':'npc_statement','description':text,
        'evidence':[{'kind':'source_excerpt','id':'quote'}]}}],
        'disclosures':[{'text':text,'character_ids':['actor-a'],'source_event_ids':['talk']}]}


def user_data(messages, key):
    for message in reversed(messages):
        if message['role'] != 'user':continue
        data=json.loads(message['content'])
        if key in data:return data
    raise AssertionError('expected private Harness feedback missing')


class Conclusion:
    def __init__(self, *, old=False, pending_as_history=False):
        self.old,self.pending_as_history=old,pending_as_history

    def for_messages(self,messages):
        data=draft_data()
        if self.old:
            proposal_hash=user_data(messages,'review_feedback_not_history')['review_feedback_not_history']['proposal_hash']
        else:
            proposal_hash=next(json.loads(m['content'])['result']['proposal_hash']
                for m in reversed(messages) if m['role']=='tool' and
                'proposal_hash' in json.loads(m['content']).get('result',{}))
        if self.pending_as_history:
            feedback=user_data(messages,'review_feedback_not_history')['review_feedback_not_history']
            data['assessment']['supporting_event_ids']=[feedback['proposal']['steps'][0]['value']['event_id']]
        return final({'assessment':data['assessment'],'action':data['proposal']['action'],
            'staged_proposal_hash':proposal_hash,'rule_considerations':data['rule_considerations']})


class DirectorRevisionFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.db=MemoryDatabase()
        _,_,_,self.execution=seed_director(self.db)

    def record(self):
        with self.db.work() as work:
            row=work.states.get('room-a','director',work_id(self.execution.claim.turn_id))
            return DirectorRun.model_validate(row.payload)

    def workflow(self,replies):
        script=ScriptedDirectorModel(replies,database=self.db)
        director=DirectorRunner(self.db.work,script,actions=DirectorActions(self.db.work))
        review=ScriptedDirectorModel([review_reply('revise'),review_reply()],database=self.db)
        reviewer=SemanticReviewer(self.db.work,review)
        return ReviewedDirector(self.db.work,director,reviewer),script,review

    def test_old_hash_repair_restages_reviews_and_debits_once_in_both_wire_modes(self):
        for mode in ('provider_default','disabled'):
            with self.subTest(mode=mode),ExitStack() as stack:
                self.db=MemoryDatabase()
                _,_,_,self.execution=seed_director(self.db)
                script=ScriptedDirectorModel([
                    call('calculate_check',calculation('spend',{'kind':'magic_spend','points':2}),'calculate'),
                    call('propose_settlement',intent('退回的旧稿。'),'stage-old'),Conclusion(),
                    Conclusion(old=True),call('propose_settlement',intent('修订的候选。'),'stage-new'),Conclusion(),
                ],database=self.db)
                review=ScriptedDirectorModel([review_reply('revise'),review_reply()],database=self.db)
                adapters=[];backends=[]
                for delegate in (script,review):
                    def respond(packet,delegate=delegate):
                        self.assertEqual(packet.get('thinking'),{'type':'disabled'} if mode=='disabled' else None)
                        return native_reply(delegate.respond(packet['messages'],()).model_dump(mode='json'))
                    client,backend=wire_client([respond]*len(delegate.replies))
                    stack.enter_context(client);backends.append(backend)
                    adapters.append(CompatibleDirectorModel(settings(mode),client=client))
                director=DirectorRunner(self.db.work,adapters[0],actions=DirectorActions(self.db.work))
                workflow=ReviewedDirector(self.db.work,director,SemanticReviewer(self.db.work,adapters[1]))
                result=workflow.run(self.execution)
                self.assertEqual(result.status,'completed')
                self.assertEqual(workflow.run(self.execution),result)
                self.assertEqual([len(b.connections) for b in backends],[6,2])
                feedback=user_data(script.requests[3],'review_feedback_not_history')
                self.assertEqual(feedback['harness_proposal_lifecycle']['required_action'],'stage_proposal')
                self.assertIsNone(feedback['harness_proposal_lifecycle']['current_pending_proposal_hash'])
                old=feedback['review_feedback_not_history']['proposal']
                self.assertEqual(old['disclosures'][0]['text'],'退回的旧稿。')
                repair=user_data(script.requests[4],'harness_validation_paths')
                self.assertIn('conclusion.needs_prepared_reply_or_settlement',repair['harness_validation_paths'])
                self.assertIsNone(repair['harness_proposal_lifecycle']['current_pending_proposal_hash'])
                self.assertNotIn('退回的旧稿。',json.dumps(review.requests[1],ensure_ascii=False))
                self.assertNotIn('review_feedback_not_history',json.dumps(review.requests[1]))
                record=self.record()
                self.assertEqual((record.reserved_calls,record.revisions),(6,2))
                self.assertEqual(record.total_input_chars,sum(len(encoded(m))+len(encoded(director.tools))
                    for m in script.requests))
                self.assertNotIn(old['steps'][0]['value']['event_id'],record.exposure.event_ids)
                self.assertEqual(record.review_feedback.proposal.content_hash,record.review_feedback.proposal_hash)
                with self.db.work() as work:
                    current=work.states.get('room-a','character','actor-a').payload['current']
                    self.assertEqual(current['sheet']['vitals']['magic_points'],6)
                    checks=work.checks.for_turn('room-a',result.turn_id)
                    self.assertEqual(len(checks),1)
                    self.assertIsNotNone(checks[0].applied_state_version)
                    events=work.events.list('room-a',limit=1000)
                    receipts=[e for e in events if e.payload.get('record_type')=='settlement_receipt']
                    self.assertEqual(len(receipts),1)

    def test_hash_mismatch_after_restaging_returns_current_hash_without_auto_edit(self):
        workflow,script,review=self.workflow([
            call('propose_settlement',intent('旧候选。'),'old'),Conclusion(),
            call('propose_settlement',intent('新候选。'),'new'),Conclusion(old=True),Conclusion(),
        ])
        self.assertEqual(workflow.run(self.execution).status,'completed')
        repair=user_data(script.requests[4],'harness_validation_paths')
        self.assertIn('conclusion.staged_proposal_hash_mismatch',repair['harness_validation_paths'])
        lifecycle=repair['harness_proposal_lifecycle']
        self.assertEqual(lifecycle['required_action'],'conclude_current_proposal')
        self.assertEqual(lifecycle['current_pending_proposal_hash'],self.record().staged_proposal.content_hash)
        self.assertNotEqual(lifecycle['current_pending_proposal_hash'],lifecycle['superseded_proposal_hash'])
        self.assertEqual(review.calls,2)

    def test_legacy_explanation_after_revision_still_requires_a_saved_proposal(self):
        workflow,script,_=self.workflow([
            call('propose_settlement',intent('旧候选。'),'old'),Conclusion(),
            final(),call('propose_settlement',intent('实际重提。'),'new'),Conclusion(),
        ])
        self.assertEqual(workflow.run(self.execution).status,'completed')
        self.assertIn('conclusion.needs_prepared_reply_or_settlement',
            user_data(script.requests[3],'harness_validation_paths')['harness_validation_paths'])

    def test_repeated_explanation_only_stops_at_original_revision_limit(self):
        workflow,script,review=self.workflow([
            call('propose_settlement',intent('未修订候选。'),'old'),Conclusion(),
            Conclusion(old=True),Conclusion(old=True),
        ])
        result=workflow.run(self.execution)
        self.assertEqual((result.status,result.error_code),('director_stopped','revision_budget'))
        record=self.record()
        self.assertEqual((record.reserved_calls,record.revisions,script.calls,review.calls),(4,2,4,1))
        self.assertIsNone(record.staged_proposal)
        with self.db.work() as work:
            self.assertEqual(work.sessions.get('room-a').state_version,2)
            self.assertEqual(len(work.events.list('room-a')),1)

    def test_rejected_occurrence_material_cannot_become_supporting_history(self):
        workflow,script,_=self.workflow([
            call('propose_settlement',intent('旧候选。'),'old'),Conclusion(),
            call('propose_settlement',intent('新候选。'),'new'),Conclusion(pending_as_history=True),Conclusion(),
        ])
        self.assertEqual(workflow.run(self.execution).status,'completed')
        self.assertIn('assessment.supporting_event_ids_not_provided',
            user_data(script.requests[4],'harness_validation_paths')['harness_validation_paths'])

    def test_crash_takeover_keeps_bound_revision_material_and_spent_calls(self):
        workflow,script,_=self.workflow([
            call('propose_settlement',intent('旧候选。'),'old'),Conclusion(),
        ])
        director=workflow.director
        candidate=director.run(self.execution)
        evaluation=workflow.reviewer.review(self.execution,
            review_context(self.db.work,self.execution,candidate.staged_proposal),candidate.staged_proposal)
        self.assertEqual(workflow._request_revision(self.execution,evaluation),'requested')
        def crash(*args):raise RuntimeError('explicit simulated process loss')
        script.hook=crash
        with self.assertRaises(RuntimeError):director.run(self.execution)
        self.assertEqual(self.record().reserved_calls,3)
        expires=self.execution.claim.lease_until
        self.db.clock=lambda:expires
        jobs=JobService(self.db.work)
        claim=jobs.claim('room-a',self.execution.claim.job_id,worker_id='revision-takeover',ttl_seconds=900)
        self.execution=JobExecution(jobs,claim)
        recovered=ScriptedDirectorModel([
            call('propose_settlement',intent('恢复后修订。'),'new'),Conclusion(),
        ],database=self.db)
        runner=DirectorRunner(self.db.work,recovered,actions=DirectorActions(self.db.work))
        result=ReviewedDirector(self.db.work,runner,workflow.reviewer).run(self.execution)
        self.assertEqual(result.status,'completed')
        self.assertEqual(self.record().reserved_calls,5)
        feedback=user_data(recovered.requests[0],'review_feedback_not_history')['review_feedback_not_history']
        self.assertEqual(feedback['proposal_hash'],candidate.staged_proposal.content_hash)
        self.assertEqual(feedback['proposal']['disclosures'][0]['text'],'旧候选。')

    def test_revision_snapshot_rejects_mismatch_and_reads_older_records(self):
        workflow,_,_=self.workflow([call('propose_settlement',intent('旧候选。')),Conclusion()])
        candidate=workflow.director.run(self.execution)
        context=review_context(self.db.work,self.execution,candidate.staged_proposal)
        evaluation=workflow.reviewer.review(self.execution,context,candidate.staged_proposal)
        workflow._request_revision(self.execution,evaluation)
        data=self.record().review_feedback.model_dump(mode='json')
        forged={**data,'proposal':{**data['proposal'],'disclosures':[]}}
        with self.assertRaises(ValidationError):ReviewFeedback.model_validate(forged)
        del data['proposal']
        self.assertIsNone(ReviewFeedback.model_validate(data).proposal)


if __name__=='__main__':unittest.main()
