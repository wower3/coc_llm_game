"""Real input reproduction and isolated release transitions, without model/SQL calls."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from src_test.service.harness import bundle_builder as bundles, prompt_source, versions
from src_test.service.harness.current_composition import compose, HARNESS

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def isolated():
    with tempfile.TemporaryDirectory(prefix='coc-bundle-') as directory:
        root = Path(directory)
        shutil.copytree(ROOT / 'src_test', root / 'src_test', ignore=shutil.ignore_patterns('__pycache__'))
        yield root


class CurrentBundleTests(unittest.TestCase):
    def test_flat_sources_reproduce_all_current_inputs_and_identities(self):
        source = compose(ROOT, director_tag=prompt_source.snapshot().director.prompt_hash_tag)
        self.assertEqual(source['context'], prompt_source.snapshot().director.context)
        self.assertEqual(source['review_prompt'], prompt_source.snapshot().review.prompt)
        self.assertEqual(source['review_schema'], prompt_source.snapshot().review.schema)
        self.assertEqual(source['condition'], prompt_source.snapshot().condition.prompt)
        for key, variant in source['director'].items():
            with self.subTest(mount=key):
                self.assertEqual(variant, prompt_source.director_variant(mounts=tuple(c == '1' for c in key)))

    def test_reproduction_is_deterministic_and_current_activation_is_noop(self):
        with isolated() as root:
            first, second = root / '.local/first', root / '.local/second'
            a = bundles.build(root, first, version=versions.CURRENT_DIRECTOR_VERSION)
            b = bundles.build(root, second, version=versions.CURRENT_DIRECTOR_VERSION)
            self.assertEqual(a, b)
            self.assertEqual(bundles.compare(root, first)['changed_inputs'], [])
            before = (root / versions.RELEASE_FILE).read_bytes()
            self.assertFalse(bundles.activate(root, first)['activated'])
            self.assertEqual(before, (root / versions.RELEASE_FILE).read_bytes())

    def test_edited_prompt_requires_next_version_and_changes_real_output(self):
        with isolated() as root:
            path = root / HARNESS / 'prompts/director_scene.md'
            path.write_text(path.read_text(encoding='utf-8') + '\n额外的测试主持约束。', encoding='utf-8')
            current = root / '.local/current'
            bundles.build(root, current, version=versions.CURRENT_DIRECTOR_VERSION)
            with self.assertRaisesRegex(bundles.BundleError, 'Cannot overwrite'):
                bundles.activate(root, current)
            candidate = root / '.local/next'
            result = bundles.build(root, candidate)
            self.assertEqual(result['version'], versions.CURRENT_DIRECTOR_VERSION + 1)
            frozen = prompt_source.load_package(candidate, result['version'])
            self.assertIn('额外的测试主持约束。', frozen.director.prompt)
            self.assertIn('director.prompt', bundles.compare(root, candidate)['changed_inputs'])

    def test_changed_skill_and_schema_reach_candidate(self):
        with isolated() as root:
            path = root / HARNESS / 'skills_v12/memory/SKILL.md'
            path.write_text(path.read_text(encoding='utf-8') + '\n测试用记忆说明。', encoding='utf-8')
            from src_test.service.harness.current_composition import SceneDirectorDraft
            schema = deepcopy(SceneDirectorDraft.model_json_schema())
            schema['description'] = 'changed runtime schema'
            with patch.object(SceneDirectorDraft, 'model_json_schema', return_value=schema):
                candidate = root / '.local/next'
                result = bundles.build(root, candidate)
                frozen = prompt_source.load_package(candidate, result['version'])
                self.assertIn('测试用记忆说明。', frozen.director.skills['memory']['instructions'])
                self.assertEqual(bundles.read_json(candidate / f"v{result['version']}/director.schema.json"), schema)
                self.assertNotEqual(frozen.director.schema_hash, prompt_source.snapshot().director.schema_hash)

    def test_review_edit_updates_review_identity_and_version(self):
        with isolated() as root:
            path = root / HARNESS / 'prompts/review_scene_free_play.md'
            path.write_text(path.read_text(encoding='utf-8') + '\n测试审阅约束。', encoding='utf-8')
            result = bundles.build(root, root / '.local/next')
            self.assertEqual(result['review_version'], versions.CURRENT_REVIEW_VERSION + 1)

    def test_diff_and_same_version_guard_include_optional_narration_and_mounts(self):
        with isolated() as root:
            path = root / HARNESS / 'prompts/narration_context_v3.md'
            path.write_text(path.read_text(encoding='utf-8') + '\noptional narration change', encoding='utf-8')
            candidate = root / '.local/current'
            bundles.build(root, candidate, version=versions.CURRENT_DIRECTOR_VERSION)
            self.assertIn('narration.inputs', bundles.compare(root, candidate)['changed_inputs'])
            with self.assertRaisesRegex(bundles.BundleError, 'Cannot overwrite'):
                bundles.activate(root, candidate)
        with isolated() as root:
            from src_test.service.harness.tool_contracts import READ_TOOLS
            changed = {'read_investigator_value': (READ_TOOLS['read_investigator_value'][0],
                                                  'changed optional value tool description')}
            with patch.dict(READ_TOOLS, changed):
                candidate = root / '.local/current'
                bundles.build(root, candidate, version=versions.CURRENT_DIRECTOR_VERSION)
                diff = bundles.compare(root, candidate)['changed_inputs']
                self.assertNotIn('director.tools', diff)
                self.assertIn('director.mounts', diff)
                with self.assertRaisesRegex(bundles.BundleError, 'Cannot overwrite'):
                    bundles.activate(root, candidate)

    def test_tamper_missing_or_extra_artifact_never_changes_current(self):
        for kind in ('tamper', 'missing', 'extra', 'metadata'):
            with self.subTest(kind=kind), isolated() as root:
                candidate = root / '.local/next'
                result = bundles.build(root, candidate)
                before = (root / versions.RELEASE_FILE).read_bytes()
                path = candidate / f"v{result['version']}/director.prompt.md"
                if kind == 'tamper':
                    path.write_text('modified', encoding='utf-8')
                elif kind == 'missing':
                    path.unlink()
                elif kind == 'extra':
                    (candidate / 'extra.txt').write_text('extra', encoding='utf-8')
                else:
                    meta = bundles.read_json(candidate / 'candidate.json')
                    meta['review_version'] += 1
                    bundles.write_json(candidate / 'candidate.json', meta)
                with self.assertRaises(bundles.BundleError):
                    bundles.activate(root, candidate)
                self.assertEqual(before, (root / versions.RELEASE_FILE).read_bytes())

    def test_changed_sources_and_stale_base_require_rebuild(self):
        with isolated() as root:
            candidate, competing = root / '.local/next', root / '.local/competing'
            bundles.build(root, candidate)
            path = root / HARNESS / 'prompts/director_scene.md'
            original = path.read_text(encoding='utf-8')
            path.write_text(original + '\nchanged', encoding='utf-8')
            with self.assertRaisesRegex(bundles.BundleError, 'sources changed'):
                bundles.activate(root, candidate)
            path.write_text(original, encoding='utf-8')
            bundles.build(root, competing)
            bundles.activate(root, competing)
            with self.assertRaisesRegex(bundles.BundleError, 'release changed'):
                bundles.activate(root, candidate)

    def test_two_rotations_select_only_current_and_previous_and_boot_in_new_process(self):
        with isolated() as root:
            old = versions.load_release(root)
            original = bundles.files(root / old['current']['package'] / f"v{old['current']['version']}")
            for offset in (1, 2):
                candidate = root / f'.local/next{offset}'
                built = bundles.build(root, candidate)
                activated = bundles.activate(root, candidate)
                self.assertTrue(activated['activated'])
                release = versions.load_release(root)
                self.assertEqual(release['current']['version'], versions.CURRENT_DIRECTOR_VERSION + offset)
                self.assertEqual(release['previous']['version'], versions.CURRENT_DIRECTOR_VERSION + offset - 1)
                self.assertEqual(bundles.verify(root / release['current']['package'])['id'], built['id'])
            self.assertEqual(original, bundles.files(root / old['current']['package'] / f"v{old['current']['version']}"))
            # A fresh process, with the actual production constructors and no network adapter.
            script = '''
import json
from types import SimpleNamespace
from src_test.service.harness import versions, prompt_source
from src_test.service.harness.director_runner import DirectorRunner
from src_test.service.harness.semantic_reviewer import SemanticReviewer
from src_test.service.harness.scene_condition_agent import SceneConditionAgent
from src_test.service.harness.summary_context import SummaryContextManager
m=SimpleNamespace(model='test', configuration_hash='0'*64, timeout_seconds=1)
d=DirectorRunner(None,m,contexts=SummaryContextManager(None))
r=SemanticReviewer(None,m)
c=SceneConditionAgent(None,m)
assert d.prompt == prompt_source.snapshot().director.prompt
assert d.context_prompt == prompt_source.snapshot().director.context
assert r.prompt == prompt_source.snapshot().review.prompt
assert c.prompt == prompt_source.snapshot().condition.prompt
try: DirectorRunner(None,m,semantic_version=versions.PREVIOUS_DIRECTOR_VERSION)
except ValueError: pass
else: raise AssertionError('previous version ran')
print(json.dumps({'version':d.semantic_version,'review':r.semantic_version,'storage':versions.CURRENT_STORAGE_VERSION}))
'''
            run = subprocess.run([sys.executable, '-X', 'utf8', '-c', script], cwd=root,
                                 capture_output=True, text=True, encoding='utf-8', timeout=40,
                                 env={**os.environ, 'PYTHONPATH': str(root)})
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(json.loads(run.stdout)['version'], versions.CURRENT_DIRECTOR_VERSION + 2)
            # Current can be reproduced after rotation; tags do not revert to the old recipe tag.
            bundles.build(root, root / '.local/reproduce', version=versions.CURRENT_DIRECTOR_VERSION + 2)
            self.assertFalse(bundles.activate(root, root / '.local/reproduce')['activated'])

    def test_failed_registry_replace_leaves_old_version_usable_and_retryable(self):
        with isolated() as root:
            candidate = root / '.local/next'
            bundles.build(root, candidate)
            before = versions.load_release(root)
            with patch.object(bundles.os, 'replace', side_effect=OSError('simulated interruption')):
                with self.assertRaises(OSError):
                    bundles.activate(root, candidate)
            self.assertEqual(versions.load_release(root), before)
            prompt_source.load_package(root / before['current']['package'], before['current']['version'])
            self.assertTrue(bundles.activate(root, candidate)['activated'])

    def test_competing_activation_and_unsafe_output_are_refused(self):
        with isolated() as root:
            candidate = root / '.local/next'
            bundles.build(root, candidate)
            with bundles.activation_lock(root):
                with self.assertRaisesRegex(bundles.BundleError, 'holds the lock'):
                    bundles.activate(root, candidate)
            with self.assertRaises(bundles.BundleError):
                bundles.build(root, root / versions.load_release(root)['current']['package'] / 'candidate')

    def test_new_runtime_pins_prompt_drafts_and_rejects_changed_executable_contract(self):
        with isolated() as root:
            candidate = root / '.local/next'
            built = bundles.build(root, candidate)
            original = prompt_source.load_package(candidate, built['version']).director.prompt
            bundles.activate(root, candidate)
            path = root / HARNESS / 'prompts/director_scene.md'
            path.write_text('unactivated draft', encoding='utf-8')
            script = "from src_test.service.harness import prompt_source; print(prompt_source.snapshot().director.prompt)"
            def run():
                return subprocess.run([sys.executable, '-X', 'utf8', '-c', script], cwd=root,
                    capture_output=True, text=True, encoding='utf-8', timeout=40,
                    env={**os.environ, 'PYTHONPATH': str(root)})
            first = run()
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(first.stdout.strip(), original.strip())
            path = root / HARNESS / 'short_tools.py'
            path.write_text(path.read_text(encoding='utf-8') + '\n# changed executable contract\n', encoding='utf-8')
            second = run()
            self.assertNotEqual(second.returncode, 0)
            self.assertIn('Executable contract changed', second.stderr)

    def test_self_consistently_resigned_but_incorrect_candidate_is_refused(self):
        with isolated() as root:
            candidate = root / '.local/next'
            built = bundles.build(root, candidate)
            manifest_path = candidate / f"v{built['version']}/manifest.json"
            manifest = bundles.read_json(manifest_path)
            path = manifest_path.parent / 'review.prompt.md'
            changed = 'incorrect but consistently hashed review prompt'
            bundles.write_text(path, changed)
            manifest['review'].update(prompt_chars=len(changed), prompt_sha256=bundles.text_hash(changed))
            bundles.write_json(manifest_path, manifest)
            index_path = candidate / 'variants/index.json'
            index = bundles.read_json(index_path)
            index['source_manifest'] = bundles.text_hash(manifest_path.read_text(encoding='utf-8'))
            bundles.write_json(index_path, index)
            meta = bundles.read_json(candidate / 'candidate.json')
            artifacts = bundles.files(candidate)
            artifacts.pop('candidate.json')
            meta['artifacts'] = artifacts
            meta.pop('id')
            meta['id'] = bundles.digest(meta)
            bundles.write_json(candidate / 'candidate.json', meta)
            with self.assertRaisesRegex(bundles.BundleError, 'differs from current sources'):
                bundles.activate(root, candidate)
