from src_test.domain.game.checks import RULES_VERSION
from src_test.domain.game.room_state import CharacterBaseline, CharacterSheet, Vitals, WorldState
from src_test.service.room_state_service import RoomStateService
from tests.turn_fixtures import seed_turn_rooms


def seed_check_rooms(work, *, prefix="", sanity=50):
    owner, player, other = seed_turn_rooms(work, prefix=prefix, rules_version=RULES_VERSION)
    for room in (prefix + "room-a", prefix + "room-b"):
        editor = RoomStateService.for_initialization(work, owner, room, expected_state_version=0)
        editor.put_world(WorldState(location_ids=("loc_a",)))
        for char in ("actor-a", "actor-b"):
            editor.add_character(char, CharacterBaseline(source_id="test-card", source_revision="test-1",
                sheet=CharacterSheet(name="测试调查员", attributes={"strength": 59, "intelligence": 60},
                    skills={"skill_001": 49}, vitals=Vitals(hit_points=10, magic_points=8, sanity=sanity, luck=50))),
                location_id="loc_a")
    return owner, player, other


class SequenceRandom:
    def __init__(self, *values):
        self.values = iter(values)
        self.calls = 0

    def __call__(self, maximum):
        self.calls += 1
        value = next(self.values)
        if not 0 <= value < maximum:
            raise AssertionError("invalid test RNG input")
        return value
