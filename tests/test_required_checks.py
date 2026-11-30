"""Required rolls wait durably and cannot be cancelled or skipped through another API."""

from copy import deepcopy
import unittest

from src_test.domain.game.turns import ConfirmationRecord, RoomBusy, TurnConflict
from src_test.service.job_service import JobService
from src_test.service.turn_service import TurnService
from tests import test_check_explanations as explanations
from tests import test_confirmed_rolls as helpers
from tests.check_fixtures import SequenceRandom
from tests.test_director_actions import call


class RequiredCheckTests(unittest.TestCase):
    room = helpers.ConfirmedRollTests.room
    director = helpers.ConfirmedRollTests.director
    read = helpers.ConfirmedRollTests.read
    answer = helpers.ConfirmedRollTests.answer
    claim = helpers.ConfirmedRollTests.claim
    finish = staticmethod(explanations.CheckExplanationTests.finish)
    ask = staticmethod(explanations.CheckExplanationTests.ask)

    def cancel_response(self, execution):
        view = self.read(execution)
        return self.fixture.client.post(self.fixture.path + "/turns/" + execution.claim.turn_id + "/confirmations",
            headers=self.fixture.player_headers, json={"request_id": view["pending"]["request_id"],
                "expected_state_version": view["base_state_version"], "decision": "cancel"})

    def expire(self, execution):
        view = self.read(execution)
        key = (execution.claim.session_id, view["pending"]["request_id"])
        request = self.db.data["confirmations"][key]
        self.db.data["confirmations"][key] = request.model_copy(update={"expires_at": 1})

    def test_required_view_rejects_direct_cancel_without_consuming_dice_or_turn(self):
        execution, rng = self.room(), SequenceRandom(2, 2)
        runner, _ = self.director(rng, [self.ask(required=True), self.finish()], version=25)
        self.assertEqual(runner.run(execution).status, "waiting_input")
        view = self.read(execution)
        self.assertTrue(view["pending"]["required"])
        self.assertIn("判定已触发", view["pending"]["prompt"])
        before = deepcopy(self.db.data)
        self.assertEqual(self.cancel_response(execution).status_code, 409)
        self.assertEqual(self.db.data, before)
        self.assertEqual(rng.calls, 0)
        self.answer(execution, "confirm")
        record = runner.run(self.claim(execution))
        self.assertEqual((record.status, rng.calls), ("draft_ready", 2))

    def test_optional_check_keeps_cancel(self):
        execution, rng = self.room(), SequenceRandom()
        runner, _ = self.director(rng, [self.ask(required=False), self.finish()], version=25)
        runner.run(execution)
        self.assertFalse(self.read(execution)["pending"]["required"])
        self.assertEqual(self.cancel_response(execution).status_code, 200)
        self.assertEqual(runner.run(self.claim(execution)).status, "draft_ready")
        self.assertEqual(rng.calls, 0)

    def test_required_expiry_keeps_job_waiting_and_allows_later_confirm(self):
        execution, rng = self.room(), SequenceRandom(2, 2)
        runner, _ = self.director(rng, [self.ask(required=True), self.finish()], version=25)
        runner.run(execution)
        self.expire(execution)
        jobs = JobService(self.db.work)
        self.assertIsNone(jobs.claim(execution.claim.session_id, execution.claim.job_id, worker_id="expiry"))
        self.assertEqual(self.read(execution)["status"], "waiting_input")
        self.assertTrue(self.read(execution)["pending"]["required"])
        self.answer(execution, "confirm")
        self.assertEqual(runner.run(self.claim(execution)).status, "draft_ready")
        self.assertEqual(rng.calls, 2)

    def test_pending_required_cannot_be_abandoned_or_replaced_by_next_action(self):
        execution, rng = self.room(), SequenceRandom()
        runner, _ = self.director(rng, [self.ask(required=True)], version=25)
        runner.run(execution)
        view = self.read(execution)
        with self.assertRaises(TurnConflict):
            TurnService(self.db.work).abandon(execution.claim.session_id, execution.claim.turn_id,
                                            expected_revision=view["revision"])
        from src_test.domain.game.contracts import PlayerCommand
        with self.assertRaises(RoomBusy):
            TurnService(self.db.work).submit(self.fixture.player, execution.claim.session_id, view["character_id"],
                PlayerCommand(command_id="skip-required", expected_state_version=view["base_state_version"], message="离开此处"))
        self.assertEqual(self.read(execution)["pending"], view["pending"])

    def test_worker_rebuild_retains_required_and_rolls_only_once(self):
        execution, rng = self.room(), SequenceRandom(2, 2)
        old, _ = self.director(rng, [self.ask(required=True)], version=25)
        paused = old.run(execution)
        pending = self.read(execution)["pending"]
        self.answer(execution, "confirm")
        self.answer(execution, "confirm", request_id=pending["request_id"])
        replacement, _ = self.director(rng, [self.finish()], version=25)
        record = replacement.run(self.claim(execution))
        self.assertEqual((record.status, record.profile, rng.calls), ("draft_ready", paused.profile, 2))
        with self.db.work() as work:
            self.assertEqual(len(work.checks.for_turn(execution.claim.session_id, execution.claim.turn_id)), 1)

    def test_confirmed_required_result_cannot_be_abandoned_before_settlement(self):
        execution, rng = self.room(), SequenceRandom(2, 2)
        runner, _ = self.director(rng, [self.ask(required=True), self.finish()], version=25)
        runner.run(execution)
        self.answer(execution, "confirm")
        runner.run(self.claim(execution))
        view = self.read(execution)
        with self.assertRaises(TurnConflict):
            TurnService(self.db.work).abandon(execution.claim.session_id, execution.claim.turn_id,
                                            expected_revision=view["revision"])

    def sanity_replies(self):
        return [call("skill", {"name": "combat-sanity"}, "sanity-guide"),
                call("run_action", {"action": "combat_check", "arguments": {
                    "goal": "处理已经目击的理智冲击", "kind": "cause_sanity", "target": "form"}}, "sanity"),
                self.finish()]

    def test_configured_sanity_is_required_without_model_flag(self):
        execution, rng = self.room(), SequenceRandom(2, 2)
        runner, _ = self.director(rng, self.sanity_replies(), version=25)
        runner.run(execution)
        self.assertTrue(self.read(execution)["pending"]["required"])
        self.assertEqual(self.cancel_response(execution).status_code, 409)
        self.answer(execution, "confirm")
        self.assertEqual(runner.run(self.claim(execution)).status, "draft_ready")
        self.assertEqual(rng.calls, 2)

    def test_npc_attack_and_major_wound_followup_are_required(self):
        execution, rng = self.room(), SequenceRandom(1, 1, 5, 9, 9)
        with self.db.work() as work:
            row = work.states.get(execution.claim.session_id, "gameplay", "encounter")
            payload = deepcopy(row.payload)
            payload["duels"]["test_duel"]["opened"] = True
            work.states.put(execution.claim.session_id, "gameplay", "encounter", payload, expected_version=row.version)
            work.commit()
        runner, _ = self.director(rng, [
            call("skill", {"name": "combat-sanity"}, "combat-guide"),
            call("run_action", {"action": "combat_check", "arguments": {
                "goal": "处理已经发生的袭击", "kind": "combat_exchange", "target": "test_duel",
                "initiator": "npc", "attack": "claw", "response": "none"}}, "attack"),
            self.finish(),
        ], version=25)
        runner.run(execution)
        self.assertTrue(self.read(execution)["pending"]["required"])
        self.assertEqual(self.cancel_response(execution).status_code, 409)
        self.answer(execution, "confirm")
        self.assertEqual(runner.run(self.claim(execution)).status, "waiting_input")
        self.assertTrue(self.read(execution)["pending"]["required"])
        self.assertIn("重伤体质", self.read(execution)["pending"]["prompt"])
        self.assertEqual(self.cancel_response(execution).status_code, 409)
        self.answer(execution, "confirm")
        self.assertEqual(runner.run(self.claim(execution)).status, "draft_ready")
        self.assertEqual(rng.calls, 5)

    def test_player_attack_can_be_withdrawn_before_first_roll(self):
        execution, rng = self.room(), SequenceRandom()
        runner, _ = self.director(rng, [
            call("skill", {"name": "combat-sanity"}, "combat-guide"),
            call("run_action", {"action": "combat_check", "arguments": {
                "goal": "尝试攻击", "kind": "combat_exchange", "target": "test_duel",
                "initiator": "investigator", "attack": "fist", "response": "dodge"}}, "attack"),
            self.finish(),
        ], version=25)
        runner.run(execution)
        self.assertFalse(self.read(execution)["pending"]["required"])
        self.assertEqual(self.cancel_response(execution).status_code, 200)
        self.assertEqual(runner.run(self.claim(execution)).status, "draft_ready")
        self.assertEqual(rng.calls, 0)

    def test_intelligence_after_sanity_loss_is_required_and_preserves_first_roll(self):
        execution, rng = self.room(), SequenceRandom(1, 9, 5, 9, 9)
        runner, _ = self.director(rng, self.sanity_replies(), version=25)
        runner.run(execution)
        self.answer(execution, "confirm")
        self.assertEqual(runner.run(self.claim(execution)).status, "waiting_input")
        view = self.read(execution)
        self.assertTrue(view["pending"]["required"])
        self.assertIn("智力检定", view["pending"]["prompt"])
        self.assertEqual(view["public_rolls"][0]["loss"], 6)
        self.assertEqual(self.cancel_response(execution).status_code, 409)
        self.assertEqual(self.read(execution)["public_rolls"], view["public_rolls"])
        self.expire(execution)
        self.answer(execution, "confirm")
        self.assertEqual(runner.run(self.claim(execution)).status, "draft_ready")
        self.assertEqual(rng.calls, 5)

    def test_v24_pending_sanity_keeps_original_cancellation_policy(self):
        execution, rng = self.room(), SequenceRandom()
        old, _ = self.director(rng, self.sanity_replies()[:2], version=24)
        paused = old.run(execution)
        self.assertFalse(self.read(execution)["pending"]["required"])
        self.assertEqual(self.cancel_response(execution).status_code, 200)
        current, _ = self.director(rng, [self.finish()], version=25)
        result = current.run(self.claim(execution))
        self.assertEqual((result.status, result.profile, rng.calls), ("draft_ready", paused.profile, 0))

    def test_pushed_attempt_cannot_be_forced(self):
        execution, rng = self.room(), SequenceRandom()
        runner, model = self.director(rng, [self.ask(required=True, pushed_from="check-missing", risk="风险"),
                                          self.finish()], version=25)
        self.assertEqual(runner.run(execution).status, "draft_ready")
        self.assertIn("invalid_tool_arguments", model.requests[-1][-1]["content"])
        self.assertEqual(rng.calls, 0)

    def test_required_is_strict_boolean(self):
        execution, rng = self.room(), SequenceRandom()
        runner, model = self.director(rng, [self.ask(required="true"), self.finish()], version=25)
        self.assertEqual(runner.run(execution).status, "draft_ready")
        self.assertIn("bool_type", model.requests[-1][-1]["content"])
        self.assertIsNone(self.read(execution)["pending"])

    def test_confirmation_roundtrip_uses_existing_json_storage(self):
        execution, rng = self.room(), SequenceRandom()
        runner, _ = self.director(rng, [self.ask(required=True)], version=25)
        runner.run(execution)
        with self.db.work() as work:
            saved, = work.confirmations.for_turn(execution.claim.session_id, execution.claim.turn_id)
        restored = ConfirmationRecord.model_validate_json(saved.model_dump_json())
        self.assertTrue(restored.required)
        self.assertNotIn("required", restored.model_dump())
        self.assertTrue(restored.private_payload["required"])


if __name__ == "__main__":
    unittest.main()
