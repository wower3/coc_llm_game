"""Public reply guidance changes without replacing saved Director work."""

from copy import deepcopy
import json
import unittest

from src_test.adapter.runtime_services import assemble_harness
from src_test.domain.game.director import DirectorConflict, DirectorModelUnavailable, DirectorRun
from src_test.service.harness.director_runner import work_id
from tests.director_fixtures import ScriptedDirectorModel
from tests.scene_mode_fixtures import scene_execution
from tests.test_director_actions import call
from tests.test_investigation_orders import settings
from tests import test_scene_mode as fixtures


class CapturingModel(ScriptedDirectorModel):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.tool_requests = []

    def respond(self, messages, tools):
        self.tool_requests.append(deepcopy(tools))
        return super().respond(messages, tools)


class ReplyToolDescriptionTests(unittest.TestCase):
    setUp = fixtures.SceneModeOpening.setUp

    def start(self):
        self.f.prepare()
        self.assertEqual(self.f.initialize().status_code, 200)
        return scene_execution(self.f)

    @staticmethod
    def candidate(text="你抵达乙地。"):
        return call("propose_turn", {
            "settlement": {"facts": "调查员实际抵达乙地。", "scene_after": "乙地"},
            "reply": text, "evidence": ["quote"]})

    def harness(self, replies, *, version=32, reviews=None):
        director = CapturingModel(replies, database=self.db)
        reviewer = ScriptedDirectorModel(reviews or [{"content": json.dumps({
            "verdict": "approve", "summary": "实际行动与正文一致。"})}], database=self.db)
        conditions = ScriptedDirectorModel([fixtures.SceneModeOpening.conditions()], database=self.db)
        options = {} if version is None else {"director_semantic_version": version}
        harness = assemble_harness(self.db.work, settings(), director_model=director, review_model=reviewer,
            condition_model=conditions, narration_model=ScriptedDirectorModel([]),
            output_model=ScriptedDirectorModel([]), **options)
        return harness, director, reviewer

    def saved(self, execution):
        with self.db.work() as work:
            return DirectorRun.model_validate(work.states.get(
                self.f.room, "director", work_id(execution.claim.turn_id)).payload)

    @staticmethod
    def reply_schema(tools):
        return next(tool for tool in tools if tool["name"] == "propose_turn")["parameters"]["properties"]["reply"]

    def test_new_public_tool_changes_only_reply_description_and_preserves_reviewed_markdown(self):
        execution = self.start()
        text = "你抵达**乙地**。\n\n> 门外传来脚步声。"
        current, model, reviewer = self.harness([self.candidate(text)])
        old, _, _ = self.harness([], version=31)
        new_runner, old_runner = current.reviewed_director.director, old.reviewed_director.director
        self.assertEqual(new_runner.prompt, old_runner.prompt)
        self.assertEqual(new_runner.profile.prompt_hash, old_runner.profile.prompt_hash)
        self.assertEqual(current.reviewed_director.reviewer.profile, old.reviewed_director.reviewer.profile)
        self.assertEqual(current.reviewed_director.condition_agent.profile, old.reviewed_director.condition_agent.profile)
        previous = list(old_runner.tools)
        updated = deepcopy(list(new_runner.tools))
        description = self.reply_schema(updated).pop("description")
        self.assertIn("Markdown", description)
        self.assertEqual(updated, previous)
        self.assertNotEqual(new_runner.profile.tools_hash, old_runner.profile.tools_hash)
        self.assertEqual(current.reviewed_director.run(execution).status, "completed")
        self.assertEqual(self.reply_schema(model.tool_requests[0])["description"], description)
        saved = self.saved(execution)
        self.assertEqual(saved.staged_proposal.disclosures[0].text, text)
        self.assertIn(text, reviewer.requests[0][-1]["content"])
        self.assertEqual((model.calls, reviewer.calls, saved.reserved_calls), (1, 1, 1))

    def test_failed_v31_resumes_original_tools_and_keeps_used_calls(self):
        execution = self.start()
        old, old_model, _ = self.harness([DirectorModelUnavailable("synthetic interruption")], version=31)
        failed = old.reviewed_director.director.run(execution)
        self.assertEqual((failed.status, failed.reserved_calls), ("failed", 1))
        current, model, _ = self.harness([self.candidate()])
        restored = current.reviewed_director.director.run(execution, retry_failed=True)
        self.assertEqual((restored.status, restored.reserved_calls), ("draft_ready", 2))
        self.assertEqual(restored.profile, failed.profile)
        self.assertEqual(model.tool_requests[0], old_model.tool_requests[0])
        self.assertEqual(model.requests[0], old_model.requests[0])
        self.assertNotIn("description", self.reply_schema(model.tool_requests[0]))

    def test_cached_v31_candidate_is_reused_without_a_model_request(self):
        execution = self.start()
        old, _, _ = self.harness([self.candidate()], version=31)
        saved = old.reviewed_director.director.run(execution)
        current, model, _ = self.harness([])
        restored = current.reviewed_director.director.run(execution)
        self.assertEqual(restored, saved)
        self.assertEqual(model.calls, 0)

    def test_v31_revision_under_v32_keeps_original_tools_and_cumulative_calls(self):
        execution = self.start()
        old, _, _ = self.harness([self.candidate()], version=31)
        first = old.reviewed_director.director.run(execution)
        current, model, reviewer = self.harness([self.candidate("你已经抵达乙地，停在门边。")], reviews=[
            {"content": json.dumps({"verdict": "revise", "feedback": "明确实际到达后的位置。"})},
            {"content": json.dumps({"verdict": "approve", "summary": "新版一致。"})}])
        self.assertEqual(current.reviewed_director.run(execution).status, "completed")
        saved = self.saved(execution)
        self.assertEqual((saved.profile, saved.reserved_calls, saved.revisions), (first.profile, 2, 1))
        self.assertNotIn("description", self.reply_schema(model.tool_requests[0]))
        self.assertIn("F2｜", reviewer.requests[1][-1]["content"])
        self.assertEqual((model.calls, reviewer.calls), (1, 2))

    def test_unknown_profile_cannot_reset_saved_work(self):
        execution = self.start()
        old, _, _ = self.harness([self.candidate()], version=31)
        old.reviewed_director.director.run(execution)
        with self.db.work() as work:
            row = work.states.get(self.f.room, "director", work_id(execution.claim.turn_id))
            payload = deepcopy(row.payload)
            payload["profile"]["tools_hash"] = "f" * 64
            work.states.put(self.f.room, "director", row.entity_id, payload, expected_version=row.version)
            work.commit()
        current, model, _ = self.harness([])
        with self.assertRaises(DirectorConflict):
            current.reviewed_director.director.run(execution)
        self.assertEqual((model.calls, self.saved(execution).reserved_calls), (0, 1))

    def test_formal_scene_dispatch_uses_new_description(self):
        execution = self.start()
        # 老版本（<31）由 scene_factory 拔到当前版；默认版本已是 35，这里要显式钉住旧版才走得到那条路。
        harness, model, _ = self.harness([self.candidate()], version=30)
        harness.director(execution, None)
        self.assertEqual(harness._scene_director.director.semantic_version, 35)
        self.assertIn("Markdown", self.reply_schema(model.tool_requests[0])["description"])


if __name__ == "__main__":
    unittest.main()
