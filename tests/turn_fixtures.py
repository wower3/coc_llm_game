"""Protocol-only rooms, independent of unconfirmed scenario content."""

from src_test.domain.game.access import Account, CharacterControl, Member, Principal
from src_test.domain.game.storage import SessionRecord
from src_test.service.session_service import SessionService


def seed_turn_rooms(work, *, prefix="", rules_version="test-only"):
    owner, player, other = (Principal(user_id=prefix + name) for name in ("owner-user", "player-user", "other-user"))
    for user in (owner, player, other):
        work.accounts.add(Account(user_id=user.user_id, login=user.user_id, password_hash="test-only"))
    for room in (prefix + "room-a", prefix + "room-b"):
        SessionService.initialize_room(work, SessionRecord(session_id=room, scenario_id="turn_test",
            scenario_version="test-only", rules_version=rules_version), owner)
        for user, character in ((player, "actor-a"), (other, "actor-b")):
            work.members.save(Member(session_id=room, user_id=user.user_id, role="player"))
            work.controls.add(CharacterControl(session_id=room, character_id=character, controller_user_id=user.user_id))
    return owner, player, other
