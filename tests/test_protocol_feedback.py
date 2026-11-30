"""General protocol recovery preserves authority, evidence and actual results."""

from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from src_test.config.settings import load_settings
from src_test.domain.game.director import DirectorModelError
from src_test.domain.game.memory import MemoryConflict
from src_test.domain.game.review import ReviewUnavailable,SemanticReviewResult
from src_test.service.harness.context_manager import ContextManager
from src_test.service.harness.director_actions import DirectorActions
from src_test.service.harness.director_runner import DirectorRunner
from src_test.service.harness.semantic_reviewer import SemanticReviewer
from tests.director_fixtures import ScriptedDirectorModel,seed_director
from tests.fakes_runtime import MemoryDatabase
from tests.review_fixtures import review_context,review_reply,stage_director
from tests.test_director_actions import call,final


class ProtocolFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.db=MemoryDatabase()
        _,_,_,self.execution=seed_director(self.db)

    def staged(self):
        _,_,record=stage_director(self.db,self.execution)
        return record,review_context(self.db.work,self.execution,record.staged_proposal)

    def test_bad_parameters_report_schema_paths_without_values_or_dynamic_keys(self):
        model=ScriptedDirectorModel([call('propose_reply',{'text':5,'PRIVATE_KEY':'PRIVATE_VALUE'}),final()])
        record=DirectorRunner(self.db.work,model,actions=DirectorActions(self.db.work)).run(self.execution)
        tool=json.loads(model.requests[1][-1]['content'])
        self.assertEqual(tool['code'],'invalid_tool_arguments')
        self.assertIn({'path':['text'],'type':'string_type'},tool['issues'])
        self.assertNotIn('PRIVATE',json.dumps(tool))
        self.assertEqual(record.status,'draft_ready')
        self.assertIsNone(record.staged_proposal)

    def test_unknown_operation_returns_actual_protocol_choices(self):
        model=ScriptedDirectorModel([call('propose_settlement',{'steps':[{'kind':'PRIVATE_OPERATION'}]}),final()])
        DirectorRunner(self.db.work,model,actions=DirectorActions(self.db.work)).run(self.execution)
        tool=json.loads(model.requests[1][-1]['content'])
        self.assertEqual(tool['code'],'invalid_tool_arguments')
        self.assertIn('record_occurrence',tool['allowed_step_kinds'])
        self.assertNotIn('PRIVATE_OPERATION',json.dumps(tool))

    def test_unavailable_occurrence_is_recoverable_without_inventing_history(self):
        model=ScriptedDirectorModel([call('runtime_record',{'collection':'occurrence','record_id':'pending-or-absent'}),final()])
        record=DirectorRunner(self.db.work,model).run(self.execution)
        self.assertEqual(record.status,'draft_ready')
        tool=json.loads(model.requests[1][-1]['content'])
        self.assertEqual(tool['code'],'runtime_record_not_available')
        self.assertNotIn('pending-or-absent',json.dumps(tool))
        self.assertNotIn('pending-or-absent',record.exposure.event_ids)

    def test_review_can_recover_from_unavailable_pending_id_and_keep_evidence_scope(self):
        record,context=self.staged()
        pending=record.staged_proposal.steps[0].value.event_id
        model=ScriptedDirectorModel([call('runtime_record',{'collection':'occurrence','record_id':pending}),review_reply()])
        result=SemanticReviewer(self.db.work,model).review(self.execution,context,record.staged_proposal)
        self.assertEqual(result.result.verdict,'approve')
        tool=json.loads(model.requests[1][-1]['content'])
        self.assertEqual(tool['code'],'runtime_record_not_available')
        packet=json.loads(model.requests[0][1]['content'])
        self.assertIn(pending,packet['proposal_reference_semantics']['pending_occurrence_ids'])
        self.assertTrue(packet['proposal_reference_semantics']['pending_ids_are_not_history_or_review_evidence'])

    def test_true_storage_conflict_is_not_swallowed_as_unavailable_read(self):
        model=ScriptedDirectorModel([call('runtime_record',{'collection':'occurrence','record_id':'any'})])
        contexts=ContextManager(self.db.work)
        with patch.object(contexts,'invoke',side_effect=MemoryConflict('corrupt stored row')):
            with self.assertRaises(MemoryConflict):DirectorRunner(self.db.work,model,contexts=contexts).run(self.execution)
        self.assertEqual(model.calls,1)

    def test_reject_and_uncertain_need_issues_but_not_fabricated_revision_hints(self):
        for verdict in ('reject','uncertain'):
            data=json.loads(review_reply(verdict)['content'])
            data['issues'][0].pop('revision_hint')
            self.assertEqual(SemanticReviewResult.model_validate(data).issues[0].revision_hint,'')
            data['verdict']='revise'
            with self.assertRaises(ValidationError):SemanticReviewResult.model_validate(data)

    def test_director_truncation_stops_after_one_request_without_format_retry(self):
        class Truncated(ScriptedDirectorModel):
            def respond(self,*args):
                self.calls+=1
                raise DirectorModelError(code='model_output_truncated')
        model=Truncated([])
        result=DirectorRunner(self.db.work,model).run(self.execution)
        self.assertEqual((result.status,result.error_code,result.reserved_calls,result.revisions),('failed','model_output_truncated',1,0))
        self.assertEqual(model.calls,1)

    def test_review_truncation_stops_after_one_request(self):
        class Truncated(ScriptedDirectorModel):
            def respond(self,*args):
                self.calls+=1
                raise DirectorModelError(code='model_output_truncated')
        record,context=self.staged();model=Truncated([])
        with self.assertRaises(ReviewUnavailable) as caught:
            SemanticReviewer(self.db.work,model).review(self.execution,context,record.staged_proposal)
        self.assertEqual(caught.exception.code,'model_output_truncated')
        self.assertEqual(model.calls,1)

    def test_budget_is_one_updated_message_and_does_not_replace_tool_result(self):
        model=ScriptedDirectorModel([call('scenario_index',{'collection':'events'}),final()])
        record=DirectorRunner(self.db.work,model,actions=DirectorActions(self.db.work)).run(self.execution)
        values=[json.loads(request[2]['content'])['harness_execution_budget'] for request in model.requests]
        self.assertEqual([v['calls_remaining_including_next'] for v in values],[6,5])
        self.assertEqual(model.requests[1][-1]['role'],'tool')
        self.assertEqual(record.reserved_calls,2)
        for request in model.requests:
            self.assertEqual(sum(m['role']=='user' and '"harness_execution_budget":' in m.get('content','') for m in request),1)

    def test_output_limits_are_independent_validated_and_do_not_change_call_budget(self):
        with tempfile.TemporaryDirectory() as folder:
            value=load_settings(Path(folder)/'absent.env',environ={'COC_DIRECTOR_MAX_OUTPUT_TOKENS':'4096',
                'COC_REVIEW_MAX_OUTPUT_TOKENS':'12000','COC_NARRATION_MAX_OUTPUT_TOKENS':'6000'})
            self.assertEqual((value.director.max_output_tokens,value.review.max_output_tokens,value.narration.max_output_tokens),(4096,12000,6000))
            self.assertEqual(value.preparation.max_output_tokens,8192)
            self.assertEqual(value.max_model_calls,6)
            for bad in ('0','nan','65537'):
                with self.assertRaises(ValueError):load_settings(Path(folder)/'absent.env',environ={'COC_REVIEW_MAX_OUTPUT_TOKENS':bad})
            with self.assertRaises(ValueError):replace(value.director,max_output_tokens=True)

    def test_error_diagnostics_are_numeric_metadata_only(self):
        value=DirectorModelError(diagnostics={'reasoning_content':'PRIVATE','raw_body':'PRIVATE',
            'finish_reason':'PRIVATE','input_tokens':'PRIVATE','output_tokens':1,'reasoning_present':True})
        self.assertEqual(value.diagnostics,{'output_tokens':1,'reasoning_present':True})
