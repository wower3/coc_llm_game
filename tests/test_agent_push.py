"""Agent-declared pushes keep consent and recovery without a parent-check protocol."""

import json
import unittest

from pydantic import ValidationError

from src_test.service.confirmed_rolls import TurnRolls
from src_test.service.harness.semantic_reviewer import SemanticReviewer
from src_test.service.harness.short_tools import AgentCheck
from src_test.service.job_service import JobExecution, JobService
from src_test.service.settlement_service import SettlementService
from tests import test_check_explanations as explanations
from tests import test_confirmed_rolls as helpers
from tests.check_fixtures import SequenceRandom
from tests.context_fixtures import begin_director, finish_output
from tests.director_fixtures import ScriptedDirectorModel
from tests.fakes_runtime import MemoryDatabase
from tests.review_fixtures import review_context, stage_director
from tests.settlement_fixtures import TestReviewer, occurrence, proposal, seed_settlement_rooms
from tests.test_director_actions import call


class AgentPushTests(unittest.TestCase):
    room = helpers.ConfirmedRollTests.room
    director = helpers.ConfirmedRollTests.director
    read = helpers.ConfirmedRollTests.read
    answer = helpers.ConfirmedRollTests.answer
    claim = helpers.ConfirmedRollTests.claim
    ask = staticmethod(explanations.CheckExplanationTests.ask)
    finish = staticmethod(explanations.CheckExplanationTests.finish)

    def push(self, **changes):
        return self.ask(push=True, risk="脆弱的纸张可能被损坏。", **changes)

    def test_push_contract_has_no_parent_reference_and_rejects_old_field(self):
        schema = AgentCheck.model_json_schema()
        self.assertNotIn("pushed_from", schema["properties"])
        AgentCheck(goal="借助放大镜查找", reason="继续努力", attribute="intelligence", push=True, risk="可能损坏资料")
        for changes in ({"push": "true"}, {"push": True}, {"push": True, "risk": "风险", "required": True},
                        {"pushed_from": "check-not-real"}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                AgentCheck(goal="查找", reason="继续努力", attribute="intelligence", **changes)

    def test_declared_push_can_pause_and_cancel_without_loading_a_parent(self):
        # A protocol test trusts the scripted Agent's semantic declaration; it is not a story-validity test.
        execution, rng = self.room(), SequenceRandom()
        runner, model = self.director(rng, [self.push(), self.finish()], version=26)
        self.assertEqual(runner.run(execution).status, "waiting_input")
        view = self.read(execution)
        self.assertFalse(view["pending"]["required"])
        self.assertIn("孤注一掷", view["pending"]["prompt"])
        self.assertIn("若再次失败：脆弱的纸张可能被损坏", view["pending"]["prompt"])
        self.assertEqual(rng.calls, 0)
        self.answer(execution, "cancel")
        result = runner.run(self.claim(execution))
        self.assertEqual((result.status, rng.calls), ("draft_ready", 0))
        self.assertIn("首次失败仍保留", str(model.requests[-1]))
        self.assertNotIn("pushed_from", model.requests[0][0]["content"])

    def test_confirmed_push_rebuild_keeps_explanation_and_executes_only_once(self):
        execution, rng = self.room(), SequenceRandom(3, 3)
        runner, _ = self.director(rng, [self.push()], version=26)
        paused = runner.run(execution)
        request_id = self.read(execution)["pending"]["request_id"]
        self.answer(execution, "confirm", request_id=request_id)
        self.answer(execution, "confirm", request_id=request_id)
        replacement, model = self.director(rng, [self.push(), self.finish()], version=26)
        result = replacement.run(self.claim(execution))
        self.assertEqual((result.status, result.profile, rng.calls), ("draft_ready", paused.profile, 2))
        with self.db.work() as work:
            turn = work.turns.get(execution.claim.session_id, execution.claim.turn_id)
            checks = work.checks.for_turn(turn.session_id, turn.turn_id)
            _, saved = TurnRolls.read(work, turn)
            self.assertEqual(len(checks), 1)
            self.assertTrue(saved.operations[0].explanation.push)
            self.assertIsNone(saved.operations[0].explanation.pushed_from)
            self.assertIsNone(work.states.get(turn.session_id, "director", "push-" + checks[0].check_id))
        self.assertIn("已告知再次失败风险", str(model.requests[0]))

    def test_same_goal_first_attempt_and_push_are_distinct_operations(self):
        execution, rng = self.room(), SequenceRandom(9, 9, 2, 2)
        runner, _ = self.director(rng, [self.ask(), self.push(), self.finish()], version=26)
        runner.run(execution)
        self.answer(execution, "confirm")
        self.assertEqual(runner.run(self.claim(execution)).status, "waiting_input")
        self.answer(execution, "confirm")
        self.assertEqual(runner.run(self.claim(execution)).status, "draft_ready")
        self.assertEqual(rng.calls, 4)
        with self.db.work() as work:
            checks = work.checks.for_turn(execution.claim.session_id, execution.claim.turn_id)
            self.assertEqual(len(checks), 2)
            self.assertNotEqual(checks[0].request.action_id, checks[1].request.action_id)

    def test_cancel_rebuild_appends_the_latest_actual_confirmation_result(self):
        execution, rng = self.room(), SequenceRandom()
        old, _ = self.director(rng, [self.push()], version=26)
        old.run(execution)
        self.answer(execution, "cancel")
        replacement, model = self.director(rng, [self.finish()], version=26)
        self.assertEqual(replacement.run(self.claim(execution)).status, "draft_ready")
        notice = model.requests[0][-1]
        self.assertEqual(notice["role"], "user")
        self.assertTrue(notice["content"].startswith("## 本轮检定确认处理结果\n"))
        self.assertIn("没有掷骰", notice["content"])
        self.assertIn("不得换参数或转暗骰", notice["content"])
        self.assertEqual(rng.calls, 0)

    def test_reapplying_cancelled_plan_returns_actionable_feedback(self):
        execution, rng = self.room(), SequenceRandom()
        runner, model = self.director(rng, [self.push(), self.push(goal="改口重新申请同一查找"), self.finish()], version=26)
        runner.run(execution)
        self.answer(execution, "cancel")
        self.assertEqual(runner.run(self.claim(execution)).status, "draft_ready")
        self.assertIn("不再改写行动或重新申请", model.requests[-1][-1]["content"])
        self.assertEqual(rng.calls, 0)

    def test_required_policy_remains_independent(self):
        for required in (False, True):
            with self.subTest(required=required):
                execution, rng = self.room(), SequenceRandom()
                runner, _ = self.director(rng, [self.ask(required=required)], version=26)
                runner.run(execution)
                self.assertEqual(self.read(execution)["pending"]["required"], required)
                self.assertEqual(rng.calls, 0)

    def test_v25_waiting_push_resumes_its_original_parent_protocol(self):
        execution, rng, parents = self.room(), SequenceRandom(9, 9), []
        old, _ = self.director(rng, [self.ask(), explanations.CheckExplanationTests.push_after(self, parents)], version=25)
        old.run(execution)
        self.answer(execution, "confirm")
        paused = old.run(self.claim(execution))
        self.answer(execution, "cancel")
        current, model = self.director(rng, [self.finish()], version=26)
        result = current.run(self.claim(execution))
        self.assertEqual((result.status, result.profile, rng.calls), ("draft_ready", paused.profile, 2))
        self.assertIn("pushed_from", model.requests[0][0]["content"])

    def test_review_sees_the_actual_pushed_confirmation_and_risk(self):
        execution, rng = self.room(), SequenceRandom(3, 3)
        runner, _ = self.director(rng, [self.push(), self.finish()], version=26)
        runner.run(execution)
        self.answer(execution, "confirm")
        resumed = self.claim(execution)
        result = runner.run(resumed)
        context = review_context(self.db.work, resumed, result.staged_proposal)
        model = ScriptedDirectorModel([{"content": json.dumps({"verdict": "approve", "summary": "协议检查。"})}], database=self.db)
        reviewer = SemanticReviewer(self.db.work, model, semantic_view=True, semantic_version=14)
        reviewer.review(resumed, context, result.staged_proposal)
        packet = model.requests[0][1]["content"]
        self.assertIn("本轮检定申请与玩家决定", packet)
        self.assertIn("（孤注一掷）", packet)
        self.assertIn("若再次失败：脆弱的纸张可能被损坏", packet)
        self.assertIn("玩家选择：同意掷骰", packet)


class AgentPushReviewTests(unittest.TestCase):
    def test_completed_v13_review_remains_cached_after_upgrade(self):
        from tests.director_fixtures import seed_director
        db = MemoryDatabase()
        _, _, _, execution = seed_director(db)
        _, _, staged = stage_director(db, execution)
        context = review_context(db.work, execution, staged.staged_proposal)
        model = ScriptedDirectorModel([{"content": json.dumps({"verdict": "approve", "summary": "旧版协议检查。"})}], database=db)
        old = SemanticReviewer(db.work, model, semantic_view=True, semantic_version=13)
        saved = old.review(execution, context, staged.staged_proposal)
        current = SemanticReviewer(db.work, model, semantic_view=True, semantic_version=14)
        self.assertEqual(current.review(execution, context, staged.staged_proposal), saved)
        self.assertEqual(model.calls, 1)

    def test_reviewer_receives_approved_prior_F_and_keeps_v13_results_readable(self):
        db = MemoryDatabase()
        with db.work() as work:
            _, player, _ = seed_settlement_rooms(work)
            work.commit()
        first = begin_director(db.work, player, "room-a")
        with db.work() as work:
            turn = work.turns.get("room-a", first.turn_id)
        facts = "调查员翻查旧报失败，尚未进行孤注一掷。"
        plan = proposal(occurrence(), version=turn.command.expected_state_version).model_copy(update={"fact_summary": facts})
        SettlementService(db.work, reviewer=TestReviewer()).settle(player, "room-a", turn.turn_id,
            execution_id=turn.execution_id, expected_revision=turn.revision, proposal=plan)
        finish_output(db.work, "room-a", turn.turn_id, player)
        claim = begin_director(db.work, player, "room-a", message="请管理员帮助，孤注一掷。")
        execution = JobExecution(JobService(db.work), claim)
        _, _, staged = stage_director(db, execution)
        context = review_context(db.work, execution, staged.staged_proposal)
        model = ScriptedDirectorModel([{"content": json.dumps({"verdict": "approve", "summary": "程序夹具核对。"})}], database=db)
        reviewer = SemanticReviewer(db.work, model, semantic_view=True, semantic_version=14)
        reviewer.review(execution, context, staged.staged_proposal)
        self.assertIn("已批准的历史回合 F", model.requests[0][1]["content"])
        self.assertIn(facts, model.requests[0][1]["content"])
        self.assertIn("不要求原检定编号或父子关联", model.requests[0][0]["content"])

        old = SemanticReviewer(db.work, model, semantic_view=True, semantic_version=13)
        self.assertTrue(reviewer.accepts_profile(old.profile))
        self.assertEqual(reviewer.pre_agent_push_profile, old.profile)


if __name__ == "__main__":
    unittest.main()
