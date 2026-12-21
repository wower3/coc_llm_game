"""Main room branch isolation and automatic turn grounding, no live transport."""
import json
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from src_test.domain.game.director import DirectorModelUnavailable, DirectorProtocolError
from src_test.domain.game.memory import OccurrenceInput
from src_test.service.harness.director_runner import work_id
from src_test.service.harness.semantic_reviewer import review_work_id
from tests import test_ending_flag as opening
from tests.test_director_actions import call


def submit(text, key="first", **extra):
    return call("propose_turn", {"settlement": {"facts": text, "scene_after": "甲地"},
                                 "reply": text, **extra}, key)


class AppendReviewTests(unittest.TestCase):
    setUp = opening.DeclaredEnding.setUp
    version = opening.DeclaredEnding.version
    harness = opening.DeclaredEnding.harness

    def begin(self):
        return opening.execution(self.f, "我在窗边坐下。", self.version())

    def receipt(self):
        with self.db.work() as work:
            receipt, = [r.payload for r in work.events.recent(self.f.room, limit=50)
                        if r.payload.get("record_type") == "settlement_receipt"]
        return receipt["proposal"]

    def test_text_only_reply_is_repaired_before_review_and_never_published(self):
        runtime, director, review = self.harness([
            {"content": "未经提案的结局"}, submit("你在窗边坐下。")])
        execution = self.begin()
        result = runtime.reviewed_director.run(execution)
        self.assertEqual(result.status, "completed")
        self.assertEqual((director.calls, review.calls), (2, 1))
        self.assertIn("propose_turn", director.requests[1][-1]["content"])
        self.assertNotIn("tool_calls", director.requests[1][-2])
        self.assertNotIn("未经提案的结局", str(director.requests[1]))
        self.assertNotIn("未经提案的结局", str(review.requests))
        self.assertNotIn("未经提案的结局", str(self.db.data))
        self.assertEqual(self.receipt()["steps"][0]["value"]["description"], "你在窗边坐下。")
        state = self.db.data["states"][self.f.room, "director", work_id(execution.claim.turn_id)]
        self.assertFalse(state.payload.get("validation_paths"))

    def test_protocol_repair_records_only_the_public_error_path(self):
        runtime, director, review = self.harness([
            DirectorProtocolError("private failure"), DirectorModelUnavailable()])
        execution = self.begin()
        result = runtime.reviewed_director.director.run(execution)
        self.assertEqual((result.status, result.revisions), ("failed", 1))
        self.assertEqual(result.validation_paths, ("model_reply.invalid_protocol",))
        self.assertNotIn("private failure", result.model_dump_json())
        self.assertNotIn("private failure", str(director.requests))
        self.assertEqual(review.calls, 0)

    def test_text_only_replies_stop_at_revision_budget_without_settlement(self):
        runtime, director, review = self.harness([])
        limit = runtime.reviewed_director.director.limits.max_revisions
        director.replies.extend([{"content": "未提交"}] * (limit + 1))
        version = self.version()
        execution = self.begin()
        result = runtime.reviewed_director.director.run(execution)
        self.assertEqual((result.status, result.error_code), ("exhausted", "revision_budget"))
        self.assertEqual(result.validation_paths, ("propose_turn_required",))
        self.assertEqual((result.revisions, director.calls, review.calls), (limit, limit + 1, 0))
        self.assertIsNone(result.staged_proposal)
        self.assertEqual(self.version(), version)

    def test_prefix_and_tools_match_every_time_only_revision_feedback_flows_back(self):
        first = submit("我坐下了。")
        first["reasoning_content"] = "temporary-provider-field"
        runtime, director, review = self.harness([first, submit("你在窗边坐下。", "next")])
        review.replies.insert(0, {"content": json.dumps({"verdict":"revise", "feedback":"改成第二人称。"})})
        execution = self.begin()
        with patch.object(director, "respond", wraps=director.respond) as dm, patch.object(
                review, "respond", wraps=review.respond) as rm:
            self.assertEqual(runtime.reviewed_director.run(execution).status, "completed")
        self.assertEqual((dm.call_count, rm.call_count), (2, 2))
        for i in range(2):
            prefix, branch = director.requests[i], review.requests[i]
            self.assertEqual(branch[:len(prefix)], prefix)
            self.assertEqual(dm.call_args_list[i].args[1], rm.call_args_list[i].args[1])
            tools = {tool["name"]: tool for tool in rm.call_args_list[i].args[1]}
            self.assertNotIn("evidence", tools["propose_turn"]["parameters"]["properties"])
            self.assertEqual([m["role"] for m in branch[-3:]], ["assistant", "tool", "user"])
            self.assertEqual(branch[-3]["tool_calls"][0]["id"], branch[-2]["tool_call_id"])
            self.assertIn(f"第 {i+1} 版", branch[-2]["content"])
            self.assertIn("【临时审阅任务】", branch[-1]["content"])
            self.assertEqual(sum("【临时审阅任务】" in m["content"] for m in branch), 1)
        self.assertEqual(json.loads(director.requests[1][-1]["content"]),
                         {"status":"revise", "feedback":"改成第二人称。"})
        self.assertNotIn("【临时审阅任务】", str(director.requests[1]))
        self.assertIn("temporary-provider-field", str(review.requests[0]))
        self.assertNotIn("temporary-provider-field", str(self.db.data))
        self.assertEqual(self.receipt()["steps"][0]["value"]["evidence"], [])
        self.assertEqual(self.receipt()["steps"][0]["value"]["description"], "你在窗边坐下。")

    def test_review_tool_calls_cannot_execute_or_leak_into_director(self):
        runtime, director, review = self.harness([submit("你坐下了。", evidence=["invented"])])
        review.replies.insert(0, call("check", {}, "untrusted"))
        with patch.object(runtime.reviewed_director.director, "_tool",
                          wraps=runtime.reviewed_director.director._tool) as dispatch:
            self.assertEqual(runtime.reviewed_director.run(self.begin()).status, "completed")
            self.assertEqual(dispatch.call_count, 1)
        self.assertEqual((director.calls, review.calls), (1, 2))
        self.assertIn("review.tool_not_mounted", review.requests[-1][-1]["content"])
        self.assertNotIn("invented", str(self.receipt()))

    def test_cold_review_rebuilds_only_tool_data_and_releases_it(self):
        action = call("skill", {"name": "scene-state"}, "read")
        action["reasoning_content"] = "opaque-never-store"
        runtime, _, review = self.harness([action, submit("你坐下了。")])
        review.replies.insert(0, DirectorModelUnavailable())
        execution = self.begin()
        self.assertEqual(runtime.reviewed_director.run(execution).status, "review_unavailable")
        key = self.f.room, "director", work_id(execution.claim.turn_id)
        self.assertIn("tool_history", self.db.data["states"][key].payload)
        self.assertNotIn("opaque-never-store", str(self.db.data))
        runtime, director, review = self.harness([])
        self.assertEqual(runtime.reviewed_director.run(execution, retry_failed=True).status, "completed")
        self.assertEqual(director.calls, 0)
        self.assertIn("prepare_time_advance", review.requests[0][1]["content"])
        self.assertNotIn("tool_history", self.db.data["states"][key].payload)
        self.assertNotIn("opaque-never-store", str(review.requests))
        row = self.db.data["states"][self.f.room, "director", review_work_id(execution.claim.turn_id)]
        self.assertIsNone(row.payload.get("continuation"))

    def test_time_uses_program_fact_and_skills_do_not_ask_for_manual_evidence(self):
        class UseTime:
            def for_messages(self, messages):
                ref = json.loads(messages[-1]["content"])["result"]["ref"]
                return submit("你坐了五分钟。", operations=[ref])
        runtime, director, _ = self.harness([call("skill", {"name":"scene-state"}, "skill"),
            call("run_action", {"action":"prepare_time_advance","arguments":{"minutes":5}}, "time"),
            UseTime()])
        self.assertEqual(runtime.reviewed_director.run(self.begin()).status, "completed")
        for key in ("evidence", "source_event"):
            self.assertNotIn(key, director.requests[1][-1]["content"])
        fact, time = self.receipt()["steps"]
        self.assertEqual(time["evidence"], [{"kind":"game_event", "id":fact["value"]["event_id"]}])

    def test_compact_review_examples_are_valid_and_cover_all_verdicts(self):
        from src_test.service.harness.review_items import REVIEW_DECISION_REPLY
        runtime, _, review = self.harness([submit("你坐下了。")])
        self.assertEqual(runtime.reviewed_director.run(self.begin()).status, "completed")
        task = review.requests[0][-1]["content"]
        self.assertNotIn("JSON Schema", task)
        self.assertNotIn("$defs", task)
        self.assertEqual(task.count("## 审阅结果"), 1)
        examples = [line.split("：", 1)[1] for line in task.splitlines() if line.startswith("- ") and "：{" in line]
        decisions = [REVIEW_DECISION_REPLY.validate_json(text).verdict for text in examples]
        self.assertCountEqual(decisions, ["approve", "revise", "reject", "uncertain"])
        self.assertEqual(runtime.reviewed_director.reviewer.schema, REVIEW_DECISION_REPLY.json_schema())

    def test_reject_stops_settlement(self):
        runtime, _, review = self.harness([submit("你坐下了。")])
        review.replies = [{"content": json.dumps({"verdict": "reject", "feedback": "明确冲突"})}]
        self.assertEqual(runtime.reviewed_director.run(self.begin()).status, "rejected")
        self.assertEqual(review.calls, 1)

    def test_uncertain_keeps_distinct_outcome(self):
        runtime, _, review = self.harness([submit("你坐下了。")])
        review.replies = [{"content": json.dumps({"verdict": "uncertain", "feedback": "无法裁定"})}]
        self.assertEqual(runtime.reviewed_director.run(self.begin()).status, "needs_evidence")
        self.assertEqual(review.calls, 1)

    def test_wrong_fields_require_a_fresh_verdict_without_schema_in_retry(self):
        runtime, director, review = self.harness([submit("你坐下了。")])
        review.replies.insert(0, {"content": json.dumps({"verdict":"approve","feedback":"字段不对"})})
        self.assertEqual(runtime.reviewed_director.run(self.begin()).status, "completed")
        self.assertEqual((director.calls, review.calls), (1, 2))
        self.assertEqual(review.requests[0], review.requests[1][:-1])
        correction = json.loads(review.requests[1][-1]["content"])
        self.assertIn("review.json_or_schema_invalid", correction["review_validation_paths"])
        self.assertNotIn("JSON Schema", correction["instruction"])
        self.assertIn("审阅结果", correction["instruction"])
        self.receipt()

    def test_other_occurrences_still_require_provenance(self):
        for category in ("world_change", "rule_result", "npc_statement", "player_hypothesis"):
            with self.subTest(category=category), self.assertRaises(ValidationError):
                OccurrenceInput(event_id="sample", category=category, description="sample", evidence=[])
