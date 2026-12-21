"""Public version choices all point to the one current development runtime."""
import unittest
from pathlib import Path
from src_test.service.harness import versions, prompt_source
from scripts import version_table
ROOT = Path(__file__).resolve().parents[1]

class CurrentVersionTests(unittest.TestCase):
    def test_document_matches_current_manifest(self):
        document = (ROOT / 'docs/版本管理表.md').read_text(encoding='utf-8')
        self.assertEqual(document, version_table.replace(document, version_table.block()))

    def test_only_current_version_is_executable(self):
        self.assertEqual(versions.SUPPORTED_DIRECTOR_VERSIONS, (versions.CURRENT_DIRECTOR_VERSION,))
        self.assertEqual(versions.savepoint_versions(), versions.SUPPORTED_DIRECTOR_VERSIONS)
        self.assertEqual(prompt_source.available(), versions.SUPPORTED_DIRECTOR_VERSIONS)
        self.assertEqual([p.name for p in prompt_source.ROOT.glob('v[0-9]*')], [f'v{versions.CURRENT_DIRECTOR_VERSION}'])
        for version in (0, 9, 30, 31, 34, versions.PREVIOUS_DIRECTOR_VERSION, versions.CURRENT_DIRECTOR_VERSION + 1):
            with self.subTest(version=version), self.assertRaises(ValueError):
                versions.storage_version_for(version)

    def test_role_and_storage_versions_match(self):
        self.assertEqual(versions.review_version_for(versions.CURRENT_DIRECTOR_VERSION), 26)
        self.assertEqual(versions.storage_version_for(versions.CURRENT_DIRECTOR_VERSION), 31)
        self.assertEqual(prompt_source.snapshot().review_version, versions.CURRENT_REVIEW_VERSION)

    def test_old_scene_savepoint_is_a_data_source_only(self):
        self.assertTrue(versions.supported_savepoint_source(31))
        self.assertFalse(versions.supported_savepoint_source(9))
        self.assertFalse(versions.supported_savepoint_source(versions.CURRENT_DIRECTOR_VERSION + 1))

    def test_launcher_defaults_and_choices_are_current_only(self):
        from scripts import playtest
        from scripts import playtest_savepoints
        parser = playtest.build_parser()
        self.assertEqual(parser.parse_args(['serve']).harness_version, versions.CURRENT_DIRECTOR_VERSION)
        self.assertEqual(parser.parse_args(['serve']).budget_multiplier, 2)
        self.assertEqual(playtest_savepoints.parser().parse_args(['clone', '--instance', 'spcase']).harness_version, versions.CURRENT_DIRECTOR_VERSION)
        import contextlib, io
        for build, argv in ((playtest.build_parser, ['serve']), (playtest_savepoints.parser, ['clone','--instance','spcase'])):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                build().parse_args([*argv, '--harness-version', str(versions.PREVIOUS_DIRECTOR_VERSION)])
