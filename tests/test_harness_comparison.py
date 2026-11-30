"""Evaluation-only arms, state immutability, independent caps and capture provenance."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from copy import deepcopy

from evals.harness_comparison import runner
from evals.harness_comparison.review import sha, summary
from evals.progress_alignment.runner import CallBudget
from evals.reply_modes.runner import ModeBudget
from scripts import evaluate_harness_comparison
from src_test.domain.game.director import DirectorModelError
from src_test.domain.scenario.preparation import digest
from tests.director_fixtures import ScriptedDirectorModel
from tests.review_fixtures import review_reply
from tests.test_game_entry import settings


class HarnessComparisonTests(unittest.TestCase):
    def test_default_plan_is_paired_and_loads_no_credentials(self):
        stream=StringIO()
        with patch('src_test.config.settings.load_settings',side_effect=AssertionError("no config")),redirect_stdout(stream):
            self.assertEqual(evaluate_harness_comparison.main([]),0)
        value=json.loads(stream.getvalue())
        self.assertEqual(value['modes'],['provider_default','disabled'])
        self.assertEqual((value['review_samples'],value['natural_journeys'],value['global_call_limit']),(16,4,112))
        self.assertFalse(value['model_called'])
        self.assertFalse(value['database_called'])

    def test_every_frozen_candidate_is_structurally_valid_but_never_committed(self):
        for case in runner.registry()['cases']:
            with self.subTest(case=case['id']):
                model=ScriptedDirectorModel([review_reply(source='ex_arrival')])
                result=runner.review_sample(settings(),case,'isolated_review',model)
                self.assertTrue(result['baseline_structural_pass'])
                self.assertFalse(result['baseline_approval'])
                self.assertTrue(result['world_unchanged'])
                self.assertEqual(result['status'],'decided')
                # A model double approving a known bad case never applies its effects.
                self.assertEqual(result['verdict'],'approve')

    def test_context_variable_is_only_the_upstream_visible_note(self):
        case=runner.registry()['cases'][2]
        projections=[]
        for arm in runner.ARMS:
            model=ScriptedDirectorModel([review_reply(source='ex_arrival')])
            runner.review_sample(settings(),case,arm,model)
            payload=json.loads(model.requests[0][1]['content'])
            projections.append(payload)
            self.assertNotIn('expected',payload)
            self.assertNotIn('basis',payload)
            self.assertNotIn('reasoning_content',json.dumps(payload))
            self.assertIn('unapproved_settlement',payload)
        shared,isolated=projections
        self.assertEqual(shared['scoped_input']['upstream_non_authoritative_note'],runner.director_note(case))
        self.assertNotIn('upstream_non_authoritative_note',isolated['scoped_input'])
        # Binding IDs are fresh per room; compare the actual invariant proposal text.
        self.assertEqual(shared['unapproved_settlement']['disclosures'],isolated['unapproved_settlement']['disclosures'])

    def test_transport_failure_is_stopped_and_not_a_semantic_verdict(self):
        class Failing(ScriptedDirectorModel):
            def respond(self,*args):raise DirectorModelError(code='provider_connection_failed')
        result=runner.review_sample(settings(),runner.registry()['cases'][0],'isolated_review',Failing([]))
        self.assertEqual((result['status'],result['error_code']),('stopped','provider_connection_failed'))
        self.assertNotIn('verdict',result)
        self.assertTrue(result['world_unchanged'])

    def test_one_sample_cannot_consume_the_next_samples_allowance(self):
        with tempfile.TemporaryDirectory() as folder:
            global_budget=CallBudget(112,Path(folder)/'reservations.jsonl')
            first=ModeBudget('provider_default',global_budget,3)
            second=ModeBudget('provider_default',global_budget,3)
            for _ in range(3):first.reserve('first',[],())
            with self.assertRaises(DirectorModelError):first.reserve('first',[],())
            self.assertEqual(second.reserve('second',[],()),4)
            self.assertEqual((first.reserved,second.reserved),(3,1))

    def test_all_cells_run_once_and_existing_directory_is_rejected(self):
        seen=[]
        def sample(selected,case,arm,model):
            seen.append((selected.director.thinking_mode,case['id'],arm))
            return {'case_id':case['id'],'arm':arm,'status':'test_double'}
        def journey(factory,selected,case,builder,**kwargs):
            seen.append((selected.director.thinking_mode,case['id'],'journey'))
            return {'steps':[]}
        with tempfile.TemporaryDirectory() as folder,patch.object(runner,'review_sample',side_effect=sample),patch.object(runner,'run_trajectory',side_effect=journey):
            path,result=runner.run_actual(settings(),'c010_test',private_root=folder)
            self.assertEqual(len(seen),20)
            self.assertEqual(len(set(seen)),20)
            self.assertEqual(result['mode_precharges'],{'provider_default':0,'disabled':0})
            self.assertEqual(result['status'],'observed')
            self.assertTrue((path/'manifest.json').is_file())
            with self.assertRaises(FileExistsError):runner.run_actual(settings(),'c010_test',private_root=folder)

    def test_schema_rubrics_never_enter_model_context(self):
        case=runner.registry()['cases'][0]
        model=ScriptedDirectorModel([review_reply(source='ex_arrival')])
        runner.review_sample(settings(),case,'shared_review',model)
        packet=json.dumps(model.requests[0],ensure_ascii=False)
        self.assertNotIn(case['basis'],packet)
        self.assertNotIn('baseline_structural_pass',packet)
        self.assertNotIn('independent_human',packet)

    def captured_run(self,folder):
        def delegate(config):return ScriptedDirectorModel([review_reply(source='ex_arrival')])
        with patch('evals.vertical_slice.runner.CompatibleDirectorModel',side_effect=delegate),patch.object(runner,'run_trajectory',return_value={'steps':[]}):
            path,result=runner.run_actual(settings(),'c010_export_test',private_root=folder)
        annotations=[]
        for sample in result['review_samples']+result['journeys']:
            files={sample['sample_id']+'_evidence.json':sha(path/(sample['sample_id']+'_evidence.json'))} if 'case_id' in sample else {}
            annotations.append({'sample_id':sample['sample_id'],'sample_digest':digest(sample),
                'evidence_sha256':files,'judgment':'uncertain','note':'明确替身导出检查，不是语义评估。'})
        captures={p.name:sha(p) for p in path.glob('*_semantic_review.json')}
        manual={'manifest_sha256':sha(path/'manifest.json'),'registry_hash':result['registry_hash'],
            'reviewer_kind':'development_agent_manual_review','raw_reasoning_reviewed':False,
            'samples':annotations,'call_file_sha256':captures}
        (path/'semantic_review.json').write_text(json.dumps(manual,ensure_ascii=False),encoding='utf-8')
        return path,result,manual

    def test_export_requires_bound_annotations_and_only_exports_safe_fields(self):
        with tempfile.TemporaryDirectory() as folder:
            path,result,_=self.captured_run(folder)
            exported=summary(path)
            self.assertEqual(exported['external_precharges'],16)
            self.assertEqual(exported['mode_usage']['disabled']['external_precharges'],8)
            text=json.dumps(exported,ensure_ascii=False)
            for forbidden in ('候选中可披露的信息','unapproved_settlement','scoped_input','reasoning_content','守墓人回答在这里工作了二十多年'):
                self.assertNotIn(forbidden,text)
            first=path/(result['review_samples'][0]['sample_id']+'_evidence.json')
            first.write_text('{}',encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'evidence changed'):summary(path)

    def test_export_rejects_stale_review_missing_annotations_and_call_tampering(self):
        with tempfile.TemporaryDirectory() as folder:
            path,result,manual=self.captured_run(folder)
            incomplete=deepcopy(manual);incomplete['samples'].pop()
            (path/'semantic_review.json').write_text(json.dumps(incomplete),encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'exactly one annotation'):summary(path)
            (path/'semantic_review.json').write_text(json.dumps(manual),encoding='utf-8')
            capture=path/next(iter(manual['call_file_sha256']))
            data=json.loads(capture.read_text(encoding='utf-8'))
            data['calls'][0]['reply']['input_tokens']=123456
            capture.write_text(json.dumps(data),encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'changed after manual review'):summary(path)
