"""The current runtime matches its archived reference without importing history."""
from itertools import product
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src_test.adapter.runtime_services import assemble_harness
from src_test.config.settings import DatabaseSettings, Settings
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
from src_test.service.harness import prompt_source
from tests.fakes_runtime import MemoryDatabase
from tests.test_prompt_recovery import production_model, source


def compose(version=35, flags=(True, True, True, False), tokens=16384, *, assembly=assemble_harness):
    model = production_model(tokens)
    settings = Settings(director=model.settings, summary=model.settings, review=model.settings,
                        database=DatabaseSettings('', 3306, '', '', ''), max_model_calls=48, max_revisions=4)
    return assembly(MemoryDatabase().work, settings, director_model=model, review_model=model,
        condition_model=model, narration_model=model, output_model=model, director_semantic_version=version,
        budget_multiplier=2, relaxed_execution_budget=True, mount_runtime_knowledge=flags[0],
        mount_memory=flags[1], mount_knowledge_sharing=flags[2], direct_investigator_value=flags[3]).reviewed_director


class SceneSnapshotAssemblyTests(unittest.TestCase):
    def setUp(self):
        guard = patch.object(CompatibleDirectorModel, 'respond', side_effect=AssertionError('no provider requests'))
        guard.start()
        self.addCleanup(guard.stop)
        self.addCleanup(prompt_source.clear_cache)

    def test_all_current_mounts_match_archived_reference(self):
        from history.harness.assembly import assemble_harness as archived_assembly
        for flags in product((False, True), repeat=4):
            with self.subTest(flags=flags):
                with source('code'):
                    reference = compose(flags=flags, assembly=archived_assembly)
                with source('snapshot'):
                    current = compose(flags=flags)
                for name in ('prompt', 'context_prompt', 'tools', 'skill_packages', 'progress_skill', 'profile'):
                    self.assertEqual(getattr(reference.director, name), getattr(current.director, name), name)
                for name in ('prompt', 'tools', 'profile', 'schema', 'fact_summary_prompt'):
                    self.assertEqual(getattr(reference.reviewer, name), getattr(current.reviewer, name), name)
                self.assertEqual(reference.condition_agent.profile, current.condition_agent.profile)
                self.assertEqual(reference.condition_agent.prompt, current.condition_agent.prompt)

    def test_production_imports_never_load_history(self):
        result = subprocess.run([sys.executable, '-X', 'utf8', '-c',
            'from tests.test_scene_snapshot_assembly import compose; compose(); '
            'import sys; assert not any(x == "history" or x.startswith("history.") for x in sys.modules)'],
            capture_output=True, text=True, cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_old_versions_and_code_source_are_rejected(self):
        for version in (9, 30, 31, 34, 36):
            with self.subTest(version=version), self.assertRaises(ValueError):
                compose(version)
        with source('code'), self.assertRaises(ValueError):
            compose()

    def test_missing_or_changed_variant_never_falls_back(self):
        original = prompt_source.ROOT
        with TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(original / 'v35', root / 'v35')
            shutil.copytree(original / 'variants', root / 'variants')
            with patch.object(prompt_source, 'ROOT', root), source('auto'):
                index = json.loads((root / 'variants/index.json').read_text(encoding='utf-8'))
                key = '0001'
                tools = root / 'variants/objects' / (index['directors'][key]['tools'] + '.json')
                tools.write_text(tools.read_text(encoding='utf-8') + ' ', encoding='utf-8')
                with self.assertRaises(prompt_source.SnapshotMismatch):
                    compose(flags=(False, False, False, True))
                del index['directors'][key]
                (root / 'variants/index.json').write_text(json.dumps(index), encoding='utf-8')
                prompt_source.clear_cache()
                with self.assertRaises(prompt_source.SnapshotUnavailable):
                    compose(flags=(False, False, False, True))
