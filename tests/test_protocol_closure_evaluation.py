"""The C-013 matrix is explicit, complete and side-effect-free by default."""

from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
import tempfile
import unittest
from unittest.mock import patch

from evals.protocol_closure import runner
from scripts import evaluate_protocol_closure
from tests.test_game_entry import settings


class ProtocolClosureEvaluationTests(unittest.TestCase):
    def test_default_plan_never_loads_connection_settings(self):
        output=StringIO()
        with patch('src_test.config.settings.load_settings',side_effect=AssertionError('no config')),redirect_stdout(output):
            self.assertEqual(evaluate_protocol_closure.main([]),0)
        value=json.loads(output.getvalue())
        self.assertEqual(value['modes'],['provider_default','disabled'])
        self.assertEqual(value['global_call_limit'],value['review_samples']*value['review_sample_call_limit']+value['natural_journeys']*value['journey_sample_call_limit'])
        self.assertFalse(value['model_called'])
        self.assertFalse(value['database_called'])

    def test_every_sample_runs_once_without_resetting_old_runs(self):
        seen=[]
        def review(case,model):
            seen.append(model.trajectory)
            return {'case_id':case['id'],'arm':'isolated_review','status':'double'}
        def journey(factory,config,case,builder,**kwargs):
            seen.append(config.director.thinking_mode+'_'+case['id'])
            return {'steps':[]}
        config=settings()
        with tempfile.TemporaryDirectory() as folder,patch.object(runner,'review_sample',side_effect=review),patch.object(runner,'run_trajectory',side_effect=journey):
            path,result=runner.run_actual(config,'c013_test',private_root=folder)
            self.assertEqual(len(set(seen)),12)
            self.assertEqual((len(result['review_samples']),len(result['journeys'])),(8,4))
            self.assertEqual(result['mode_precharges'],{'provider_default':0,'disabled':0})
            self.assertEqual(result['status'],'observed')
            for mode in runner.MODES:
                self.assertEqual(result['role_configuration'][mode]['semantic_review']['max_output_tokens'],
                                 (config.review or config.director).max_output_tokens)
            with self.assertRaises(FileExistsError):runner.run_actual(config,'c013_test',private_root=folder)

    def test_explicit_review_budget_reaches_samples_and_metadata_in_both_modes(self):
        base=settings()
        for tokens in (8192,12288,32768):
            with self.subTest(tokens=tokens):
                config=replace(base,review=replace(base.review,max_output_tokens=tokens))
                reviews=[];journeys=[]
                def review(case,model):
                    reviews.append(model.delegate.max_output_tokens)
                    return {'case_id':case['id'],'arm':'isolated_review','status':'double'}
                def journey(factory,selected,case,builder,**kwargs):
                    journeys.append(selected.review.max_output_tokens)
                    return {'steps':[]}
                with tempfile.TemporaryDirectory() as folder,patch.object(runner,'review_sample',side_effect=review),patch.object(runner,'run_trajectory',side_effect=journey):
                    _,result=runner.run_actual(config,'c013_budget_test',private_root=folder)
                self.assertEqual(reviews,[tokens]*8)
                self.assertEqual(journeys,[tokens]*4)
                for mode in runner.MODES:
                    for role in ('semantic_review','output_review'):
                        self.assertEqual(result['role_configuration'][mode][role]['max_output_tokens'],tokens)
                self.assertEqual(result['external_precharges'],0)

    def test_both_positive_and_negative_cases_and_production_hashes_are_frozen(self):
        value=runner.registry()
        self.assertEqual([c['expected'] for c in value['cases']],['approve','approve','not_approve','not_approve'])
        self.assertEqual(len(value['source_sha256']),len(runner.SOURCE_FILES))
        self.assertTrue(all(len(h)==64 for h in value['source_sha256'].values()))
        self.assertEqual(value['per_mode_maximum']*2,value['global_call_limit'])
