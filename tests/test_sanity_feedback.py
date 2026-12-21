"""A SAN check already includes the loss roll. All model views must agree with settlement."""
import json
import unittest

from src_test.service.check_service import CheckService
from src_test.service.harness.material_view import calculation_result
from src_test.service.harness.semantic_view import check_view, semantic_check
from tests import test_check_service as checks, test_confirmed_rolls as rolls
from tests import test_encounter_rules as encounters, test_ending_flag as opening, test_modify_value as values
from tests.check_fixtures import SequenceRandom
from tests.test_append_review import submit
from tests.test_director_actions import call


class SanityFeedbackTests(unittest.TestCase):
    setUp = checks.CheckServiceTests.setUp
    request = checks.CheckServiceTests.request
    resolve = checks.CheckServiceTests.resolve

    def result(self, *draws, **plan):
        random = SequenceRandom(*draws)
        check = self.resolve(CheckService(self.db.work, random_below=random), self.request(**plan))
        row = check_view(check.model_dump(mode="json"))
        result = calculation_result(row)
        self.assertEqual(random.calls, len(draws))
        return row, result

    def test_fixed_zero_on_success(self):
        _, result = self.result(0, 2)
        self.assertTrue(result["passed"])
        self.assertIn("固定损失 0 点，未掷损失骰", result["text"])
        self.assertIn("理智值 50 → 50（实际损失 0 点）", result["text"])

    def test_fumble_uses_maximum_without_draw(self):
        _, result = self.result(0, 0)
        self.assertIn("大失败，取最大损失 6 点，未掷损失骰", result["text"])
        self.assertNotIn("已自动掷", result["text"])

    def test_roll_and_actual_loss_can_differ(self):
        row, result = self.result(0, 7, 1, 2, failure_loss="2d3+50")
        self.assertIn("已自动掷损失骰 2d3+50，骰点 [2, 3]，计算损失 55 点", result["text"])
        self.assertIn("理智值 50 → 0（实际损失 50 点）", result["text"])
        self.assertIn("理智归零待审", result["text"])
        applied = semantic_check(dict(row, applied=True))["text"]
        self.assertIn("数值效果已结算", applied)
        self.assertNotIn("审阅通过后", applied)

    def test_success_uses_success_expression_with_signed_groups(self):
        _, result = self.result(0, 2, 3, 0, success_loss="1d4+1-1d2")
        self.assertTrue(result["passed"])
        self.assertIn("已自动掷损失骰 1d4+1-1d2，骰点 [4]-[1]，计算损失 4 点", result["text"])

    def test_magic_spend_reports_pending_change_without_sanity_instructions(self):
        _, result = self.result(kind="magic_spend", points=5)
        self.assertIn("魔法值 8 → 3", result["text"])
        self.assertIn("审阅通过后自动生效", result["text"])
        self.assertNotIn("理智", result["text"])

    def test_standalone_dice_have_no_pending_resource_change(self):
        row, result = self.result(2, kind="dice", expression="1d3")
        self.assertEqual(result["roll"], 3)
        text = semantic_check(row)["text"]
        self.assertIn("掷骰结果 3", text)
        self.assertNotIn("结算", text)
        self.assertNotIn("生效", text)


class CauseSanityFeedbackTests(unittest.TestCase):
    setUp = encounters.EncounterTests.setUp
    open = encounters.EncounterTests.open

    def test_checked_and_direct_causes_show_separate_loss_rolls(self):
        self.open()
        turn = encounters.start(self.room, "san")
        random = SequenceRandom(0, 7, 1, 2)
        for cause, loss, after in (("form", 2, 48), ("truth", 3, 45)):
            check = encounters.calculate(self.room, turn, random, cause, {"kind": "cause_sanity", "cause_id": cause})
            result = calculation_result(check_view(check.model_dump(mode="json")))
            self.assertIn(f"已自动掷损失骰，骰点 [{loss}]", result["text"])
            self.assertIn(f"→ {after}（实际损失 {loss} 点）", result["text"])
            self.assertEqual(result["details"]["loss"], loss)
        self.assertEqual(random.calls, 4)


class ConfirmedSanityTests(unittest.TestCase):
    version = opening.DeclaredEnding.version
    harness = opening.DeclaredEnding.harness
    sheet = values.ReviewedValue.sheet
    read = rolls.ConfirmedRollTests.read
    answer = rolls.ConfirmedRollTests.answer
    claim = rolls.ConfirmedRollTests.claim

    def setUp(self):
        opening.DeclaredEnding.setUp(self)
        self.fixture = self.f

    def test_confirm_resume_review_and_replay_share_one_loss(self):
        before = self.sheet()["vitals"]["sanity"]
        execution = opening.execution(self.f, "我直视镜子。", self.version())
        runtime, _, _ = self.harness([call("check", {"goal": "直视镜子", "reason": "看见异常倒影",
                                                    "san": ["1", "1d3"], "required": True}, "ask")])
        self.assertEqual(runtime.reviewed_director.run(execution).status, "waiting_input")
        self.answer(execution, "confirm")
        runtime, director, reviewer = self.harness([submit("看见异常倒影，理智损失1点。")])
        random = SequenceRandom(0, 7, 0)
        runtime.reviewed_director.director.actions.checks.random_below = random
        resumed = self.claim(execution)
        result = runtime.reviewed_director.run(resumed)
        self.assertEqual(result.status, "completed")
        for messages in (director.requests[-1], reviewer.requests[-1]):
            text = json.dumps(messages, ensure_ascii=False)
            self.assertIn("已自动掷损失骰 1d3，骰点 [1]", text)
            self.assertIn("实际损失 1 点", text)
            self.assertIn("审阅通过后自动生效", text)
            self.assertIn("无需另掷或手动扣除", text)
        self.assertEqual(runtime.reviewed_director.run(resumed).receipt_id, result.receipt_id)
        self.assertEqual(random.calls, 3)
        self.assertEqual(self.sheet()["vitals"]["sanity"], before - 1)
        with self.db.work() as work:
            self.assertEqual(len(work.checks.for_turn(self.f.room, execution.claim.turn_id)), 1)
