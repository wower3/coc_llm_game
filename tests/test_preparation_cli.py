from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import prepare_scenario
from src_test.config.settings import DatabaseSettings


class PreparationCLITests(unittest.TestCase):
    def test_explicit_database_is_required_before_config_or_connection(self):
        with patch("sys.argv",["prepare_scenario.py","--owner-user-id","operator","status","--task-id","task"]), \
             patch.object(prepare_scenario,"load_settings") as settings, redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit):
                prepare_scenario.main()
            settings.assert_not_called()

    def test_invalid_step_budget_does_not_contact_model_or_database(self):
        output=StringIO()
        with patch("sys.argv",["prepare_scenario.py","--database","chosen","--owner-user-id","operator",
            "step","--task-id","task","--max-steps","999"]), patch.object(prepare_scenario,"load_settings") as settings, \
            redirect_stdout(output):
            self.assertEqual(prepare_scenario.main(),1)
            settings.assert_not_called()
        self.assertNotIn("password",output.getvalue())

    def test_status_requires_owner_and_does_not_step_model(self):
        output=StringIO()
        settings=SimpleNamespace(database=DatabaseSettings("unused",3306,"unused","not-used","unused"),
            director=None,preparation="model-settings",preparation_max_calls=6)
        with patch("sys.argv",["prepare_scenario.py","--database","chosen","--owner-user-id","operator","status","--task-id","task"]), \
            patch.object(prepare_scenario,"load_settings",return_value=settings), \
            patch.object(prepare_scenario,"PreparationModel") as model, patch.object(prepare_scenario,"ContentService") as service, \
            patch.object(prepare_scenario,"PreparationExecutor") as executor, redirect_stdout(output):
            service.return_value.get.return_value.model_dump_json.return_value='{"status":"queued"}'
            self.assertEqual(prepare_scenario.main(),0)
            executor.assert_not_called()
            model.return_value.extract.assert_not_called()
            self.assertEqual(service.return_value.get.call_args.args[0].user_id,"operator")


if __name__=="__main__":
    unittest.main()
