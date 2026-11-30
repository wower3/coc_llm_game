"""Typed room state for trusted initialization and future reviewed settlement.

Editors are server-internal, never directly exposed to players or Agent tools.
They validate storage integrity, not whether a narrative consequence is justified.
"""

from functools import wraps
from typing import Callable

from src_test.domain.game.access import AccessUnitOfWork, Principal
from src_test.domain.game.encounter_rules import EncounterState
from src_test.domain.game.room_state import (
    CharacterBaseline, CharacterRuntime, CharacterState, CharacterView, ItemHolder,
    ItemState, NPCState, StateInvariantError, StateNotFound, StoredState, WorldState,
)
from src_test.domain.game.storage import VersionConflict
from .session_service import SessionService


def atomic_operation(method):
    @wraps(method)
    def checked(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except Exception:
            self._work.mark_rollback_only()
            raise
    return checked


class RoomStateEditor:
    def __init__(self, work: AccessUnitOfWork, session_id: str, state_version: int):
        self._work = work
        self.session_id = session_id
        self.state_version = state_version
        self._changed = False

    def is_bound_to(self, work, session_id):
        return self._work is work and self.session_id == session_id

    @atomic_operation
    def touch(self):
        if not self._changed:
            self.state_version = self._work.sessions.advance_version(self.session_id, self.state_version)
            self._changed = True
        return self.state_version

    def _read(self, namespace, entity_id, model):
        record = self._work.states.get(self.session_id, namespace, entity_id, for_update=True)
        if record is None:
            raise StateNotFound("room state is not initialized")
        return StoredState[model](version=record.version, value=model.model_validate(record.payload))

    def character(self, character_id: str) -> StoredState[CharacterState]:
        return self._read("character", character_id, CharacterState)

    def world(self) -> StoredState[WorldState]:
        return self._read("world", "current", WorldState)

    def npc(self, instance_id: str) -> StoredState[NPCState]:
        return self._read("npc", instance_id, NPCState)

    def item(self, instance_id: str) -> StoredState[ItemState]:
        return self._read("inventory", instance_id, ItemState)

    def gameplay(self):
        from src_test.domain.game.capabilities import GameplayState
        return self._read('gameplay','current',GameplayState)

    def encounter(self):
        record = self._work.states.get(self.session_id, "gameplay", "encounter", for_update=True)
        if record is None:
            return None
        return StoredState[EncounterState](version=record.version, value=EncounterState.model_validate(record.payload))

    @atomic_operation
    def put_encounter(self, value: EncounterState, *, expected_version=None):
        return self._save("gameplay", "encounter", value, expected_version)

    @atomic_operation
    def put_reward(self, key, value):
        return self._save("gameplay", key, value, None)

    @atomic_operation
    def put_gameplay(self,value,*,expected_version=None):
        from src_test.domain.game.capabilities import GameplayState
        value=GameplayState.model_validate(value.model_dump(mode='json'))
        if expected_version is not None:
            old=self.gameplay().value
            identities=lambda state:tuple((a.id,a.holder,a.currency) for a in state.accounts)
            if (value.clock != old.clock or value.opportunities != old.opportunities
                    or value.encounter != old.encounter or value.rewards != old.rewards
                    or identities(value) != identities(old)):
                raise StateInvariantError('opening capability definitions are immutable')
        for account in value.accounts:self._holder(account.holder)
        return self._save('gameplay','current',value,expected_version)

    def _location(self, location_id):
        if location_id is not None and location_id not in self.world().value.location_ids:
            raise StateInvariantError("location is not registered in this room")

    def _holder(self, holder: ItemHolder):
        if holder.kind == "location":
            self._location(holder.id)
        elif holder.kind == "character":
            self.character(holder.id)
        else:
            self.npc(holder.id)

    def _save(self, namespace, entity_id, value, expected_version):
        # Revalidate even models constructed internally via model_copy/model_construct.
        payload = type(value).model_validate(value.model_dump(mode="json")).model_dump(mode="json")
        existing = self._work.states.get(self.session_id, namespace, entity_id, for_update=True)
        if expected_version is None:
            if existing is not None:
                raise StateInvariantError("state already initialized; cannot reset it")
        elif type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected record version must be a nonnegative integer")
        elif existing is None or existing.version != expected_version:
            raise VersionConflict("record version changed")
        self.touch()
        record = self._work.states.put(self.session_id, namespace, entity_id, payload,
                                      expected_version=expected_version)
        return StoredState[type(value)](version=record.version, value=type(value).model_validate(record.payload))

    @atomic_operation
    def put_world(self, value: WorldState, *, expected_version=None) -> StoredState[WorldState]:
        if expected_version is not None:
            current = self.world().value
            if not set(current.location_ids) <= set(value.location_ids):
                raise StateInvariantError("registered locations cannot be removed while referenced")
            if value.elapsed_minutes < current.elapsed_minutes:
                raise StateInvariantError("elapsed world time cannot run backwards")
        return self._save("world", "current", value, expected_version)

    @atomic_operation
    def add_character(self, character_id: str, baseline: CharacterBaseline, *, location_id=None):
        if self._work.controls.get(self.session_id, character_id) is None:
            raise StateInvariantError("character slot is not registered in this room")
        self._location(location_id)
        # The stored baseline and current sheet are independent copies.
        baseline = CharacterBaseline.model_validate(baseline.model_dump(mode="json"))
        value = CharacterState(baseline=baseline,
            current=CharacterRuntime(sheet=baseline.sheet.model_copy(deep=True), location_id=location_id))
        return self._save("character", character_id, value, None)

    @atomic_operation
    def update_character(self, character_id: str, value: CharacterRuntime, *, expected_version: int):
        existing = self.character(character_id).value
        self._location(value.location_id)
        return self._save("character", character_id,
                          CharacterState(baseline=existing.baseline, current=value), expected_version)

    @atomic_operation
    def put_npc(self, instance_id: str, value: NPCState, *, expected_version=None):
        self._location(value.location_id)
        return self._save("npc", instance_id, value, expected_version)

    @atomic_operation
    def put_item(self, instance_id: str, value: ItemState, *, expected_version=None):
        self._holder(value.holder)
        return self._save("inventory", instance_id, value, expected_version)

    @atomic_operation
    def transfer_item(self, instance_id: str, expected_holder: ItemHolder, destination: ItemHolder,
                      *, expected_version: int):
        existing = self.item(instance_id).value
        if existing.holder != expected_holder:
            raise StateInvariantError("item is no longer held by the expected holder")
        self._holder(destination)
        return self._save("inventory", instance_id, existing.model_copy(update={"holder": destination}), expected_version)


class RoomStateService:
    def __init__(self, work_factory: Callable[[], AccessUnitOfWork]):
        self.work_factory = work_factory

    @staticmethod
    def _editor(work, session_id, expected_state_version):
        current = work.sessions.lock(session_id)
        if type(expected_state_version) is not int or expected_state_version < 0:
            raise ValueError("expected room version must be a nonnegative integer")
        if current.state_version != expected_state_version:
            raise VersionConflict("room version changed")
        return RoomStateEditor(work, session_id, current.state_version)

    @classmethod
    def for_initialization(cls, work, owner: Principal, session_id: str, *, expected_state_version: int):
        """Trusted prepared snapshots only; no arbitrary card-id import endpoint."""
        try:
            SessionService.require_member(work, owner, session_id, owner_only=True)
            return cls._editor(work, session_id, expected_state_version)
        except Exception:
            work.mark_rollback_only()
            raise

    @classmethod
    def for_turn(cls, work, actor: Principal, session_id: str, character_id: str,
                 *, expected_state_version: int):
        """Internal data capabilities. B-007/B-008 must validate rules and proposals."""
        try:
            SessionService.require_actor(work, actor, session_id, character_id)
            return cls._editor(work, session_id, expected_state_version)
        except Exception:
            work.mark_rollback_only()
            raise

    def character_view(self, actor: Principal, session_id: str, character_id: str) -> CharacterView:
        with self.work_factory() as work:
            SessionService.require_actor(work, actor, session_id, character_id)
            current = work.sessions.lock(session_id)
            record = RoomStateEditor(work, session_id, current.state_version).character(character_id)
            value = record.value.current
            # Location and conditions also await knowledge/disclosure projection.
            return CharacterView(session_id=session_id, state_version=current.state_version,
                character_id=character_id, record_version=record.version,
                sheet=value.sheet.model_copy(deep=True))
