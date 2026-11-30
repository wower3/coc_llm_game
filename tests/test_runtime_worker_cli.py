from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from types import SimpleNamespace
import json
import unittest
from unittest.mock import Mock, patch

from src_test.adapter.cli import runtime_worker


class RuntimeWorkerCLITests(unittest.TestCase):
    def test_plan_and_import_do_not_load_settings_or_open_database(self):
        with patch("src_test.config.settings.load_settings") as settings, redirect_stdout(StringIO()) as output:
            self.assertEqual(runtime_worker.main([]), 0)
        settings.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())["mode"], "plan")

    def test_execution_requires_named_database_and_bounded_count(self):
        for args in (["--execute"], ["--max-jobs","0"], ["--max-jobs","101"]):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                runtime_worker.main(args)

    def test_execute_is_finite_and_closes_executor(self):
        model = Mock()
        settings = SimpleNamespace(database=SimpleNamespace(database="test-db"), director=model, review=model, narration=model,
            narration_render_mode='approved_source')
        executor = Mock()
        executor.run_once.side_effect = [True, True]
        harness = Mock()
        harness.executor.return_value = executor
        with patch("src_test.config.settings.load_settings", return_value=settings), \
                patch("src_test.adapter.runtime_services.runtime_work_factory", return_value="work"), \
                patch("src_test.adapter.runtime_services.assemble_harness", return_value=harness), redirect_stdout(StringIO()) as output:
            code = runtime_worker.main(["--execute","--database","test-db","--max-jobs","2"])
        self.assertEqual(code, 0)
        self.assertEqual(executor.run_once.call_count, 2)
        executor.close.assert_called_once()
        self.assertEqual(json.loads(output.getvalue())["processed"], 2)

    def test_database_mismatch_never_builds_worker(self):
        config = SimpleNamespace(database=SimpleNamespace(database="expected-db"))
        with patch("src_test.config.settings.load_settings", return_value=config), \
                patch("src_test.adapter.runtime_services.runtime_work_factory") as work, redirect_stdout(StringIO()) as output:
            code = runtime_worker.main(["--execute","--database","wrong-db"])
        self.assertEqual(code, 1)
        work.assert_not_called()
        self.assertEqual(json.loads(output.getvalue()), {"error":"worker_unavailable"})

    def test_failure_hides_raw_infrastructure_details(self):
        with patch("src_test.config.settings.load_settings", side_effect=RuntimeError("PRIVATE_SECRET")), redirect_stdout(StringIO()) as output:
            self.assertEqual(runtime_worker.main(["--execute","--database","test-db"]), 1)
        self.assertNotIn("PRIVATE_SECRET", output.getvalue())

    def test_unused_narrator_connection_does_not_block_source_mode_but_rewrite_requires_it(self):
        for mode in ('approved_source','model_rewrite'):
            with self.subTest(mode=mode):
                director,review,narrator=Mock(),Mock(),Mock()
                narrator.require_connection.side_effect=ValueError('unused missing connection')
                config=SimpleNamespace(database=SimpleNamespace(database='test-db'),director=director,review=review,
                    narration=narrator,narration_render_mode=mode)
                executor=Mock();executor.run_once.return_value=False
                harness=Mock();harness.executor.return_value=executor
                with patch('src_test.config.settings.load_settings',return_value=config),patch('src_test.adapter.runtime_services.runtime_work_factory',return_value='work'),patch('src_test.adapter.runtime_services.assemble_harness',return_value=harness),redirect_stdout(StringIO()):
                    code=runtime_worker.main(['--execute','--database','test-db'])
                if mode=='approved_source':
                    self.assertEqual(code,0);narrator.require_connection.assert_not_called()
                else:
                    self.assertEqual(code,1);narrator.require_connection.assert_called_once()
