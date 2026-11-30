from copy import deepcopy
import unittest

from pydantic import ValidationError

from src_test.domain.game.access import AccessDenied
from src_test.domain.game.room_state import CharacterRuntime, ItemHolder, ItemState, NPCState, StateInvariantError, StateNotFound, Vitals, WorldState
from src_test.domain.game.storage import RollbackOnlyError, VersionConflict
from src_test.service.room_state_service import RoomStateService
from src_test.service.session_service import SessionService
from tests.fakes_runtime import MemoryDatabase
from tests.room_state_fixtures import baseline, seed_rooms


class RoomStateServiceTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        self.service = RoomStateService(self.db.work)
        with self.db.work() as work:
            self.owner, self.player, self.other = seed_rooms(work)
            work.commit()

    def editor(self, work, room="room-a", version=1):
        return self.service.for_turn(work, self.player, room, "character-shared", expected_state_version=version)

    def test_initialization_groups_writes_and_advances_room_once(self):
        with self.db.work() as work:
            self.assertEqual(work.sessions.get("room-a").state_version, 1)
            editor = self.editor(work)
            self.assertEqual(editor.character("character-shared").version, 0)
            self.assertEqual(editor.npc("npc-shared").version, 0)

    def test_character_changes_do_not_mutate_baseline_source_or_other_room(self):
        original = baseline()
        with self.db.work() as work:
            editor = self.editor(work)
            state = editor.character("character-shared").value
            sheet = state.current.sheet.model_copy(deep=True)
            sheet.attributes["strength"] = 60
            sheet = sheet.model_copy(update={"vitals": Vitals(hit_points=9, magic_points=8, sanity=45, luck=35)})
            editor.update_character("character-shared", CharacterRuntime(sheet=sheet, location_id="loc_b"), expected_version=0)
            work.commit()
        with self.db.work() as work:
            current = self.editor(work, version=2).character("character-shared").value
            other = self.editor(work, room="room-b").character("character-shared").value
            self.assertEqual(current.baseline, original)
            self.assertEqual(other.baseline, original)
            self.assertEqual(other.current.sheet.vitals.sanity, 50)
            self.assertEqual(current.current.sheet.vitals.sanity, 45)
        self.assertEqual(original.sheet.attributes["strength"], 55)

    def test_world_npc_and_inventory_are_scoped_by_room_even_with_same_ids(self):
        with self.db.work() as work:
            editor = self.editor(work)
            editor.put_world(WorldState(location_ids=("loc_a", "loc_b"), elapsed_minutes=3,
                                        variables={"weather": "rain"}), expected_version=0)
            editor.put_npc("npc-shared", NPCState(name="测试人物", location_id="loc_b"), expected_version=0)
            editor.transfer_item("item-shared", ItemHolder(kind="location", id="loc_a"),
                ItemHolder(kind="character", id="character-shared"), expected_version=0)
            self.assertEqual(editor.state_version, 2)
            work.commit()
        with self.db.work() as work:
            other = self.editor(work, room="room-b")
            self.assertEqual(other.world().value.elapsed_minutes, 0)
            self.assertEqual(other.npc("npc-shared").value.location_id, "loc_a")
            self.assertEqual(other.item("item-shared").value.holder.kind, "location")

    def test_reads_do_not_advance_state_version(self):
        before = deepcopy(self.db.data)
        self.service.character_view(self.player, "room-a", "character-shared")
        with self.db.work() as work:
            self.editor(work).world()
            work.commit()
        self.assertEqual(self.db.data, before)

    def test_stale_room_version_refused_and_transaction_poisoned(self):
        with self.db.work() as work:
            with self.assertRaises(VersionConflict):
                self.editor(work, version=0)
            with self.assertRaises(RollbackOnlyError):
                work.commit()

    def test_stale_record_after_other_changes_rolls_back_whole_transaction(self):
        before = deepcopy(self.db.data)
        with self.db.work() as work:
            editor = self.editor(work)
            editor.put_world(WorldState(location_ids=("loc_a", "loc_b"), elapsed_minutes=5), expected_version=0)
            with self.assertRaises(VersionConflict):
                editor.put_npc("npc-shared", NPCState(name="修改不应提交"), expected_version=99)
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        self.assertEqual(self.db.data, before)

    def test_unknown_location_prevents_partial_commit(self):
        with self.db.work() as work:
            editor = self.editor(work)
            with self.assertRaises(StateInvariantError):
                editor.put_npc("new-npc", NPCState(name="测试", location_id="not_in_room"))
            with self.assertRaises(RollbackOnlyError):
                work.commit()

    def test_missing_character_or_npc_holder_is_rejected(self):
        for kind in ("character", "npc"):
            with self.subTest(kind=kind), self.db.work() as work:
                with self.assertRaises(StateNotFound):
                    self.editor(work).put_item("missing-target", ItemState(name="测试", quantity=1,
                        holder=ItemHolder(kind=kind, id="not-in-room")))
                with self.assertRaises(RollbackOnlyError):
                    work.commit()

    def test_transfer_checks_expected_holder_and_preserves_quantity(self):
        with self.db.work() as work:
            updated = self.editor(work).transfer_item("item-shared", ItemHolder(kind="location", id="loc_a"),
                ItemHolder(kind="npc", id="npc-shared"), expected_version=0)
            self.assertEqual(updated.value.quantity, 2)
            work.commit()
        before = deepcopy(self.db.data)
        with self.db.work() as work:
            with self.assertRaises(StateInvariantError):
                self.editor(work, version=2).transfer_item("item-shared", ItemHolder(kind="location", id="loc_a"),
                    ItemHolder(kind="character", id="character-shared"), expected_version=1)
        self.assertEqual(self.db.data, before)

    def test_initialization_cannot_reset_existing_character_or_baseline(self):
        before = deepcopy(self.db.data)
        with self.db.work() as work:
            editor = self.service.for_initialization(work, self.owner, "room-a", expected_state_version=1)
            with self.assertRaises(StateInvariantError):
                editor.add_character("character-shared", baseline().model_copy(update={"source_revision": "other"}))
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        self.assertEqual(self.db.data, before)

    def test_character_requires_same_room_control_slot(self):
        with self.db.work() as work, self.assertRaises(StateInvariantError):
            self.editor(work).add_character("foreign-slot", baseline())

    def test_revoked_members_and_wrong_actors_cannot_open_editor_or_view(self):
        for actor in (self.other, self.owner):
            with self.subTest(actor=actor.user_id):
                with self.assertRaises(AccessDenied):
                    self.service.character_view(actor, "room-a", "character-shared")
                with self.db.work() as work, self.assertRaises(AccessDenied):
                    self.service.for_turn(work, actor, "room-a", "character-shared", expected_state_version=1)
        SessionService(self.db.work).remove_member(self.owner, "room-a", self.player.user_id)
        with self.assertRaises(AccessDenied):
            self.service.character_view(self.player, "room-a", "character-shared")

    def test_player_projection_excludes_baseline_notes_and_other_world_state(self):
        with self.db.work() as work:
            editor = self.editor(work)
            current = editor.character("character-shared").value.current
            editor.update_character("character-shared", current.model_copy(update={"keeper_notes": ("test-private",),
                                    "location_id": "loc_b", "conditions": ("test-hidden-condition",)}),
                                    expected_version=0)
            work.commit()
        view = self.service.character_view(self.player, "room-a", "character-shared").model_dump_json()
        for value in ("baseline", "source_id", "source_revision", "keeper_notes", "test-private", "npc-shared",
                      "location_id", "conditions", "test-hidden-condition"):
            self.assertNotIn(value, view)

    def test_returned_values_are_detached_from_persisted_state(self):
        view = self.service.character_view(self.player, "room-a", "character-shared")
        view.sheet.attributes["strength"] = 999
        self.assertEqual(self.service.character_view(self.player, "room-a", "character-shared").sheet.attributes["strength"], 55)

    def test_registered_locations_and_time_cannot_be_silently_erased(self):
        with self.db.work() as work, self.assertRaises(StateInvariantError):
            self.editor(work).put_world(WorldState(location_ids=("loc_a",)), expected_version=0)
        with self.db.work() as work:
            self.editor(work).put_world(WorldState(location_ids=("loc_a", "loc_b"), elapsed_minutes=5), expected_version=0)
            work.commit()
        with self.db.work() as work, self.assertRaises(StateInvariantError):
            self.editor(work, version=2).put_world(WorldState(location_ids=("loc_a", "loc_b"), elapsed_minutes=4), expected_version=1)

    def test_invalid_numeric_values_and_injected_model_copy_are_revalidated(self):
        for value in (-1, True, "45"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                Vitals(hit_points=10, magic_points=8, sanity=value, luck=35)
        with self.db.work() as work:
            editor = self.editor(work)
            bad = editor.npc("npc-shared").value.model_copy(update={"name": ""})
            with self.assertRaises(ValidationError):
                editor.put_npc("npc-shared", bad, expected_version=0)
            with self.assertRaises(RollbackOnlyError):
                work.commit()


if __name__ == "__main__":
    unittest.main()
