"""Both modes and source preflight are explicit; default plan never connects."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from evals.narration_fidelity import runner
from scripts import evaluate_narration_fidelity
from tests.director_fixtures import ScriptedDirectorModel
from tests.test_game_entry import settings
from tests.test_narration_runner import verdict


class FidelityEvaluationTests(unittest.TestCase):
    def test_default_plan_has_both_modes_and_no_connection_load(self):
        output=StringIO()
        with patch('src_test.config.settings.load_settings',side_effect=AssertionError('no config')),redirect_stdout(output):
            self.assertEqual(evaluate_narration_fidelity.main([]),0)
        p=json.loads(output.getvalue())
        self.assertEqual(p['modes'],['provider_default','disabled'])
        self.assertEqual(p['global_call_limit'],p['fixed_samples']*p['fixed_sample_limit']+p['natural_samples']*p['natural_sample_limit'])
        self.assertFalse(p['model_called']);self.assertFalse(p['database_called'])

    def test_missing_or_modified_replay_fails_before_any_paid_sample(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(runner,'fixed_sample',side_effect=AssertionError('must preflight first')):
            with self.assertRaises(FileNotFoundError):runner.run_actual(settings(),'c014_missing',private_root=folder)
            self.assertFalse((Path(folder)/'c014_missing').exists())

    def test_all_twenty_cells_are_unique_and_old_directory_cannot_be_reused(self):
        seen=[]
        def fixed(case,model):seen.append(model.trajectory);return {'kind':'fixed','status':'double'}
        def natural(replay,models,root):seen.append(models[0].trajectory);return {'kind':'natural','status':'double'}
        with tempfile.TemporaryDirectory() as folder,patch.object(runner,'load_replay',return_value=['replayed']),patch.object(runner,'fixed_sample',side_effect=fixed),patch.object(runner,'natural_sample',side_effect=natural):
            _,result=runner.run_actual(settings(),'c014_test',private_root=folder)
            self.assertEqual(len(set(seen)),20)
            self.assertEqual(result['mode_precharges'],{'provider_default':0,'disabled':0})
            self.assertEqual(result['status'],'observed')
            with self.assertRaises(FileExistsError):runner.run_actual(settings(),'c014_test',private_root=folder)

    def test_fixed_packet_never_includes_expectation_or_case_identity(self):
        model=ScriptedDirectorModel([])
        def output(index,messages):
            packet=json.loads(messages[1]['content'])
            ref=packet['authorized_input']['current_approved_disclosures'][0]['ref']
            model.replies.append(verdict(ref))
        model.hook=output
        case=runner.cases()[0];result=runner.fixed_sample(case,model)
        self.assertEqual(result['status'],'decided')
        self.assertTrue(result['world_unchanged'])
        data=json.loads(model.requests[0][1]['content'])
        self.assertNotIn('expected',data);self.assertNotIn('case_id',data)
        self.assertEqual(data['unapproved_narration'],case['candidate'])
        self.assertTrue(result['evaluation']['result']['coverage']['unit_checks'])
