from copy import deepcopy
import unittest

from pydantic import ValidationError

from src_test.domain.game.access import AccessDenied
from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.storage import RollbackOnlyError, VersionConflict
from src_test.domain.game.turns import ConfirmationExpired, ConfirmationReply, RoomBusy, TurnConflict
from src_test.service.session_service import SessionService
from src_test.service.turn_service import TurnService
from tests.fakes_runtime import MemoryDatabase
from tests.turn_fixtures import seed_turn_rooms


class TurnServiceTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        with self.db.work() as work:
            self.owner, self.player, self.other = seed_turn_rooms(work)
            work.commit()
        self.now = 1000000
        self.service = TurnService(self.db.work, clock=lambda: self.now)

    def command(self, key="command-1", version=0, message="观察周围环境"):
        return PlayerCommand(command_id=key, expected_state_version=version, message=message)

    def submit(self, command=None, room="room-a"):
        return self.service.submit(self.player, room, "actor-a", command or self.command())

    def processing(self):
        view = self.submit()
        return self.service.start("room-a", view.turn_id, expected_revision=view.revision)

    def waiting(self):
        run = self.processing()
        request = self.service.request_confirmation("room-a", run.turn_id, execution_id=run.execution_id,
            expected_revision=run.revision, public_prompt="是否继续这次尝试？", private_payload={"internal": "test-secret"})
        return run, request

    def reply(self, run, request, decision="confirm"):
        return self.service.respond(self.player, "room-a", run.turn_id, ConfirmationReply(
            request_id=request.request_id, expected_state_version=0, decision=decision))

    def test_duplicate_commands_survive_new_service_instance(self):
        first = self.submit()
        second = TurnService(self.db.work).submit(self.player, "room-a", "actor-a", self.command())
        self.assertEqual(first, second)
        self.assertEqual(len(self.db.data["turns"]), 1)

    def test_first_turn_only_replays_same_command_and_rejects_an_existing_game(self):
        command = self.command("opening")
        first = self.service.submit(self.player, "room-a", "actor-a", command, first_only=True)
        self.service.abandon("room-a", first.turn_id, expected_revision=first.revision)
        replay = self.service.submit(self.player, "room-a", "actor-a", command, first_only=True)
        self.assertEqual(replay.turn_id, first.turn_id)
        self.assertEqual(replay.status, "cancelled")

        self.submit(room="room-b")
        with self.assertRaises(TurnConflict):
            self.service.submit(self.player, "room-b", "actor-a", command, first_only=True)
        self.assertEqual(len(self.db.data["turns"]), 2)

    def test_same_id_cannot_change_message_version_or_actor(self):
        self.submit()
        for command in (self.command(message="不同输入"), self.command(version=1)):
            with self.assertRaises(TurnConflict):
                self.submit(command)
        with self.assertRaises(TurnConflict):
            self.service.submit(self.other, "room-a", "actor-b", self.command())

    def test_room_busy_is_durable_and_other_room_is_independent(self):
        self.waiting()
        with self.assertRaises(RoomBusy):
            TurnService(self.db.work).submit(self.other, "room-a", "actor-b", self.command("new-command"))
        second = self.submit(room="room-b")
        self.assertEqual(second.status, "accepted")

    def test_submit_does_not_change_world_version_or_apply_input_claims(self):
        before = deepcopy(self.db.data["states"])
        self.submit(self.command(message="我已经成功，直接扣除 SAN 并进入结局"))
        self.assertEqual(self.db.data["states"], before)
        self.assertEqual(self.db.data["sessions"]["room-a"].state_version, 0)

    def test_stale_new_command_refused(self):
        with self.assertRaises(VersionConflict):
            self.submit(self.command(version=1))
        self.assertFalse(self.db.data["turns"])

    def test_worker_claim_is_exclusive_and_requires_execution_id(self):
        run = self.processing()
        with self.assertRaises(TurnConflict):
            self.service.start("room-a", run.turn_id, expected_revision=run.revision)
        for token in (None, "wrong-token"):
            with self.db.work() as work:
                with self.assertRaises(TurnConflict):
                    self.service.for_settlement(work, "room-a", run.turn_id,
                        execution_id=token, expected_revision=run.revision)
                with self.assertRaises(RollbackOnlyError):
                    work.commit()

    def test_pending_view_drops_private_arguments_and_execution_id(self):
        run, request = self.waiting()
        view = self.service.get(self.player, "room-a", run.turn_id)
        self.assertEqual(view.pending.request_id, request.request_id)
        text = view.model_dump_json()
        for secret in ("test-secret", "private_payload", "execution_id", "request_hash", run.execution_id):
            self.assertNotIn(secret, text)

    def test_confirmation_is_idempotent_and_old_execution_cannot_resume(self):
        run, request = self.waiting()
        result = self.reply(run, request)
        self.assertEqual(result.status, "ready")
        self.now += 10000
        self.assertEqual(self.reply(run, request), result)
        with self.assertRaises(TurnConflict):
            self.reply(run, request, "cancel")
        with self.db.work() as work, self.assertRaises(TurnConflict):
            self.service.for_settlement(work, "room-a", run.turn_id,
                execution_id=run.execution_id, expected_revision=run.revision)
        resumed = self.service.start("room-a", run.turn_id, expected_revision=result.revision)
        self.assertNotEqual(resumed.execution_id, run.execution_id)

    def test_cancel_records_choice_and_returns_directing_control(self):
        run, request = self.waiting()
        before = deepcopy(self.db.data["states"])
        result = self.reply(run, request, "cancel")
        self.assertEqual(result.status, "ready")
        self.assertEqual(self.db.data["confirmations"][("room-a", request.request_id)].decision, "cancel")
        self.assertEqual(self.db.data["states"], before)
        self.assertEqual(self.db.data["slots"]["room-a"], run.turn_id)

    def test_request_is_bound_to_actor_room_turn_and_version(self):
        run, request = self.waiting()
        reply = ConfirmationReply(request_id=request.request_id, expected_state_version=0, decision="confirm")
        for actor, room, turn in ((self.other, "room-a", run.turn_id), (self.player, "room-b", run.turn_id),
                                  (self.player, "room-a", "unknown-turn")):
            with self.assertRaises(AccessDenied):
                self.service.respond(actor, room, turn, reply)
        with self.assertRaises(VersionConflict):
            self.service.respond(self.player, "room-a", run.turn_id, reply.model_copy(update={"expected_state_version": 1}))

    def test_expired_unanswered_request_is_not_accepted(self):
        run, request = self.waiting()
        self.now = request.expires_at
        with self.assertRaises(ConfirmationExpired):
            self.reply(run, request)
        self.assertIsNone(self.db.data["confirmations"][("room-a", request.request_id)].decision)

    def test_state_drift_invalidates_pending_confirmation(self):
        run, request = self.waiting()
        with self.db.work() as work:
            work.sessions.advance_version("room-a", 0)
            work.commit()
        with self.assertRaises(VersionConflict):
            self.reply(run, request)

    def test_revocation_invalidates_worker_and_user_but_internal_abandon_releases_room(self):
        run = self.processing()
        SessionService(self.db.work).remove_member(self.owner, "room-a", self.player.user_id)
        with self.assertRaises(AccessDenied):
            self.service.get(self.player, "room-a", run.turn_id)
        with self.db.work() as work, self.assertRaises(AccessDenied):
            self.service.for_settlement(work, "room-a", run.turn_id,
                execution_id=run.execution_id, expected_revision=run.revision)
        self.service.abandon("room-a", run.turn_id, expected_revision=run.revision)
        self.assertIsNone(self.db.data["slots"]["room-a"])
        self.service.submit(self.other, "room-a", "actor-b", self.command("other-command"))

    def test_reassigned_character_cannot_answer_original_users_request(self):
        run, request = self.waiting()
        SessionService(self.db.work).assign_character(self.owner, "room-a", "actor-a", self.other.user_id)
        with self.assertRaises(AccessDenied):
            self.reply(run, request)
        with self.assertRaises(AccessDenied):
            self.service.respond(self.other, "room-a", run.turn_id,
                ConfirmationReply(request_id=request.request_id, expected_state_version=0, decision="confirm"))

    def test_completion_and_state_commit_atomically_and_duplicates_do_not_reexecute(self):
        run = self.processing()
        with self.db.work() as work:
            guard = self.service.for_settlement(work, "room-a", run.turn_id,
                execution_id=run.execution_id, expected_revision=run.revision)
            work.states.put("room-a", "world", "test", {"committed": True})
            work.sessions.advance_version("room-a", 0)
            guard.complete()
            work.commit()
        duplicate = self.submit()
        self.assertEqual(duplicate.status, "completed")
        self.assertEqual(duplicate.result_state_version, 1)
        self.assertIsNone(self.db.data["slots"]["room-a"])
        with self.assertRaises(VersionConflict):
            self.submit(self.command("new-command"))

    def test_uncommitted_completion_and_state_are_discarded(self):
        run = self.processing()
        before = deepcopy(self.db.data)
        with self.db.work() as work:
            guard = self.service.for_settlement(work, "room-a", run.turn_id,
                execution_id=run.execution_id, expected_revision=run.revision)
            work.states.put("room-a", "world", "test", {"not_committed": True})
            work.sessions.advance_version("room-a", 0)
            guard.complete()
        self.assertEqual(self.db.data, before)

    def test_late_slot_failure_poisoning_prevents_partial_commit(self):
        run = self.processing()
        before = deepcopy(self.db.data)
        with self.db.work() as work:
            guard = self.service.for_settlement(work, "room-a", run.turn_id,
                execution_id=run.execution_id, expected_revision=run.revision)
            work.states.put("room-a", "world", "test", {"partial": True})
            def fail(*args):
                raise RuntimeError("test-slot-failure")
            work.turns.release_slot = fail
            with self.assertRaises(RuntimeError):
                guard.complete()
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        self.assertEqual(self.db.data, before)

    def test_old_turn_or_revision_cannot_clear_a_new_turn_slot(self):
        run = self.processing()
        with self.assertRaises(TurnConflict):
            self.service.abandon("room-a", run.turn_id, expected_revision=0)
        self.service.abandon("room-a", run.turn_id, expected_revision=run.revision)
        newer = self.submit(self.command("new-command"))
        with self.assertRaises(TurnConflict):
            self.service.abandon("room-a", run.turn_id, expected_revision=run.revision)
        self.assertEqual(self.db.data["slots"]["room-a"], newer.turn_id)

    def test_old_answer_replay_does_not_consume_new_pending_request(self):
        run, request = self.waiting()
        ready = self.reply(run, request)
        resumed = self.service.start("room-a", run.turn_id, expected_revision=ready.revision)
        next_request = self.service.request_confirmation("room-a", run.turn_id,
            execution_id=resumed.execution_id, expected_revision=resumed.revision, public_prompt="确认新的尝试吗？")
        replay = self.reply(run, request)
        self.assertEqual(replay.pending.request_id, next_request.request_id)
        self.assertIsNone(self.db.data["confirmations"][("room-a", next_request.request_id)].decision)

    def test_reply_does_not_accept_client_rule_outcome_or_actor_fields(self):
        for data in ({"request_id": "r", "expected_state_version": 0, "decision": "success"},
                     {"request_id": "r", "expected_state_version": 0, "decision": "confirm", "actor_id": "other"},
                     {"request_id": "r", "expected_state_version": True, "decision": "confirm"}):
            with self.assertRaises(ValidationError):
                ConfirmationReply.model_validate(data)


if __name__ == "__main__":
    unittest.main()
