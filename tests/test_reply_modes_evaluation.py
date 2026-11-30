"""Both mode groups are explicit, bounded, isolated and side-effect-free by default."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from evals.progress_alignment.runner import CallBudget
from evals.reply_modes import runner
from scripts import evaluate_reply_modes
from src_test.domain.game.director import DirectorModelError
from tests.test_game_entry import settings


class ReplyModeEvaluationTests(unittest.TestCase):
    def test_default_plan_does_not_load_credentials_or_call_models(self):
        output=StringIO()
        with patch('src_test.config.settings.load_settings',side_effect=AssertionError("no config")),redirect_stdout(output):
            self.assertEqual(evaluate_reply_modes.main([]),0)
        plan=json.loads(output.getvalue())
        self.assertEqual(plan["modes"],["provider_default","disabled"])
        self.assertEqual(plan["case_count_per_mode"],2)
        self.assertFalse(plan["model_called"])

    def test_settings_switch_every_role_without_mutating_deployment(self):
        original=settings()
        for mode in runner.MODES:
            selected=runner.mode_settings(original,mode)
            self.assertEqual({getattr(selected,name).thinking_mode for name in ("director","review","narration","preparation")},{mode})
        self.assertEqual(original.director.thinking_mode,"provider_default")

    def test_mode_cap_keeps_other_group_budget_available(self):
        with tempfile.TemporaryDirectory() as folder:
            budget=CallBudget(40,Path(folder)/"reservations.jsonl")
            modes={mode:runner.ModeBudget(mode,budget) for mode in runner.MODES}
            for _ in range(20):modes["disabled"].reserve("test",[],())
            with self.assertRaises(DirectorModelError):modes["disabled"].reserve("test",[],())
            self.assertEqual(modes["provider_default"].reserve("test",[],()),21)
            self.assertEqual(budget.reserved,21)

    def test_same_cases_in_both_groups_and_existing_run_is_rejected(self):
        calls=[]
        def journey(factory,selected,trajectory,builder,**kwargs):
            calls.append((trajectory["id"],selected.director.thinking_mode))
            return {"steps":[],"trajectory_id":trajectory["id"]}
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(runner,"run_trajectory",side_effect=journey):
                directory,result=runner.run_actual(settings(),"c012_test",private_root=folder)
            self.assertEqual(len(calls),4)
            for case in runner.registry()["trajectories"]:
                self.assertEqual({mode for key,mode in calls if key==case["id"]},set(runner.MODES))
            self.assertEqual(result["external_precharges"],0)
            self.assertEqual(result["mode_precharges"],{"provider_default":0,"disabled":0})
            with self.assertRaises(FileExistsError):runner.run_actual(settings(),"c012_test",private_root=folder)

    def test_followup_is_equal_bounded_and_can_only_be_reserved_once(self):
        with tempfile.TemporaryDirectory() as folder:
            parent=Path(folder)/"c012_parent";parent.mkdir()
            frozen=runner.registry()
            from src_test.domain.scenario.preparation import digest
            (parent/"manifest.json").write_text(json.dumps({"status":"observed","registry":frozen,
                "registry_hash":digest(frozen),"mode_precharges":{"provider_default":7,"disabled":14},
                "external_precharges":21}),encoding="utf-8")
            (parent/"reservations.jsonl").write_text("{}\n"*21,encoding="utf-8")
            selected=runner.selected_registry("c012_parent",private_root=folder)
            self.assertEqual((selected["global_call_limit"],selected["per_mode_call_limit"]),(12,6))
            self.assertEqual(len(selected["trajectories"]),1)
            with patch.object(runner,"run_trajectory",return_value={"steps":[]}):
                runner.run_actual(settings(),"c012_followup",private_root=folder,followup_of="c012_parent")
                with self.assertRaises(FileExistsError):
                    runner.run_actual(settings(),"c012_second_followup",private_root=folder,followup_of="c012_parent")
