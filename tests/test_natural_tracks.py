import json
import unittest

from evals.investigation_orders.natural_tracks import ACTION, CASES, ROOT, run_case
from src_test.infrastructure.content.kimball_opening import load_kimball_rules
from tests.director_fixtures import ScriptedDirectorModel
from tests.test_director_actions import call
from tests.test_investigation_orders import settings


class Submit:
    def __init__(self, case):
        self.case = case

    def for_messages(self, messages):
        args = {"action": "查看地面", "reply": "你扫视附近的地面。"}
        if self.case != "cemetery":
            result = json.loads(messages[-1]["content"])["result"]
            if self.case == "tombstone_cancel":
                assert result == {"status": "cancelled"}
            else:
                success = self.case == "tombstone_success"
                assert (result["roll"], result["passed"]) == ((22, True) if success else (82, False))
                args["events"] = [{"kind": "rule_result", "text": "检定成功。" if success else "检定失败。",
                                   "evidence": [result["check_id"]]}]
                if success:
                    args["events"].append({"kind": "observation", "text": "墓碑旁有趾端呈偶蹄状的赤足印。",
                                           "scenario_event": "event_tombstone_tracks",
                                           "evidence": ["ex_tombstone", result["check_id"]]})
                    args.update(reply="你看见趾端呈偶蹄状的赤足印。", reply_from=["e2"])
        return call("propose_turn", args, "submit")


class NaturalTracksTests(unittest.TestCase):
    def test_double_budget_is_persisted_for_all_roles_in_the_isolated_turn(self):
        bundle, _ = load_kimball_rules(ROOT)
        director = ScriptedDirectorModel([Submit("cemetery")])
        review = ScriptedDirectorModel([{"content": json.dumps({"verdict": "approve", "summary": "隔离程序验证。",
                                                                 "issues": [], "evidence": ["ex_main_focus"]})}])
        saved = {}
        result = run_case("cemetery", bundle, settings(), lambda *_: (director, review, review, review),
                          save=saved.__setitem__, budget_multiplier=2)
        self.assertEqual(result["steps"][0]["test_client_consumed"], 1)
        rows = {row["payload"].get("schema_version"): row["payload"]
                for row in saved["0_inspect"]["snapshot_before_ack"]["states"] if row["namespace"] == "director"}
        self.assertEqual(rows["director-work-1"]["profile"]["limits"]["max_model_calls"], 16)
        self.assertEqual(rows["semantic-review-1"]["profile"]["limits"]["max_requests"], 6)
        self.assertEqual(rows["runtime-budget-1"]["limits"]["max_model_calls"], 48)
        self.assertEqual(rows["narration-work-1"]["limits"]["max_model_calls"], 24)

    def test_location_and_confirmation_branches_through_the_single_turn_runner(self):
        bundle, _ = load_kimball_rules(ROOT)
        for case in CASES:
            with self.subTest(case=case):
                replies = [Submit(case)]
                if case != "cemetery":
                    replies.insert(0, call("check", {"goal": "辨认附近的脚印", "skill": "spot_hidden"}, "check"))
                if case == "tombstone_success":
                    replies.insert(0, call("read_scenario", {"ref": "event_tombstone_tracks"}, "read-event"))
                director = ScriptedDirectorModel(replies)
                review = ScriptedDirectorModel([{"content": json.dumps({"verdict": "approve",
                    "summary": "隔离验收的模拟审阅。", "issues": [], "evidence": ["ex_main_focus"]})}])
                saved = {}
                result = run_case(case, bundle, settings(), lambda *_: (director, review, review, review),
                                  save=saved.__setitem__)
                step, = result["steps"]
                self.assertEqual(step["test_client_consumed"], 1)
                self.assertEqual(step["settlement_count"], 1)
                self.assertTrue(step["phase_matches"])
                self.assertEqual(result["random_draws"], 2 if case.endswith(("success", "failure")) else 0)
                self.assertEqual(step["confirmations_canceled"], int(case == "tombstone_cancel"))
                self.assertEqual("event_tombstone_tracks" in step["source_events_completed"],
                                 case == "tombstone_success")
                self.assertEqual(saved["0_inspect"]["input"]["message"], ACTION)

    def test_v17_multiple_single_value_reads_return_results_without_stopping_turn(self):
        bundle, _ = load_kimball_rules(ROOT)
        args = {"action": "read_investigator_value", "arguments": {"kind": "skill", "key": "spot_hidden"}}
        reads = call("run_action", args, "spot")
        reads["tool_calls"].extend(call("run_action", {**args, "arguments": {"kind": "skill", "key": "track"}},
                                        "track")["tool_calls"])
        director = ScriptedDirectorModel([call("skill", {"name": "investigator-value"}, "load"), reads, Submit("cemetery")])
        review = ScriptedDirectorModel([{"content": json.dumps({"verdict": "approve", "summary": "隔离程序验证。",
                                                                 "issues": [], "evidence": ["ex_main_focus"]})}])
        result = run_case("cemetery", bundle, settings(), lambda *_: (director, review, review, review), save=lambda *_: None)
        self.assertEqual(result["steps"][0]["test_client_consumed"], 1)
        returned = [json.loads(message["content"]) for message in director.requests[-1][-2:]]
        self.assertEqual([row["status"] for row in returned], ["ok", "ok"])
