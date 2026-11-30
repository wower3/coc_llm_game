import unittest
from unittest.mock import patch

from src_test.domain.game.access import AccessConflict, AccessDenied, Account, Principal
from src_test.domain.game.storage import SessionRecord
from src_test.service.session_service import SessionService
from tests.fakes_runtime import MemoryDatabase


class SessionServiceTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        self.service = SessionService(self.db.work)
        self.owner, self.player, self.other = (Principal(user_id=x) for x in ("owner-user", "player-user", "other-user"))
        with self.db.work() as work:
            for actor in (self.owner, self.player, self.other):
                work.accounts.add(Account(user_id=actor.user_id, login=actor.user_id, password_hash="unused"))
            for room, actor in (("room-a", self.owner), ("room-b", self.other)):
                self.service.initialize_room(work, SessionRecord(session_id=room, scenario_id="test_only",
                    scenario_version="test-only", rules_version="test-only"), actor)
            work.commit()
        self.service.add_member(self.owner, "room-a", self.player.user_id)
        self.character = self.service.create_character(self.owner, "room-a", self.player.user_id)

    def test_user_room_character_are_independent_ids(self):
        self.assertEqual(len({self.player.user_id, "room-a", self.character.character_id}), 3)
        self.assertEqual(self.service.my_characters(self.player, "room-a"), (self.character,))
        self.assertEqual(self.service.my_characters(self.owner, "room-a"), ())

    def test_cross_room_and_missing_room_have_same_denial(self):
        for room in ("room-b", "missing-room"):
            with self.subTest(room=room), self.assertRaises(AccessDenied):
                self.service.room(self.player, room)
        self.assertEqual(self.service.room(self.player, "room-a").session_id, "room-a")

    def test_only_owner_can_add_remove_or_assign(self):
        calls = [lambda: self.service.add_member(self.player, "room-a", self.other.user_id),
                 lambda: self.service.remove_member(self.player, "room-a", self.owner.user_id),
                 lambda: self.service.assign_character(self.player, "room-a", self.character.character_id, self.player.user_id),
                 lambda: self.service.create_character(self.player, "room-a", self.player.user_id)]
        for operation in calls:
            with self.assertRaises(AccessDenied):
                operation()

    def test_member_in_other_room_cannot_be_assigned_without_joining(self):
        with self.assertRaises(AccessDenied):
            self.service.assign_character(self.owner, "room-a", self.character.character_id, self.other.user_id)
        self.assertEqual(self.service.my_characters(self.player, "room-a"), (self.character,))

    def test_owner_has_no_implicit_control_over_players_character(self):
        with self.db.work() as work:
            with self.assertRaises(AccessDenied):
                self.service.require_actor(work, self.owner, "room-a", self.character.character_id)
        with self.db.work() as work:
            actor = self.service.require_actor(work, self.player, "room-a", self.character.character_id)
            self.assertEqual(actor.user_id, self.player.user_id)
            self.assertEqual(work.locks, ["room-a"])

    def test_cross_room_character_id_cannot_be_used(self):
        char_b = self.service.create_character(self.other, "room-b", self.other.user_id)
        with self.db.work() as work, self.assertRaises(AccessDenied):
            self.service.require_actor(work, self.player, "room-a", char_b.character_id)

    def test_membership_removal_releases_control_and_rejoin_does_not_restore_it(self):
        self.service.remove_member(self.owner, "room-a", self.player.user_id)
        with self.assertRaises(AccessDenied):
            self.service.room(self.player, "room-a")
        self.service.add_member(self.owner, "room-a", self.player.user_id)
        self.assertEqual(self.service.my_characters(self.player, "room-a"), ())
        with self.db.work() as work, self.assertRaises(AccessDenied):
            self.service.require_actor(work, self.player, "room-a", self.character.character_id)

    def test_failed_removal_rolls_back_control_release(self):
        original = self.db.work
        def failing_work():
            work = original()
            enter = work.__class__.__enter__
            # Wrap the repository after entering, leaving transaction semantics intact.
            class Wrapper:
                def __enter__(inner):
                    entered = enter(work)
                    entered.members.save = lambda row: (_ for _ in ()).throw(RuntimeError("write failed"))
                    return entered
                def __exit__(inner, *args):
                    return work.__exit__(*args)
            return Wrapper()
        with patch.object(self.service, "work_factory", failing_work), self.assertRaises(RuntimeError):
            self.service.remove_member(self.owner, "room-a", self.player.user_id)
        self.assertEqual(self.service.my_characters(self.player, "room-a"), (self.character,))

    def test_reassignment_invalidates_prior_controller(self):
        self.service.assign_character(self.owner, "room-a", self.character.character_id, self.owner.user_id)
        with self.db.work() as work, self.assertRaises(AccessDenied):
            self.service.require_actor(work, self.player, "room-a", self.character.character_id)
        with self.db.work() as work:
            self.service.require_actor(work, self.owner, "room-a", self.character.character_id)

    def test_owner_cannot_remove_self_or_be_demoted_by_add(self):
        with self.assertRaises(AccessConflict):
            self.service.remove_member(self.owner, "room-a", self.owner.user_id)
        self.assertEqual(self.service.add_member(self.owner, "room-a", self.owner.user_id).role, "owner")

    def test_initialize_hook_is_atomic_and_cannot_claim_existing_room(self):
        with self.db.work() as work:
            self.service.initialize_room(work, SessionRecord(session_id="uncommitted", scenario_id="test_only",
                scenario_version="test-only", rules_version="test-only"), self.owner)
        self.assertNotIn("uncommitted", self.db.data["sessions"])
        with self.assertRaises(RuntimeError):
            with self.db.work() as work:
                self.service.initialize_room(work, self.db.data["sessions"]["room-a"], self.other)
                work.commit()
        self.assertNotIn(("room-a", self.other.user_id), self.db.data["members"])

    def test_inactive_account_cannot_use_retained_membership(self):
        self.db.data["accounts"][self.player.user_id] = self.db.data["accounts"][self.player.user_id].model_copy(update={"active": False})
        with self.assertRaises(AccessDenied):
            self.service.room(self.player, "room-a")


if __name__ == "__main__":
    unittest.main()
