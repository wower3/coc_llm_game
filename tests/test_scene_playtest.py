"""The public start command must match the selected pinned input profile."""
from types import SimpleNamespace
import unittest
from scripts.playtest import opening_action


class ScenePlaytestEntryTests(unittest.TestCase):
    def test_opening_instruction_uses_real_cli_flags_and_preserves_old_profiles(self):
        old=opening_action(SimpleNamespace(harness_version=30,room_materials=False))
        room=opening_action(SimpleNamespace(harness_version=30,room_materials=True))
        native=opening_action(SimpleNamespace(harness_version=31,room_materials=False))
        self.assertIn('[m01]',old);self.assertIn('阶段',old)
        self.assertNotIn('[m01]',room);self.assertIn('阶段',room)
        self.assertNotIn('[m01]',native);self.assertNotIn('阶段',native)

    def test_new_permission_draft_and_previous_draft_both_require_exact_content_approval(self):
        import json
        from pathlib import Path
        from unittest.mock import patch
        from scripts.playtest_scene_mode import load_scene_trial,SUPPORTED_VERSIONS
        root=Path(__file__).resolve().parents[1]
        for version in SUPPORTED_VERSIONS:
            raw=json.dumps({'version':version,'status':'awaiting_human_review'}).encode('utf-8')
            with self.subTest(version=version),patch.object(Path,'read_bytes',return_value=raw), \
                    self.assertRaisesRegex(ValueError,'need review of this exact draft'):
                load_scene_trial(root,root/'unused-original-source',version=version)

    def test_unrecognized_scene_version_cannot_choose_an_arbitrary_source_path(self):
        from pathlib import Path
        from scripts.playtest_scene_mode import load_scene_trial
        with self.assertRaisesRegex(ValueError,'unknown scene conditions version'):
            load_scene_trial(Path(__file__).resolve().parents[1],'unused',version='../../other',allow_draft=True)
