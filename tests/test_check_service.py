from copy import deepcopy
import unittest

from src_test.domain.game.access import AccessDenied
from src_test.domain.game.checks import CheckConflict, CheckRequest, UnsupportedRule
from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.storage import RollbackOnlyError
from src_test.domain.game.turns import ConfirmationReply, TurnConflict
from src_test.service.check_service import CheckService, confirmation_binding
from src_test.service.room_state_service import RoomStateService
from src_test.service.session_service import SessionService
from src_test.service.turn_service import TurnService
from tests.check_fixtures import SequenceRandom, seed_check_rooms
from tests.fakes_runtime import MemoryDatabase


class CheckServiceTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        with self.db.work() as work:
            self.owner, self.player, self.other = seed_check_rooms(work)
            work.commit()
        self.turns = TurnService(self.db.work, clock=lambda: 1000000)
        self.view = self.turns.submit(self.player, "room-a", "actor-a",
            PlayerCommand(command_id="command-1", expected_state_version=1, message="测试动作"))
        self.run = self.turns.start("room-a", self.view.turn_id, expected_revision=0)

    def request(self, action="action-1", kind="sanity", **values):
        plan = {"kind": kind, **values}
        if kind == "sanity":
            plan = {"success_loss": "0", "failure_loss": "1d6", **plan}
        return CheckRequest(action_id=action, plan=plan)

    def resolve(self, service, request, run=None):
        run = run or self.run
        return service.resolve("room-a", run.turn_id, execution_id=run.execution_id,
                               expected_revision=run.revision, request=request)

    def apply(self, service, *, commit=True):
        with self.db.work() as work:
            guard = self.turns.for_settlement(work, "room-a", self.run.turn_id,
                execution_id=self.run.execution_id, expected_revision=self.run.revision)
            editor = RoomStateService.for_turn(work, self.player, "room-a", "actor-a", expected_state_version=1)
            results = service.apply_in(work, guard, editor)
            guard.complete()
            if commit:
                work.commit()
            return results

    def test_persisted_result_is_reused_without_randomness_across_instances(self):
        random = SequenceRandom(7, 8, 3)
        service = CheckService(self.db.work, random_below=random)
        first = self.resolve(service, self.request())
        second = self.resolve(CheckService(self.db.work, random_below=SequenceRandom()), self.request())
        self.assertEqual(first, second)
        self.assertEqual(random.calls, 3)
        self.assertEqual(self.db.data["states"][("room-a", "character", "actor-a")].payload["current"]["sheet"]["vitals"]["sanity"], 50)

    def test_same_action_id_cannot_change_input_or_visibility(self):
        service = CheckService(self.db.work, random_below=SequenceRandom(7, 8, 0))
        self.resolve(service, self.request())
        for request in (self.request(failure_loss="1d10"), self.request().model_copy(update={"hidden": True})):
            with self.assertRaises(CheckConflict):
                self.resolve(service, request)

    def test_target_is_read_from_room_and_missing_skill_is_not_zero(self):
        service = CheckService(self.db.work, random_below=SequenceRandom(9, 2))
        result = self.resolve(service, self.request(kind="percentile", field={"kind": "attribute", "key": "strength"}, difficulty="hard"))
        self.assertEqual((result.outcome.target, result.outcome.threshold, result.outcome.passed), (59, 29, True))
        with self.assertRaises(UnsupportedRule):
            self.resolve(service, self.request(action="missing", kind="percentile", field={"kind": "skill", "key": "missing"}))

    def test_sanity_fumble_maximizes_failure_loss_without_rolling_it(self):
        random = SequenceRandom(0, 0)
        result = self.resolve(CheckService(self.db.work, random_below=random), self.request())
        self.assertEqual((result.outcome.value, result.outcome.loss, result.outcome.effect.after), (100, 6, 44))
        self.assertTrue(result.outcome.loss_maximized)
        self.assertEqual(random.calls, 2)
        self.assertIn("intelligence_check_needed", result.outcome.followups)

    def test_sequential_sanity_checks_use_projected_resources_and_apply_once(self):
        service = CheckService(self.db.work, random_below=SequenceRandom(0, 0, 8, 4, 0))
        first = self.resolve(service, self.request())
        second = self.resolve(service, self.request(action="action-2"))
        self.assertEqual(first.outcome.effect.after, second.outcome.target)
        self.assertEqual(second.outcome.effect.after, 43)
        applied = self.apply(service)
        self.assertTrue(all(record.applied_state_version == 2 for record in applied))
        view = RoomStateService(self.db.work).character_view(self.player, "room-a", "actor-a")
        self.assertEqual(view.sheet.vitals.sanity, 43)
        other = RoomStateService(self.db.work).character_view(self.player, "room-b", "actor-a")
        self.assertEqual(other.sheet.vitals.sanity, 50)
        original = self.resolve(CheckService(self.db.work, random_below=SequenceRandom()), self.request())
        self.assertEqual(original.outcome, first.outcome)
        self.assertEqual(original.applied_state_version, 2)

    def test_sanity_never_becomes_negative_and_requires_keeper_followup(self):
        service = CheckService(self.db.work, random_below=SequenceRandom(0, 0))
        result = self.resolve(service, self.request(failure_loss="100"))
        self.assertEqual((result.outcome.loss, result.outcome.effect.after), (100, 0))
        self.assertIn("sanity_zero_review", result.outcome.followups)

    def test_invalid_loss_and_unsupported_luck_do_not_consume_randomness(self):
        random = SequenceRandom()
        service = CheckService(self.db.work, random_below=random)
        with self.assertRaises(UnsupportedRule):
            self.resolve(service, self.request(success_loss="1d6-2"))
        with self.assertRaises(UnsupportedRule):
            self.resolve(service, self.request(kind="percentile", field={"kind": "luck", "key": "luck"}, bonus=1))
        self.assertEqual(random.calls, 0)
        self.assertFalse(self.db.data["checks"])

    def test_magic_spend_projects_available_mp_and_rejects_insufficient_resources(self):
        service = CheckService(self.db.work, random_below=SequenceRandom())
        self.resolve(service, self.request(kind="magic_spend", points=5))
        with self.assertRaises(UnsupportedRule):
            self.resolve(service, self.request(action="too-much", kind="magic_spend", points=4))
        self.resolve(service, self.request(action="remaining", kind="magic_spend", points=3))
        self.apply(service)
        self.assertEqual(RoomStateService(self.db.work).character_view(self.player, "room-a", "actor-a").sheet.vitals.magic_points, 0)

    def test_resource_application_rolls_back_but_the_committed_roll_is_retained(self):
        service = CheckService(self.db.work, random_below=SequenceRandom(0, 0))
        result = self.resolve(service, self.request())
        before = deepcopy(self.db.data)
        self.apply(service, commit=False)
        self.assertEqual(self.db.data, before)
        self.assertEqual(self.resolve(CheckService(self.db.work, random_below=SequenceRandom()), self.request()), result)
        self.apply(service)

    def test_duplicate_application_in_same_transaction_forbids_partial_commit(self):
        service = CheckService(self.db.work, random_below=SequenceRandom(0, 0))
        self.resolve(service, self.request())
        before = deepcopy(self.db.data)
        with self.db.work() as work:
            guard = self.turns.for_settlement(work, "room-a", self.run.turn_id,
                execution_id=self.run.execution_id, expected_revision=self.run.revision)
            editor = RoomStateService.for_turn(work, self.player, "room-a", "actor-a", expected_state_version=1)
            service.apply_in(work, guard, editor)
            with self.assertRaises(CheckConflict):
                service.apply_in(work, guard, editor)
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        self.assertEqual(self.db.data, before)

    def test_revoked_actor_and_stale_executor_cannot_generate_fresh_roll(self):
        self.turns.abandon("room-a", self.run.turn_id, expected_revision=self.run.revision)
        with self.assertRaises(TurnConflict):
            self.resolve(CheckService(self.db.work, random_below=SequenceRandom()), self.request())
        SessionService(self.db.work).remove_member(self.owner, "room-a", self.player.user_id)
        with self.assertRaises(AccessDenied):
            self.resolve(CheckService(self.db.work, random_below=SequenceRandom()), self.request())

    def test_confirmation_is_bound_to_exact_check_plan_and_must_be_confirmed(self):
        request = self.request()
        pending = self.turns.request_confirmation("room-a", self.run.turn_id, execution_id=self.run.execution_id,
            expected_revision=self.run.revision, public_prompt="确认本次检定吗？", private_payload=confirmation_binding(request))
        ready = self.turns.respond(self.player, "room-a", self.run.turn_id,
            ConfirmationReply(request_id=pending.request_id, expected_state_version=1, decision="confirm"))
        resumed = self.turns.start("room-a", self.run.turn_id, expected_revision=ready.revision)
        service = CheckService(self.db.work, random_below=SequenceRandom(0, 0))
        with self.assertRaises(CheckConflict):
            self.resolve(service, request.model_copy(update={"action_id": "different", "confirmation_request_id": pending.request_id}), resumed)
        bound = request.model_copy(update={"confirmation_request_id": pending.request_id})
        self.resolve(service, bound, resumed)

    def test_unverified_room_rules_profile_is_not_silently_used(self):
        self.db.data["sessions"]["room-a"] = self.db.data["sessions"]["room-a"].model_copy(update={"rules_version": "unknown"})
        with self.assertRaises(UnsupportedRule):
            self.resolve(CheckService(self.db.work, random_below=SequenceRandom()), self.request())

    def test_cancelled_confirmation_cannot_be_bypassed_by_omitting_its_id(self):
        request = self.request()
        pending = self.turns.request_confirmation("room-a", self.run.turn_id, execution_id=self.run.execution_id,
            expected_revision=self.run.revision, public_prompt="确认本次检定吗？", private_payload=confirmation_binding(request))
        ready = self.turns.respond(self.player, "room-a", self.run.turn_id,
            ConfirmationReply(request_id=pending.request_id, expected_state_version=1, decision="cancel"))
        resumed = self.turns.start("room-a", self.run.turn_id, expected_revision=ready.revision)
        random = SequenceRandom()
        with self.assertRaises(CheckConflict):
            self.resolve(CheckService(self.db.work, random_below=random), request, resumed)
        self.assertEqual(random.calls, 0)

    def test_handles_cannot_be_mixed_between_transactions(self):
        service = CheckService(self.db.work, random_below=SequenceRandom(0, 0))
        self.resolve(service, self.request())
        with self.db.work() as first, self.db.work() as second:
            guard = self.turns.for_settlement(first, "room-a", self.run.turn_id,
                execution_id=self.run.execution_id, expected_revision=self.run.revision)
            editor = RoomStateService.for_turn(second, self.player, "room-a", "actor-a", expected_state_version=1)
            with self.assertRaises(CheckConflict):
                service.apply_in(second, guard, editor)


if __name__ == "__main__":
    unittest.main()
