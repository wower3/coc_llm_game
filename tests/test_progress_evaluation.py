from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from evals.progress_alignment.fixtures import build_case, simulate_takeover
from evals.progress_alignment.runner import CallBudget, evaluate_sample, load_registry, run_evaluation
from src_test.config.settings import ModelSettings
from src_test.domain.game.director import DirectorLimits
from src_test.service.harness.director_runner import DirectorRunner, work_id
from tests.director_fixtures import ScriptedDirectorModel, draft_data
from tests.memory_fixtures import approved_slice


def final(data=None):return {"content":json.dumps(data or draft_data("phase_cemetery_visit",source_ids=("ex_arrival",)),ensure_ascii=False)}


class ProgressEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.registry=load_registry()
        self.case=self.registry["cases"][0]
        self.settings=ModelSettings(model="test-only",api_key="never-write-this-secret",base_url="https://test.invalid",
            temperature=0.7,timeout_seconds=1)
        self.limits=DirectorLimits(**self.registry["sample_limits"])

    def test_all_registered_cases_use_real_program_records_and_no_gold_in_prompt(self):
        self.assertEqual(len(self.registry["cases"]),10)
        self.assertEqual(sum(c["source_kind"]=="confirmed_slice" for c in self.registry["cases"]),8)
        for case in self.registry["cases"]:
            with self.subTest(case=case["id"]):
                database,execution,frame,bundle=build_case(case)
                self.assertEqual(frame.data["runtime_confirmed"]["progress"]["confirmed_phase_id"],case["expected_phase"])
                self.assertNotIn("rubrics",json.dumps(frame.messages))
                self.assertNotIn(case["id"],json.dumps(frame.messages))
                if case["source_kind"]=="confirmed_slice":self.assertEqual(bundle.bundle_hash,approved_slice().bundle_hash)
                else:self.assertIn("test-only-not-human",bundle.confirmation.confirmation_id)

    def test_two_optional_orders_have_same_facts_but_different_latest_anchor(self):
        frames=[build_case(c)[2].data["runtime_confirmed"] for c in self.registry["cases"] if c["id"].startswith(("g05_","g06_"))]
        self.assertEqual({r["event_id"] for r in frames[0]["recent_occurrences"]},{r["event_id"] for r in frames[1]["recent_occurrences"]})
        self.assertNotEqual(frames[0]["latest_occurrence_anchor"]["event_id"],frames[1]["latest_occurrence_anchor"]["event_id"])

    def test_failed_check_is_persisted_and_unapplied(self):
        case=next(c for c in self.registry["cases"] if c["id"]=="g08_failed_check")
        db,execution,frame,_=build_case(case)
        with db.work() as work:check=work.checks.for_turn("room-a",execution.claim.turn_id)[0]
        self.assertFalse(check.outcome.passed)
        self.assertIsNone(check.applied_state_version)
        self.assertTrue(frame.data["runtime_confirmed"]["current_calculations_pending_settlement"])

    def test_takeover_reserves_no_network_call_and_keeps_cumulative_budget(self):
        case=next(c for c in self.registry["cases"] if c["id"]=="g07_takeover_revisit")
        db,execution,_,_=build_case(case)
        model=ScriptedDirectorModel([final()])
        factory=lambda selected:DirectorRunner(db.work,selected,limits=self.limits)
        fresh=simulate_takeover(db,execution,factory,model)
        self.assertEqual(model.calls,0)
        self.assertNotEqual(fresh.claim.lease_id,execution.claim.lease_id)
        self.assertEqual(factory(model).run(fresh).reserved_calls,2)

    def sample(self,replies,*,limit=60):
        directory=tempfile.TemporaryDirectory();self.addCleanup(directory.cleanup)
        path=Path(directory.name)
        model=ScriptedDirectorModel(replies)
        result=evaluate_sample(self.case,1,self.settings,path,CallBudget(limit,path/"reservations.jsonl"),
            self.limits,model_factory=lambda settings:model)
        evidence=json.loads((path/(self.case["id"]+"-r1.json")).read_text(encoding="utf-8"))
        return result,evidence,model,path

    def test_first_rejected_candidate_is_not_hidden_by_a_repaired_final_answer(self):
        bad=draft_data("invented_phase",source_ids=("ex_arrival",))
        result,evidence,_,_=self.sample([final(bad),final()])
        self.assertEqual(result["status"],"draft_ready")
        self.assertFalse(result["first_candidate"]["phase_matches"])
        self.assertTrue(result["last_candidate"]["phase_matches"])
        self.assertEqual(result["revisions"],1)
        self.assertIn("confirmed_phase_id_mismatch",str(result["first_candidate"]["validation_paths"]))
        self.assertEqual(len(evidence["calls"]),2)

    def test_structural_success_is_not_automatically_graded_as_semantic_success(self):
        bad=draft_data("phase_cemetery_visit",source_ids=("ex_arrival",))
        bad["proposal"]["action"]["approach"]="未列出这个办法，所以直接禁止，不考虑背景。"
        result,_,_,_=self.sample([final(bad)])
        self.assertEqual(result["status"],"draft_ready")
        self.assertEqual(result["semantic_review"],"pending")
        self.assertTrue(result["world_unchanged"])

    def test_global_budget_stops_before_an_additional_provider_request(self):
        reply={"tool_calls":[{"id":"read-1","name":"scenario_excerpt","arguments":{"excerpt_id":"ex_arrival"}}]}
        result,_,model,path=self.sample([reply,final()],limit=1)
        self.assertEqual(model.calls,1)
        self.assertEqual(result["status"],"failed")
        self.assertEqual(len((path/"reservations.jsonl").read_text().splitlines()),1)

    def test_raw_provider_error_and_credentials_do_not_enter_evidence(self):
        result,evidence,_,_=self.sample([RuntimeError("sensitive-provider-body")])
        body=json.dumps(evidence)
        self.assertNotIn("sensitive-provider-body",body)
        self.assertNotIn(self.settings.api_key,body)
        self.assertEqual(result["status"],"evaluation_interrupted")

    def test_existing_run_directory_prevents_automatic_replay(self):
        with tempfile.TemporaryDirectory() as directory,redirect_stdout(io.StringIO()):
            root=Path(directory)
            (root/"existing").mkdir()
            with patch("evals.progress_alignment.runner.CompatibleDirectorModel") as model:
                with self.assertRaises(FileExistsError):run_evaluation(self.settings,"existing",private_root=root,
                    selected_ids=[self.case["id"]],model_factory=model)
                model.assert_not_called()
            with self.assertRaises(ValueError):run_evaluation(self.settings,"../outside",private_root=root)

    def test_cli_default_does_not_load_credentials_or_call_a_model(self):
        from scripts.evaluate_progress import main
        with patch("scripts.evaluate_progress.load_settings") as settings,patch("scripts.evaluate_progress.run_evaluation") as execute,redirect_stdout(io.StringIO()):
            self.assertEqual(main([]),0)
            settings.assert_not_called();execute.assert_not_called()
