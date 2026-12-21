"""The current runtime matches its maintained sources without importing history."""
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
from src_test.domain.scenario.preparation import digest as profile_digest
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
from src_test.service.harness import prompt_source, versions
from tests.fakes_runtime import MemoryDatabase
from tests.test_prompt_recovery import production_model, source


def compose(version=versions.CURRENT_DIRECTOR_VERSION, flags=(True, True, True, False), tokens=16384, *, assembly=assemble_harness):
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

    def test_all_current_mounts_match_current_sources(self):
        from src_test.service.harness.current_composition import compose as from_source
        reference = from_source(versions.REPO_ROOT)
        base, limits = reference['context'].rsplit('\n', 1)
        expected_limits = {k: v * 2 for k, v in json.loads(limits).items()}
        for flags in product((False, True), repeat=4):
            with self.subTest(flags=flags), source('snapshot'):
                current = compose(flags=flags)
                mounted = reference['director'][''.join(str(int(flag)) for flag in flags)]
                self.assertEqual(current.director.prompt, mounted['prompt'])
                self.assertEqual(current.director.skill_packages, mounted['skills'])
                self.assertEqual(list(current.director.tools), mounted['tools'])
                self.assertIsNone(current.director.progress_skill)
                context, actual_limits = current.director.context_prompt.rsplit('\n', 1)
                self.assertEqual(context, base)
                self.assertEqual(json.loads(actual_limits), expected_limits)
                self.assertEqual(current.reviewer.prompt, reference['review_prompt'])
                self.assertEqual(list(current.reviewer.tools), reference['review_tools'])
                self.assertEqual(current.reviewer.schema, reference['review_schema'])
                self.assertEqual(current.reviewer.fact_summary_prompt, reference['fact_summary'])
                for role, expected in ((current.director, mounted['profile']),
                                       (current.reviewer, reference['review_profile'])):
                    for name, digest in expected.items():
                        self.assertEqual(getattr(role.profile, name), digest)
                self.assertEqual(current.condition_agent.prompt, reference['condition'])
                self.assertEqual(current.condition_agent.profile,
                                 current.condition_agent._profile_for_approval(
                                     profile_digest(current.reviewer.profile.model_dump(mode="json"))))

    def test_production_imports_never_load_history(self):
        result = subprocess.run([sys.executable, '-X', 'utf8', '-c',
            'from tests.test_scene_snapshot_assembly import compose; compose(); '
            'import sys; assert not any(x == "history" or x.startswith("history.") for x in sys.modules)'],
            capture_output=True, text=True, cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_old_versions_and_code_source_are_rejected(self):
        for version in (9, 30, 31, 34, versions.PREVIOUS_DIRECTOR_VERSION, versions.CURRENT_DIRECTOR_VERSION + 1):
            with self.subTest(version=version), self.assertRaises(ValueError):
                compose(version)
        with source('code'), self.assertRaises(ValueError):
            compose()

    def test_missing_or_changed_variant_never_falls_back(self):
        original = prompt_source.ROOT
        with TemporaryDirectory() as folder:
            root = Path(folder)
            versions_dir = f"v{versions.CURRENT_DIRECTOR_VERSION}"
            shutil.copytree(original / versions_dir, root / versions_dir)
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
