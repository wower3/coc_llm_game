"""Trusted opening snapshots, separate from player commands and narrative routing."""

import json
from typing import Annotated, Literal

from pydantic import Field, model_validator, model_serializer
from .capabilities import GameplayOpening

from .contracts import Contract, DefinitionID, RecordID, Version
from .room_state import CharacterSheet, ItemState, NPCState, WorldState
from src_test.domain.scenario.preparation import Digest, digest


Sources = Annotated[tuple[DefinitionID, ...], Field(min_length=1, max_length=16)]


class OpeningCharacter(Contract):
    character_id: RecordID
    controller_user_id: RecordID
    source_id: RecordID
    sheet: CharacterSheet
    location_id: DefinitionID | None = None


class OpeningNPC(Contract):
    instance_id: RecordID
    value: NPCState
    source_refs: Sources


class OpeningItem(Contract):
    instance_id: RecordID
    value: ItemState
    source_refs: Sources


class OpeningSpec(Contract):
    schema_version: Literal["opening-spec-1", "opening-spec-scene-1"] = "opening-spec-1"
    title: str = Field(min_length=1, max_length=160)
    scenario_id: DefinitionID
    scenario_version: RecordID
    bundle_hash: Digest
    phase_id: DefinitionID | None = None
    rationale: str = Field(min_length=1, max_length=4000)
    source_refs: Sources
    world: WorldState
    characters: Annotated[tuple[OpeningCharacter, ...], Field(min_length=1, max_length=8)]
    npcs: Annotated[tuple[OpeningNPC, ...], Field(max_length=50)] = ()
    items: Annotated[tuple[OpeningItem, ...], Field(max_length=100)] = ()
    gameplay: GameplayOpening | None = None

    @model_serializer(mode='wrap')
    def stable_legacy_shape(self, handler):
        value=handler(self)
        if self.gameplay is None:value.pop('gameplay',None)
        if self.phase_id is None:value.pop('phase_id',None)
        return value

    @model_validator(mode="after")
    def bounded_snapshot(self):
        if (self.schema_version == "opening-spec-1") != (self.phase_id is not None):
            raise ValueError("opening schema and phase field disagree")
        if self.world.elapsed_minutes != 0:
            raise ValueError("a fresh opening has no elapsed gameplay")
        for values, key in ((self.characters, "character_id"), (self.npcs, "instance_id"), (self.items, "instance_id")):
            if len({getattr(value, key) for value in values}) != len(values):
                raise ValueError("duplicate opening identity")
        serialized = json.dumps(self.model_dump(mode="json"), ensure_ascii=False, allow_nan=False)
        if len(serialized.encode("utf-8")) > 200000:
            raise ValueError("opening snapshot is too large")
        return self


class OpeningPlan(Contract):
    schema_version: Literal["opening-plan-1"] = "opening-plan-1"
    plan_id: RecordID
    session_id: RecordID
    owner_user_id: RecordID
    release_id: RecordID
    created_at: Version
    spec: OpeningSpec = Field(repr=False)

    @property
    def content_hash(self):
        return digest(self.model_dump(mode="json"))


class InitializeOpeningRequest(Contract):
    request_id: RecordID
    plan_id: RecordID
    confirmed_plan_hash: Digest
    expected_state_version: Version


class OpeningStatus(Contract):
    session_id: RecordID
    initialized: bool
    current_state_version: Version
    initial_state_version: Version | None = None


class OpeningResult(OpeningStatus):
    request_id: RecordID
    plan_id: RecordID
    confirmed_plan_hash: Digest


class OpeningReceipt(Contract):
    schema_version: Literal["opening-receipt-1"] = "opening-receipt-1"
    session_id: RecordID
    request: InitializeOpeningRequest
    revision_id: RecordID
    initial_state_version: Literal[1] = 1


class OpeningConflict(RuntimeError):
    pass
