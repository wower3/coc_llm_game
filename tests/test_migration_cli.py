from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import migrate_database
from src_test.config.settings import DatabaseSettings


class MigrationCLITests(unittest.TestCase):
    def config(self):
        return SimpleNamespace(database=DatabaseSettings(
            host="unused", port=3306, user="unused", password="not-used", database="original_database"))

    def test_target_database_is_required_before_configuration_or_connection(self):
        with patch("sys.argv", ["migrate_database.py"]), patch.object(migrate_database, "load_settings") as config:
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as caught:
                migrate_database.main()
            self.assertEqual(caught.exception.code, 2)
            config.assert_not_called()

    def test_default_only_reads_status_in_explicit_target(self):
        output = StringIO()
        with patch("sys.argv", ["migrate_database.py", "--database", "chosen_database"]), \
             patch.object(migrate_database, "load_settings", return_value=self.config()), \
             patch.object(migrate_database, "mysql_connection_factory") as factory, \
             patch.object(migrate_database, "MigrationRunner") as runner, redirect_stdout(output):
            runner.return_value.status.return_value = ({"version": "0001_runtime_base", "applied": False},)
            self.assertEqual(migrate_database.main(), 0)
            runner.return_value.apply.assert_not_called()
            self.assertEqual(factory.call_args.args[0].database, "chosen_database")
        self.assertEqual(json.loads(output.getvalue())["applied_now"], [])

    def test_apply_flag_runs_migration(self):
        with patch("sys.argv", ["migrate_database.py", "--database", "chosen_database", "--apply"]), \
             patch.object(migrate_database, "load_settings", return_value=self.config()), \
             patch.object(migrate_database, "mysql_connection_factory"), \
             patch.object(migrate_database, "MigrationRunner") as runner, redirect_stdout(StringIO()):
            runner.return_value.apply.return_value = ("0001_runtime_base",)
            runner.return_value.status.return_value = ()
            self.assertEqual(migrate_database.main(), 0)
            runner.return_value.apply.assert_called_once()

    def test_errors_do_not_echo_credentials_or_database_payloads(self):
        output = StringIO()
        with patch("sys.argv", ["migrate_database.py", "--database", "chosen_database"]), \
             patch.object(migrate_database, "load_settings", return_value=self.config()), \
             patch.object(migrate_database, "mysql_connection_factory"), \
             patch.object(migrate_database, "MigrationRunner") as runner, redirect_stdout(output):
            runner.return_value.status.side_effect = RuntimeError("private-password-should-not-appear")
            self.assertEqual(migrate_database.main(), 1)
        self.assertNotIn("private-password", output.getvalue())
        self.assertEqual(json.loads(output.getvalue())["error_type"], "RuntimeError")


if __name__ == "__main__":
    unittest.main()
