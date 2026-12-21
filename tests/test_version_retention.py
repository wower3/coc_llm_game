"""Retirement gates do not depend on deleting source-bound or blocked files."""
import importlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts.playtest_scene_mode import VERSION, PREVIOUS_VERSION, SUPPORTED_VERSIONS, load_scene_trial
from src_test.service.harness import versions
from src_test.infrastructure.llm.preparation_model import PreparationModel, PROMPT_ROOT
from src_test.config.settings import ModelSettings

ROOT = Path(__file__).resolve().parents[1]

class VersionRetentionTests(unittest.TestCase):
    def test_retired_scenario_stops_before_reading_any_source(self):
        self.assertEqual(SUPPORTED_VERSIONS, (VERSION, PREVIOUS_VERSION))
        self.assertEqual(len(set(SUPPORTED_VERSIONS)), 2)
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('must not read retired sources')):
            with self.assertRaisesRegex(ValueError, 'unknown scene conditions version'):
                load_scene_trial(ROOT, ROOT / 'unused', version='0.3.0-scene-draft.1')

    def test_current_and_previous_are_explicit_release_choices(self):
        self.assertEqual(versions.RETAINED_DIRECTOR_VERSIONS, (46, 47))
        self.assertEqual(versions.SUPPORTED_DIRECTOR_VERSIONS, (47,))

    def test_preparation_loads_one_stable_current_method(self):
        model = PreparationModel(ModelSettings('test', '', 'https://unused.invalid', 0.1, 1), scene_mode=True)
        for name in ('extract', 'assemble'):
            self.assertEqual(getattr(model, name + '_prompt'),
                             (PROMPT_ROOT / f'preparation_scene_{name}.md').read_text(encoding='utf-8'))

    def test_historical_preparation_api_is_retired(self):
        with self.assertRaises(ImportError):
            importlib.import_module('history.preparation_model')

    def test_retirement_registry_keeps_cleanup_state_explicit(self):
        registry = json.loads((ROOT / 'history/retention.json').read_text(encoding='utf-8'))
        self.assertTrue(registry['preparation']['current_only'])
        self.assertTrue(registry['preparation']['append_preferred'])
        self.assertIn('history/harness/assembled/v34', registry['retired_paths'])
        self.assertIn('src_test/service/harness/assembled/v35', registry['retired_paths'])
        for entry in (versions.RELEASE["current"], versions.RELEASE["previous"]):
            self.assertNotIn(f"{entry['package']}/v{entry['version']}", registry['retired_paths'])
        self.assertIn('history/harness/assembled/v33', registry['retired_paths'])
