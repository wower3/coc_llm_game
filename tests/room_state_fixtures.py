"""Generic storage fixtures; no scenario route or semantic evaluation."""

from src_test.domain.game.access import Account, CharacterControl, Member, Principal
from src_test.domain.game.room_state import CharacterBaseline, CharacterSheet, ItemHolder, ItemState, NPCState, Vitals, WorldState
from src_test.domain.game.storage import SessionRecord
from src_test.service.room_state_service import RoomStateService
from src_test.service.session_service import SessionService


def baseline():
    return CharacterBaseline(source_id="source-card", source_revision="test-v1",
        sheet=CharacterSheet(name="测试调查员", attributes={"strength": 55}, skills={"skill_001": 40},
            vitals=Vitals(hit_points=10, magic_points=8, sanity=50, luck=35)))


def seed_rooms(work, *, initial_baseline=None, id_prefix=""):
    owner, player, other = (Principal(user_id=id_prefix + value) for value in ("owner-user", "player-user", "other-user"))
    for actor in (owner, player, other):
        work.accounts.add(Account(user_id=actor.user_id, login=actor.user_id, password_hash="test-only-unused"))
    for room in (id_prefix + "room-a", id_prefix + "room-b"):
        SessionService.initialize_room(work, SessionRecord(session_id=room, scenario_id="state_test",
            scenario_version="test-only", rules_version="test-only"), owner)
        work.members.save(Member(session_id=room, user_id=player.user_id, role="player"))
        work.controls.add(CharacterControl(session_id=room, character_id="character-shared",
                                            controller_user_id=player.user_id))
        editor = RoomStateService.for_initialization(work, owner, room, expected_state_version=0)
        editor.put_world(WorldState(location_ids=("loc_a", "loc_b")))
        editor.add_character("character-shared", baseline() if initial_baseline is None else initial_baseline, location_id="loc_a")
        editor.put_npc("npc-shared", NPCState(name="测试人物", definition_id="npc_definition", location_id="loc_a",
                                            keeper_notes=("test-only-private-note",)))
        editor.put_item("item-shared", ItemState(name="测试物品", quantity=2,
            holder=ItemHolder(kind="location", id="loc_a")))
    return owner, player, other
