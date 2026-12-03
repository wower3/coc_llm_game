"""Frozen scene variants preserve production identities, mounting and old recovery."""
from itertools import product
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src_test.adapter.runtime_services import assemble_harness
from src_test.config.settings import DatabaseSettings, Settings
from src_test.domain.game.director import DirectorConflict
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
from src_test.service.harness import prompt_source, versions
from tests.fakes_runtime import MemoryDatabase
from tests.test_prompt_recovery import production_model, source


def compose(version, flags=(True, True, True, False), tokens=16384):
    model = production_model(tokens)
    settings = Settings(director=model.settings, summary=model.settings, review=model.settings,
                        database=DatabaseSettings('', 3306, '', '', ''), max_model_calls=48, max_revisions=4)
    return assemble_harness(MemoryDatabase().work, settings, director_model=model, review_model=model,
        condition_model=model, narration_model=model, output_model=model, director_semantic_version=version,
        budget_multiplier=2, relaxed_execution_budget=True, mount_runtime_knowledge=flags[0],
        mount_memory=flags[1], mount_knowledge_sharing=flags[2], direct_investigator_value=flags[3]).reviewed_director


class SceneSnapshotAssemblyTests(unittest.TestCase):
    def setUp(self):
        guard = patch.object(CompatibleDirectorModel, 'respond', side_effect=AssertionError('no provider requests'))
        guard.start(); self.addCleanup(guard.stop)
        self.addCleanup(prompt_source.clear_cache)

    def test_all_scene_mounts_match_reference_including_compatibility_maps(self):
        for version in versions.savepoint_versions():
            for flags in product((False, True), repeat=4):
                with self.subTest(version=version, flags=flags):
                    with source('code'):
                        live = compose(version, flags)
                    with source('snapshot'):
                        frozen = compose(version, flags)
                    for name in ('prompt', 'tools', 'skill_packages', 'progress_skill', 'profile',
                                 'tool_profiles', 'brief_tool_profiles', 'short_reference_profiles',
                                 'paced_profiles', 'required_check_profiles', 'agent_push_profiles'):
                        self.assertEqual(getattr(live.director, name), getattr(frozen.director, name), name)
                    for name in vars(live.director):
                        if name.endswith('_profile'):
                            self.assertEqual(getattr(live.director, name), getattr(frozen.director, name), name)
                    for name in ('prompt', 'tools', 'profile', 'schema', 'fact_summary_prompt'):
                        self.assertEqual(getattr(live.reviewer, name), getattr(frozen.reviewer, name), name)
                    self.assertEqual(live.condition_agent.profile, frozen.condition_agent.profile)

    def test_actual_room_mounts_use_no_legacy_assembly_in_auto_mode(self):
        with source('auto'), patch('src_test.service.harness.legacy_director_runner_assembly.initialize_director',
                                    side_effect=AssertionError('legacy Director assembly ran')), \
                patch('src_test.service.harness.legacy_semantic_reviewer_assembly.initialize_reviewer',
                      side_effect=AssertionError('legacy reviewer assembly ran')):
            room = compose(versions.CURRENT_DIRECTOR_VERSION, (False, False, False, True))
            self.assertEqual(room.director.semantic_version, versions.CURRENT_DIRECTOR_VERSION)
            self.assertTrue(room.director.direct_investigator_value)
            self.assertFalse(room.director.mount_memory)
            self.assertEqual(room.director.profile.configuration_hash, room.director.model.configuration_hash)

    def test_visited_route_versions_restore_at_original_room_mounts(self):
        flags = (False, False, False, True)
        with source('auto'):
            current = compose(versions.CURRENT_DIRECTOR_VERSION, flags).director
            for version in (31, 33, 34):
                with self.subTest(version=version):
                    previous = compose(version, flags).director
                    restored = current._resume_runner(previous.profile)
                    self.assertEqual(restored.profile, previous.profile)
                    self.assertEqual(restored.tools, previous.tools)
                    self.assertEqual((restored.mount_runtime_knowledge, restored.mount_memory,
                                      restored.mount_knowledge_sharing, restored.direct_investigator_value), flags)
                    self.assertFalse(restored.resume)

    def test_changed_actual_configuration_still_rejects_recovery(self):
        flags = (False, False, False, True)
        with source('auto'):
            previous = compose(34, flags, tokens=8192).director
            current = compose(35, flags, tokens=16384).director
            with self.assertRaises(DirectorConflict):
                current._resume_runner(previous.profile)

    def test_missing_or_changed_variant_never_falls_back_to_code(self):
        original = prompt_source.ROOT
        with TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(original / 'v35', root / 'v35')
            shutil.copytree(original / 'variants', root / 'variants')
            with patch.object(prompt_source, 'ROOT', root), source('auto'):
                index = json.loads((root / 'variants/index.json').read_text(encoding='utf-8'))
                key = '35:1:1:0001'
                tools = root / 'variants/objects' / (index['directors'][key]['tools'] + '.json')
                tools.write_text(tools.read_text(encoding='utf-8') + ' ', encoding='utf-8')
                with self.assertRaises(prompt_source.SnapshotMismatch):
                    compose(35, (False, False, False, True))
                del index['directors'][key]
                (root / 'variants/index.json').write_text(json.dumps(index), encoding='utf-8')
                prompt_source.clear_cache()
                with self.assertRaises(prompt_source.SnapshotUnavailable):
                    compose(35, (False, False, False, True))
