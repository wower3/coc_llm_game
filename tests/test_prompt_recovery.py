"""Production identities and actual recovery paths, without provider or SQL requests."""
from contextlib import contextmanager
import os
import unittest
from unittest.mock import patch

from src_test.adapter.runtime_services import assemble_harness
from src_test.config.settings import DatabaseSettings, ModelSettings, Settings
from src_test.domain.game.director import DirectorConflict, DirectorModelUnavailable
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
from src_test.service.harness import prompt_source
from tests.director_fixtures import ScriptedDirectorModel
from tests.fakes_runtime import MemoryDatabase


@contextmanager
def source(name):
    with patch.dict(os.environ, {prompt_source.MODE_ENV: name}):
        prompt_source.clear_cache()
        try:
            yield
        finally:
            prompt_source.clear_cache()


def production_model(tokens=8192):
    return CompatibleDirectorModel(ModelSettings('recovery-no-network', '', 'https://unused.invalid',
                                                 0.1, 0.1, max_output_tokens=tokens))


def compose(version, tokens=8192, multiplier=1):
    model = production_model(tokens)
    settings = Settings(director=model.settings, summary=model.settings,
                        database=DatabaseSettings('', 3306, '', '', ''),
                        max_model_calls=48, max_revisions=4)
    return assemble_harness(MemoryDatabase().work, settings,
        director_model=model, review_model=model, condition_model=model,
        narration_model=ScriptedDirectorModel([]), output_model=ScriptedDirectorModel([]),
        director_semantic_version=version, budget_multiplier=multiplier).reviewed_director


class ProductionIdentityTests(unittest.TestCase):
    def setUp(self):
        no_requests = patch.object(CompatibleDirectorModel, 'respond',
                                   side_effect=AssertionError('No provider request is allowed'))
        no_requests.start()
        self.addCleanup(no_requests.stop)

    def test_code_and_snapshot_keep_actual_model_profiles_equal(self):
        for version in (9, 22, 31, 34, 35):
            with self.subTest(version=version):
                with source('code'):
                    live = compose(version)
                with source('snapshot'):
                    frozen = compose(version)
                self.assertEqual(live.director.profile, frozen.director.profile)
                self.assertEqual(live.reviewer.profile, frozen.reviewer.profile)
                self.assertEqual(frozen.director.profile.configuration_hash,
                                 frozen.director.model.configuration_hash)
                if live.condition_agent is not None:
                    self.assertEqual(live.condition_agent.profile, frozen.condition_agent.profile)

    def test_snapshot_profile_changes_when_real_model_parameters_change(self):
        with source('snapshot'):
            first, second = compose(35, 8192), compose(35, 16384)
        self.assertNotEqual(first.director.profile.configuration_hash,
                            second.director.profile.configuration_hash)
        self.assertNotEqual(first.reviewer.profile.configuration_hash,
                            second.reviewer.profile.configuration_hash)

    def test_live_configuration_resolves_the_original_version(self):
        with source('code'):
            current = compose(35).director
            for version in (9, 22, 26, 28, 30, 31, 34):
                with self.subTest(version=version):
                    previous = compose(version).director
                    restored = current._resume_runner(previous.profile)
                    self.assertEqual(restored.semantic_version, version)
                    self.assertEqual(restored.profile, previous.profile)
                    self.assertFalse(restored.resume)

    def test_rebuilt_old_skills_and_contracts_match_original_behavior(self):
        for mode in ('code', 'snapshot'):
            with source(mode):
                current = compose(35).director
                for version in (9, 17, 22, 26, 30, 31, 34):
                    with self.subTest(mode=mode, version=version):
                        previous = compose(version).director
                        restored = current._resume_runner(previous.profile)
                        self.assertEqual(restored.progress_skill, previous.progress_skill)
                        self.assertEqual(restored.tool_contracts_v2, previous.tool_contracts_v2)
                        self.assertEqual(restored.skill_packages, previous.skill_packages)
                        self.assertEqual(restored.tools, previous.tools)
                        self.assertEqual(restored.profile, previous.profile)

    def test_recovery_preserves_stored_limits_when_current_limits_differ(self):
        with source('code'):
            previous = compose(34).director
            current = compose(35, multiplier=2).director
            restored = current._resume_runner(previous.profile)
        self.assertEqual(restored.limits, previous.limits)
        self.assertEqual(restored.profile, previous.profile)
        self.assertNotEqual(restored.limits, current.limits)

    def test_changed_model_configuration_cannot_be_resumed(self):
        for mode in ('code', 'snapshot'):
            with source(mode):
                previous, current = compose(34, 8192).director, compose(35, 16384).director
                with self.subTest(mode=mode), self.assertRaises(DirectorConflict):
                    current._resume_runner(previous.profile)

    def test_faulty_old_snapshot_identity_is_not_silently_rewritten(self):
        with source('snapshot'):
            current = compose(35).director
            stale = current.profile.model_copy(update={
                'configuration_hash': prompt_source.snapshot(35).director.configuration_hash})
            before = stale.model_dump(mode='json')
            self.assertNotEqual(stale.configuration_hash, current.model.configuration_hash)
            with self.assertRaises(DirectorConflict):
                current._resume_runner(stale)
            self.assertEqual(stale.model_dump(mode='json'), before)


class StoredSceneRecoveryTests(unittest.TestCase):
    def prepare(self):
        from tests.test_scene_routes import SceneRouteTests
        fixture = SceneRouteTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        return fixture

    def resume(self, original_source, restored_source, *, changed_configuration=False):
        from tests.scene_mode_fixtures import scene_execution
        from tests.test_director_actions import call
        fixture = self.prepare()
        execution = scene_execution(fixture.f)
        original_config = production_model().configuration_hash
        next_config = production_model(16384).configuration_hash if changed_configuration else original_config
        with source(original_source), patch.object(ScriptedDirectorModel, 'configuration_hash', original_config):
            old, original, _, _ = fixture.harness([DirectorModelUnavailable()], version=34)
            failed = old.reviewed_director.director.run(execution)
        self.assertEqual((failed.status, failed.reserved_calls), ('failed', 1))
        with source(restored_source), patch.object(ScriptedDirectorModel, 'configuration_hash', next_config):
            current, model, _, _ = fixture.harness([call('propose_turn', {
                'settlement': {'facts': '调查员实际抵达乙地。', 'scene_after': '乙地'},
                'reply': '你抵达乙地。', 'evidence': ['quote']})], version=35)
            if changed_configuration:
                with self.assertRaises(DirectorConflict):
                    current.reviewed_director.director.run(execution, retry_failed=True)
                self.assertEqual(model.calls, 0)
                return
            restored = current.reviewed_director.director.run(execution, retry_failed=True)
        self.assertEqual((restored.status, restored.reserved_calls), ('draft_ready', 2))
        self.assertEqual(restored.profile, failed.profile)
        self.assertEqual(model.requests[0], original.requests[0])
        self.assertEqual(model.calls, 1)

    def test_real_config_code_record_continues_in_code(self):
        self.resume('code', 'code')

    def test_real_config_code_record_continues_with_frozen_source(self):
        self.resume('code', 'snapshot')

    def test_real_config_snapshot_record_continues_in_code(self):
        self.resume('snapshot', 'code')

    def test_configuration_change_does_not_call_model_or_reset_old_attempt(self):
        self.resume('code', 'code', changed_configuration=True)


if __name__ == '__main__':
    unittest.main()
