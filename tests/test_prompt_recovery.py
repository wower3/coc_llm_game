"""Same-profile recovery and rejection of historical in-flight execution."""
from src_test.service.harness.versions import CURRENT_DIRECTOR_VERSION
from contextlib import contextmanager
import copy
import os
import unittest
from unittest.mock import patch

from src_test.domain.game.director import DirectorConflict, DirectorModelUnavailable
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
from src_test.config.settings import ModelSettings
from src_test.service.harness import prompt_source
from tests.director_fixtures import ScriptedDirectorModel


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


class StoredSceneRecoveryTests(unittest.TestCase):
    def prepare(self):
        from tests.test_scene_routes import SceneRouteTests
        fixture = SceneRouteTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        return fixture

    def test_current_failed_work_resumes_without_resetting_request_or_calls(self):
        from tests.scene_mode_fixtures import scene_execution
        from tests.test_director_actions import call
        fixture = self.prepare()
        execution = scene_execution(fixture.f)
        old, original, _, _ = fixture.harness([DirectorModelUnavailable()])
        failed = old.reviewed_director.director.run(execution)
        self.assertEqual((failed.status, failed.reserved_calls), ('failed', 1))
        current, model, _, _ = fixture.harness([call('propose_turn', {
            'settlement': {'facts': '调查员实际抵达乙地。', 'scene_after': '乙地'},
            'reply': '你抵达乙地。', 'evidence': ['quote']})])
        resumed = current.reviewed_director.director.run(execution, retry_failed=True)
        self.assertEqual((resumed.status, resumed.reserved_calls), ('draft_ready', 2))
        self.assertEqual(resumed.profile, failed.profile)
        self.assertEqual(model.requests[0], original.requests[0])
        self.assertEqual(model.calls, 1)

    def test_old_or_changed_profile_is_refused_before_any_write_or_call(self):
        from tests.scene_mode_fixtures import scene_execution
        for version, configuration in ((34, ScriptedDirectorModel.configuration_hash), (CURRENT_DIRECTOR_VERSION, 'changed-config')):
            with self.subTest(version=version):
                fixture = self.prepare()
                execution = scene_execution(fixture.f)
                old, _, _, _ = fixture.harness([DirectorModelUnavailable()], version=version)
                old.reviewed_director.director.run(execution)
                before = copy.deepcopy(fixture.db.data)
                with patch.object(ScriptedDirectorModel, 'configuration_hash', configuration):
                    current, model, _, _ = fixture.harness([])
                    with self.assertRaises(DirectorConflict):
                        current.reviewed_director.director.run(execution, retry_failed=True)
                self.assertEqual(model.calls, 0)
                self.assertEqual(fixture.db.data, before)
