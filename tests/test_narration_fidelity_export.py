"""Exports bind manual notes, immutable samples and every model reservation."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from evals.narration_fidelity import runner
from evals.narration_fidelity.review import summary
from evals.harness_comparison.review import sha
from src_test.domain.scenario.preparation import digest
from tests.director_fixtures import ScriptedDirectorModel
from tests.test_game_entry import settings
from tests.test_narration_runner import verdict


class FidelityExportTests(unittest.TestCase):
    def capture(self,folder):
        def factory(config):
            model=ScriptedDirectorModel([])
            def hook(index,messages):
                packet=json.loads(messages[1]['content'])
                model.replies.append(verdict(packet['authorized_input']['current_approved_disclosures'][0]['ref']))
            model.hook=hook;return model
        with patch('evals.vertical_slice.runner.CompatibleDirectorModel',side_effect=factory),patch.object(runner,'load_replay',return_value=['replayed']),patch.object(runner,'natural_sample',return_value={'kind':'natural','status':'double','world_unchanged':True}):
            path,m=runner.run_actual(settings(),'c014_export_test',private_root=folder)
        notes=[{'sample_id':s['sample_id'],'sample_digest':digest(s),'judgment':'uncertain',
            'note':'Explicit protocol doubles, not semantic evaluation.',
            'evidence_sha256':sha(path/(s['sample_id']+'_evidence.json'))} for s in m['samples']]
        captures={p.name:sha(p) for p in path.glob('*_output_review.json')}
        manual={'reviewer_kind':'development_agent_manual_review','raw_reasoning_reviewed':False,
            'manifest_sha256':sha(path/'manifest.json'),'registry_hash':m['registry_hash'],
            'samples':notes,'call_file_sha256':captures}
        (path/'semantic_review.json').write_text(json.dumps(manual),encoding='utf-8')
        return path,m,manual

    def test_whitelist_export_has_bound_counts_and_no_story_or_source_prose(self):
        with tempfile.TemporaryDirectory() as folder:
            path,m,_=self.capture(folder);safe=summary(path)
            self.assertEqual(safe['external_precharges'],16)
            self.assertEqual(safe['mode_usage']['disabled']['external_precharges'],8)
            self.assertEqual(len(safe['samples']),20)
            body=json.dumps(safe,ensure_ascii=False)
            for word in ('他转过身来','unapproved_narration','unit_checks','authorized_input','reasoning_content'):
                self.assertNotIn(word,body)
            file=path/(m['samples'][0]['sample_id']+'_evidence.json')
            file.write_text('{}',encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'evidence or annotation changed'):summary(path)

    def test_missing_notes_or_changed_captures_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path,m,manual=self.capture(folder)
            missing=deepcopy(manual);missing['samples'].pop()
            (path/'semantic_review.json').write_text(json.dumps(missing),encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'one annotation'):summary(path)
            (path/'semantic_review.json').write_text(json.dumps(manual),encoding='utf-8')
            file=path/next(iter(manual['call_file_sha256']))
            value=json.loads(file.read_text(encoding='utf-8'));value['calls'][0]['reply']['output_tokens']=9999
            file.write_text(json.dumps(value),encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'capture changed after review'):summary(path)
