from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import provision_account
from src_test.config.settings import DatabaseSettings


class ProvisionCLITests(unittest.TestCase):
    def test_requires_explicit_target_and_has_no_password_argument(self):
        for argv in (["provision_account.py"], ["provision_account.py", "--database", "test",
                      "--login", "test-user", "--password", "do-not-use-command-line"]):
            with patch("sys.argv", argv), patch.object(provision_account, "getpass") as prompt, \
                 redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                provision_account.main()
            prompt.assert_not_called()

    def test_password_mismatch_prevents_connection_and_is_redacted(self):
        output = StringIO()
        with patch("sys.argv", ["provision_account.py", "--database", "test", "--login", "test-user"]), \
             patch.object(provision_account, "getpass", side_effect=["private-first", "private-second"]), \
             patch.object(provision_account, "mysql_connection_factory") as factory, redirect_stdout(output):
            self.assertEqual(provision_account.main(), 1)
            factory.assert_not_called()
        self.assertNotIn("private", output.getvalue())

    def test_success_uses_explicit_database_without_printing_password(self):
        output = StringIO()
        config = SimpleNamespace(database=DatabaseSettings(host="unused", port=3306, user="unused",
            password="unused", database="original"))
        with patch("sys.argv", ["provision_account.py", "--database", "chosen", "--login", "test-user"]), \
             patch.object(provision_account, "getpass", return_value="private-password"), \
             patch.object(provision_account, "load_settings", return_value=config), \
             patch.object(provision_account, "mysql_connection_factory") as factory, \
             patch.object(provision_account, "AuthService") as service, redirect_stdout(output):
            service.return_value.provision.return_value.user_id = "test-only-id"
            self.assertEqual(provision_account.main(), 0)
            self.assertEqual(factory.call_args.args[0].database, "chosen")
            service.return_value.provision.assert_called_once_with("test-user", "private-password")
        self.assertNotIn("private-password", output.getvalue())


if __name__ == "__main__":
    unittest.main()
