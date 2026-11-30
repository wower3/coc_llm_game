from contextlib import redirect_stderr,redirect_stdout
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import publish_scenario
from src_test.infrastructure.content.confirmed_scenario import save_confirmed_bundle
from tests.release_fixtures import confirmed_bundle


class PublishCLITests(unittest.TestCase):
    def test_import_requires_explicit_target_before_configuration(self):
        with patch("sys.argv",["publish_scenario.py","import","--bundle","unused.json","--owner-user-id","operator"]), \
             patch.object(publish_scenario,"load_settings") as settings,redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit):publish_scenario.main()
            settings.assert_not_called()

    def test_default_import_only_validates_without_connecting_or_loading_secrets(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"bundle.json"
            save_confirmed_bundle(confirmed_bundle(),path)
            output=StringIO()
            with patch("sys.argv",["publish_scenario.py","import","--bundle",str(path),"--database","chosen","--owner-user-id","operator"]), \
                 patch.object(publish_scenario,"load_settings") as settings,redirect_stdout(output):
                self.assertEqual(publish_scenario.main(),0)
                settings.assert_not_called()
            self.assertIn('"database_mutated": false',output.getvalue())
            self.assertNotIn("test-only-private-keeper",output.getvalue())


if __name__=="__main__":unittest.main()
