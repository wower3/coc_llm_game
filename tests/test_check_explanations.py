"""Player-facing consent retains intent, prior failures and saved dice on recovery."""

import json
import unittest
from uuid import uuid4

from tests import test_confirmed_rolls as helpers
from tests.check_fixtures import SequenceRandom
from tests.test_director_actions import call


class CheckExplanationTests(unittest.TestCase):
    room = helpers.ConfirmedRollTests.room
    director = helpers.ConfirmedRollTests.director
    read = helpers.ConfirmedRollTests.read
    answer = helpers.ConfirmedRollTests.answer
    claim = helpers.ConfirmedRollTests.claim

    @staticmethod
    def ask(**changes):
        return call("check", {"goal": "查看残缺记录中的线索", "reason": "记录难以辨认，查找结果尚不确定。",
                              "attribute": "intelligence", **changes}, "ask-" + uuid4().hex)

    @staticmethod
    def finish():
        return call("propose_turn", {"settlement": {"facts": "调查员停在原处，保留本轮实际判定。"},
                                     "reply": "你停下当前尝试，考虑下一步。"}, "finish")

    def push_after(self, ids, **changes):
        class Push:
            def for_messages(inner, messages):
                parent = json.loads(messages[-1]["content"])["result"]["check_id"]
                ids.append(parent)
                return self.ask(goal="借助放大镜再辨认一次", reason="玩家决定改用放大镜仔细辨认。",
                                pushed_from=parent, risk="脆弱的纸张可能被损坏，线索更难恢复。", **changes)
        return Push()

    def test_confirmation_shows_chosen_action_reason_difficulty_and_modifiers(self):
        execution = self.room(skills={"library_use": 50})
        rng = SequenceRandom()
        runner, _ = self.director(rng, [self.ask(attribute=None, skill="library_use", difficulty="hard", penalty=1)], version=24)
        self.assertEqual(runner.run(execution).status, "waiting_input")
        prompt = self.read(execution)["pending"]["prompt"]
        for text in ("行动：查看残缺记录中的线索", "缘由：记录难以辨认", "困难图书馆使用检定", "1 颗惩罚骰"):
            self.assertIn(text, prompt)
        self.assertEqual(rng.calls, 0)

    def test_refusal_returns_to_director_without_dice_or_failure(self):
        execution = self.room()
        rng = SequenceRandom()
        runner, model = self.director(rng, [self.ask(), self.finish()], version=24)
        runner.run(execution)
        self.answer(execution, "cancel")
        record = runner.run(self.claim(execution))
        self.assertEqual((record.status, rng.calls), ("draft_ready", 0))
        answer = json.loads(model.requests[-1][-1]["content"])["result"]
        self.assertEqual(answer["status"], "cancelled")
        self.assertIn("没有掷骰，结果未判定", answer["text"])
        self.assertIn("交回玩家", answer["text"])
        with self.db.work() as work:
            self.assertEqual(work.checks.for_turn(execution.claim.session_id, execution.claim.turn_id), ())

    def test_cancelled_same_plan_cannot_be_reissued_under_a_different_goal(self):
        execution = self.room()
        rng = SequenceRandom()
        runner, model = self.director(rng, [self.ask(), self.ask(goal="换句话说再查一次"), self.finish()], version=24)
        runner.run(execution)
        self.answer(execution, "cancel")
        record = runner.run(self.claim(execution))
        self.assertEqual((record.status, rng.calls), ("draft_ready", 0))
        self.assertIn("check_plan_already_bound_to_public_confirmation", model.requests[-1][-1]["content"])

    def test_pushed_refusal_preserves_original_failure_without_second_roll(self):
        execution = self.room()
        rng, ids = SequenceRandom(9, 9), []
        runner, model = self.director(rng, [self.ask(), self.push_after(ids), self.finish()], version=24)
        runner.run(execution)
        self.answer(execution, "confirm")
        self.assertEqual(runner.run(self.claim(execution)).status, "waiting_input")
        prompt = self.read(execution)["pending"]["prompt"]
        self.assertIn("孤注一掷", prompt)
        self.assertIn("若再次失败：", prompt)
        self.answer(execution, "cancel")
        record = runner.run(self.claim(execution))
        self.assertEqual((record.status, rng.calls), ("draft_ready", 2))
        answer = json.loads(model.requests[-1][-1]["content"])["result"]
        self.assertIn("首次失败仍保留", answer["text"])
        self.assertIn("不施加其再次失败的后果", answer["text"])
        with self.db.work() as work:
            first, = work.checks.for_turn(execution.claim.session_id, execution.claim.turn_id)
            self.assertFalse(first.outcome.passed)
            self.assertEqual(first.check_id, ids[0])
            self.assertIsNone(work.states.get(first.session_id, "director", "push-" + first.check_id))

    def test_push_executes_once_and_cannot_be_pushed_again(self):
        execution = self.room()
        rng, ids = SequenceRandom(9, 9, 9, 9), []
        runner, model = self.director(rng, [self.ask(), self.push_after(ids), self.push_after(ids), self.finish()], version=24)
        runner.run(execution)
        self.answer(execution, "confirm")
        runner.run(self.claim(execution))
        second_request = self.read(execution)["pending"]["request_id"]
        self.answer(execution, "confirm", request_id=second_request)
        self.answer(execution, "confirm", request_id=second_request)
        record = runner.run(self.claim(execution))
        self.assertEqual((record.status, rng.calls), ("draft_ready", 4))
        self.assertIn("pushed_check_cannot_be_pushed_again", model.requests[-1][-1]["content"])
        with self.db.work() as work:
            checks = work.checks.for_turn(execution.claim.session_id, execution.claim.turn_id)
            self.assertEqual(len(checks), 2)
            self.assertEqual(work.states.get(checks[0].session_id, "director", "push-" + ids[0]).payload["check_id"], ids[1])

    def test_success_cannot_supply_a_push(self):
        execution = self.room()
        rng, ids = SequenceRandom(1, 1), []
        runner, model = self.director(rng, [self.ask(), self.push_after(ids), self.finish()], version=24)
        runner.run(execution)
        self.answer(execution, "confirm")
        self.assertEqual(runner.run(self.claim(execution)).status, "draft_ready")
        self.assertEqual(rng.calls, 2)
        self.assertIn("push_requires_read_failed_public_check", model.requests[-1][-1]["content"])

    def test_same_original_failure_cannot_supply_two_different_pushes(self):
        execution = self.room()
        rng, ids = SequenceRandom(9, 9, 2, 2), []
        case = self

        class Again:
            def for_messages(self, messages):
                return case.ask(goal="改用第三种说法再尝试", pushed_from=ids[0], risk="可能损坏资料")

        runner, model = self.director(rng, [self.ask(), self.push_after(ids), Again(), self.finish()], version=24)
        runner.run(execution)
        self.answer(execution, "confirm")
        runner.run(self.claim(execution))
        self.answer(execution, "confirm")
        record = runner.run(self.claim(execution))
        self.assertEqual((record.status, rng.calls), ("draft_ready", 4))
        self.assertIn("failed_check_already_pushed", model.requests[-1][-1]["content"])

    def test_sanity_refusal_does_not_compute_or_award_immunity(self):
        execution = self.room()
        rng = SequenceRandom()
        runner, _ = self.director(rng, [
            call("skill", {"name": "combat-sanity"}, "sanity-guide"),
            call("run_action", {"action": "combat_check", "arguments": {
                "goal": "处理已经目击的理智冲击", "kind": "cause_sanity", "target": "form"}}, "sanity"),
            self.finish(),
        ], version=24)
        runner.run(execution)
        self.assertIn("理智检定", self.read(execution)["pending"]["prompt"])
        self.assertIn("处理已经目击的理智冲击", self.read(execution)["pending"]["prompt"])
        self.answer(execution, "cancel")
        self.assertEqual(runner.run(self.claim(execution)).status, "draft_ready")
        self.assertEqual(rng.calls, 0)
        self.assertNotIn("public_rolls", self.read(execution))
        with self.db.work() as work:
            self.assertEqual(work.checks.for_turn(execution.claim.session_id, execution.claim.turn_id), ())

    def test_push_requires_real_source_and_risk_before_any_confirmation(self):
        for args, rejection in (({"pushed_from": "check-not-real", "risk": "可能失去线索"}, "push_requires_read_failed_public_check"),
                                ({"pushed_from": "check-not-real"}, "invalid_tool_arguments")):
            with self.subTest(args=args):
                execution = self.room()
                rng = SequenceRandom()
                runner, model = self.director(rng, [self.ask(**args), self.finish()], version=24)
                self.assertEqual(runner.run(execution).status, "draft_ready")
                self.assertEqual(rng.calls, 0)
                self.assertIsNone(self.read(execution)["pending"])
                self.assertIn(rejection, model.requests[-1][-1]["content"])

    def test_combat_skill_roll_cannot_supply_a_push(self):
        execution = self.room()
        rng, ids = SequenceRandom(9, 9), []
        runner, model = self.director(rng, [self.ask(attribute=None, skill="brawl"), self.push_after(ids), self.finish()], version=24)
        runner.run(execution)
        self.answer(execution, "confirm")
        self.assertEqual(runner.run(self.claim(execution)).status, "draft_ready")
        self.assertEqual(rng.calls, 2)
        self.assertIn("push_requires_read_failed_public_check", model.requests[-1][-1]["content"])

    def test_worker_rebuild_preserves_explanation_and_refusal(self):
        execution = self.room()
        rng = SequenceRandom()
        runner, _ = self.director(rng, [self.ask()], version=24)
        runner.run(execution)
        prompt = self.read(execution)["pending"]["prompt"]
        self.answer(execution, "cancel")
        replacement, model = self.director(rng, [self.finish()], version=24)
        record = replacement.run(self.claim(execution))
        self.assertEqual((record.status, rng.calls), ("draft_ready", 0))
        self.assertIn("packet_rebuilt", [item.code for item in record.trace])
        self.assertIn("查看残缺记录中的线索", str(model.requests))
        self.assertIn("行动：", prompt)

    def test_new_runner_recovers_old_v23_pending_schema(self):
        execution = self.room()
        rng = SequenceRandom()
        old, _ = self.director(rng, [call("check", {"goal": "旧版尝试", "attribute": "intelligence"})], version=23)
        paused = old.run(execution)
        self.answer(execution, "cancel")
        current, model = self.director(rng, [self.finish()], version=24)
        record = current.run(self.claim(execution))
        self.assertEqual((record.status, record.profile, rng.calls), ("draft_ready", paused.profile, 0))
        self.assertNotIn("## 玩家行动与叙事节奏", model.requests[0][0]["content"])


if __name__ == "__main__":
    unittest.main()
