"""Run-memory fixtures using the real approved local slice, never new approval."""

from pathlib import Path
from uuid import uuid4

from src_test.domain.game.access import Account, CharacterControl, Member, Principal
from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.memory import OccurrenceInput, ProgressRevisionInput
from src_test.domain.game.storage import SessionRecord
from src_test.domain.scenario.releases import ConfirmedScenario, ScenarioRelease, SessionBinding
from src_test.service.memory_service import MemoryService
from src_test.service.room_state_service import RoomStateService
from src_test.service.session_service import SessionService
from src_test.service.turn_service import TurnService
from tests.room_state_fixtures import baseline


def approved_slice():
    path = Path(__file__).resolve().parents[1] / "scenarios/confirmed/cemetery_guardian_slice/0.1.0-draft.2/bundle.json"
    return ConfirmedScenario.model_validate_json(path.read_text(encoding="utf-8"))


def initial_progress():
    package = approved_slice().definition
    return ProgressRevisionInput(revision_id="initial-progress", phase_id="phase_cemetery_visit",
        rationale="测试中由受信主持显式选择已确认局部切片，不推断完整模组阶段。",
        evidence=({"kind": "source_excerpt", "id": package.phases[0].source_refs[0]},))


def seed_memory_rooms(work, *, prefix="", initialize=True, bundle=None, initial_revision=None):
    owner, player, other = (Principal(user_id=prefix + name) for name in ("owner", "player", "other"))
    for actor in (owner, player, other):
        work.accounts.add(Account(user_id=actor.user_id, login=actor.user_id, password_hash="test-only"))
    bundle = bundle or approved_slice()
    release = ScenarioRelease(release_id="release-" + uuid4().hex, imported_by_user_id=owner.user_id,
        published_at=work.releases.now(), bundle_hash=bundle.bundle_hash, bundle=bundle)
    work.releases.add(release)
    for suffix in ("room-a", "room-b"):
        session = SessionRecord(session_id=prefix + suffix, scenario_id=bundle.definition.scenario_id,
            scenario_version=bundle.definition.version, rules_version="coc7-basic-1")
        SessionService.initialize_room(work, session, owner)
        work.session_bindings.add(SessionBinding(session_id=session.session_id, owner_user_id=owner.user_id,
            request_id=prefix + suffix, request_hash="0" * 64, release_id=release.release_id,
            bundle_hash=bundle.bundle_hash, scenario_id=session.scenario_id,
            scenario_version=session.scenario_version, rules_version=session.rules_version))
        for actor in (player, other):
            # Use existing owner-authorized workflow within this transaction's ports.
            work.members.save(Member(session_id=session.session_id, user_id=actor.user_id, role="player"))
        for char, actor in (("actor-a", player), ("actor-b", other)):
            work.controls.add(CharacterControl(session_id=session.session_id, character_id=char,
                controller_user_id=actor.user_id))
        editor = RoomStateService.for_initialization(work, owner, session.session_id, expected_state_version=0)
        for char in ("actor-a", "actor-b"):
            editor.add_character(char, baseline())
        if initialize:
            MemoryService.for_initialization(work, owner, session.session_id, editor).revise_progress(initial_revision or initial_progress())
    return owner, player, other


def start_turn(factory, player, room="room-a"):
    with factory() as work:
        version = work.sessions.get(room).state_version
    turns = TurnService(factory)
    view = turns.submit(player, room, "actor-a", PlayerCommand(command_id="memory-" + uuid4().hex,
        expected_state_version=version, message="向守墓人询问昨夜的见闻"))
    return turns.start(room, view.turn_id, expected_revision=0)


def statement(event_id="occurrence-1", *, category="npc_statement", definition_id="event_open_conversation"):
    return OccurrenceInput(event_id=event_id, category=category,
        description="守墓人说他见到模糊影子，并把它解释成鬼魂；后半句是他的判断。测试私密主持注记。",
        definition_id=definition_id,
        evidence=({"kind": "source_excerpt", "id": approved_slice().definition.events[0].source_refs[0]},))
