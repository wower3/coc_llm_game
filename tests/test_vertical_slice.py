"""Full new-room orchestration, frozen evaluation and private failed-call evidence."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from evals.vertical_slice import runner
from evals.progress_alignment.runner import CallBudget
from scripts import evaluate_vertical_slice
from src_test.domain.game.director import DirectorModelError, DirectorProtocolError
from tests.fakes_runtime import MemoryDatabase
from tests.test_game_entry import settings
from tests.vertical_fixtures import models_for_journey


class VerticalSliceTests(unittest.TestCase):
    def test_both_frozen_journeys_from_new_rooms_complete_all_four_roles(self):
        for case in runner.load_registry()["trajectories"]:
            db = MemoryDatabase()
            captured = []
            def builder(f,trajectory):
                models = models_for_journey(f,trajectory,database=db)
                captured.extend(models)
                return models
            evidence = []
            result = runner.run_trajectory(db.work,settings(),case,builder,save=lambda name,value:evidence.append(value))
            self.assertEqual(len(result["steps"]),len(case["steps"]))
            for step in result["steps"]:
                self.assertEqual(step["status"],"completed")
                self.assertEqual(step["processing"]["narration"],"succeeded")
                self.assertEqual(step["processing"]["publication"],"queued")
                self.assertEqual(step["settlement_count"],1)
                self.assertEqual(step["prepared_messages"],1)
                self.assertTrue(step["phase_matches"] and step["audience_matches"])
                self.assertFalse(step["actual_delivery"])
                self.assertEqual(step["source_event_ids_completed"],[])
            self.assertEqual([m.calls for m in captured],[2*len(case["steps"]),len(case["steps"]),len(case["steps"]),len(case["steps"])])
            self.assertEqual(len(evidence),len(case["steps"]))
            for model in captured:
                serialized = json.dumps(model.requests,ensure_ascii=False)
                self.assertNotIn('"rubric"',serialized)
                self.assertNotIn('"trajectory_id"',serialized)
            # Derived Director memories/plans never enter narrator or output reviewer.
            for model in captured[2:]:
                serialized = json.dumps(model.requests,ensure_ascii=False)
                self.assertNotIn("opening-plan-1",serialized)
                self.assertNotIn("source-card",serialized)

    def test_stopped_director_does_not_publish(self):
        db = MemoryDatabase()
        from tests.director_fixtures import ScriptedDirectorModel
        def builder(f,case):
            return (ScriptedDirectorModel([DirectorModelError(code="provider_timeout")]),
                    ScriptedDirectorModel([]),ScriptedDirectorModel([]),ScriptedDirectorModel([]))
        result = runner.run_trajectory(db.work,settings(),runner.load_registry()["trajectories"][0],builder)
        self.assertEqual(len(result["steps"]),1)
        self.assertEqual(result["steps"][0]["prepared_messages"],0)
        self.assertEqual(result["steps"][0]["processing"]["director"],"failed")
        self.assertEqual(len(db.data["turns"]),1)

    def test_next_turn_waits_for_real_publication_without_fake_delivery(self):
        db = MemoryDatabase()
        registry = runner.load_registry()
        case = {"id":"sequential_publication_control", "steps":[registry["trajectories"][0]["steps"][0],
                registry["trajectories"][1]["steps"][0]]}
        result = runner.run_trajectory(db.work,settings(),case,models_for_journey)
        self.assertEqual(result["steps"][0]["status"],"completed")
        self.assertEqual(result["steps"][1]["status"],"accepted")
        self.assertEqual(result["steps"][1]["execution_boundary"],"prior_output_not_delivered")
        self.assertEqual(result["steps"][1]["settlement_count"],0)
        self.assertEqual(len(db.data["outbox"]),1)
        self.assertEqual(len(db.data["turns"]),2)

    def test_default_cli_lists_plan_without_loading_settings_or_model(self):
        output = StringIO()
        with patch("src_test.config.settings.load_settings",side_effect=AssertionError("must not load")), \
                patch.object(runner.CompatibleDirectorModel,"respond",side_effect=AssertionError("no model")),redirect_stdout(output):
            code = evaluate_vertical_slice.main([])
        self.assertEqual(code,0)
        self.assertEqual(json.loads(output.getvalue())["model_called"],False)
        self.assertEqual(json.loads(output.getvalue())["external_call_limit"],36)

    def test_failed_actual_call_is_saved_before_invoke_and_keeps_precharge(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            budget = CallBudget(1,directory/"reservations.jsonl")
            model = runner.CapturedModel(settings().director,"director","test",directory,budget)
            def fail(messages,tools):
                saved = json.loads((directory/"test_director.json").read_text(encoding="utf-8"))
                self.assertEqual(saved["calls"][0]["status"],"reserved")
                raise DirectorModelError(code="provider_timeout")
            with patch.object(model.delegate,"respond",side_effect=fail):
                with self.assertRaises(DirectorModelError):
                    model.respond([{"role":"user","content":"test-only"}],())
            saved = json.loads((directory/"test_director.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["calls"][0]["error_code"],"provider_timeout")
            self.assertEqual(budget.reserved,1)
            with self.assertRaises(DirectorModelError):
                model.respond([],())
            self.assertEqual(budget.reserved,1)

    def test_protocol_failure_capture_contains_only_allowlisted_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            model = runner.CapturedModel(settings().director, "director", "test", directory,
                                         CallBudget(1, directory / "reservations.jsonl"))
            error = DirectorProtocolError("PRIVATE_BODY", stage="tool_arguments_json", reason="json_syntax", tool_index=0)
            with patch.object(model.delegate, "respond", side_effect=error), self.assertRaises(DirectorProtocolError):
                model.respond([], ())
            raw = (directory / "test_director.json").read_text(encoding="utf-8")
            self.assertNotIn("PRIVATE_BODY", raw)
            call = json.loads(raw)["calls"][0]
            self.assertNotIn("reply", call)
            self.assertEqual(call["error_diagnostics"], error.diagnostics)

    def test_existing_run_directory_refuses_model_rebilling(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder)/"c009_existing").mkdir()
            with patch.object(runner.CompatibleDirectorModel,"respond",side_effect=AssertionError("must not call")):
                with self.assertRaises(FileExistsError):
                    runner.run_actual(settings(),"c009_existing",private_root=folder)

    def test_evaluation_manifest_marks_interrupted_without_raw_exception(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(runner,"run_trajectory",side_effect=RuntimeError("PRIVATE_DIAGNOSTIC")):
                directory,result = runner.run_actual(settings(),"c009_interruption",private_root=folder)
            self.assertEqual(result["status"],"interrupted")
            self.assertEqual(result["external_precharges"],0)
            self.assertNotIn("PRIVATE_DIAGNOSTIC",(directory/"manifest.json").read_text(encoding="utf-8"))
