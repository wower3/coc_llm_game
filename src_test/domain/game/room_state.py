"""Room-local snapshots and state. These do not define narrative routes or CoC rules."""

from typing import Annotated, Generic, Literal, TypeVar

from pydantic import Field, JsonValue, model_validator

from .contracts import Contract, DefinitionID, RecordID, Text, Version


Amount = Annotated[int, Field(strict=True, ge=0)]


class Vitals(Contract):
    hit_points: Amount
    magic_points: Amount
    sanity: Amount
    luck: Amount


class CharacterSheet(Contract):
    name: Text
    attributes: dict[DefinitionID, Amount]
    skills: dict[DefinitionID, Amount]
    vitals: Vitals


class CharacterBaseline(Contract):
    source_id: RecordID
    source_revision: RecordID
    sheet: CharacterSheet


class CharacterRuntime(Contract):
    sheet: CharacterSheet
    location_id: DefinitionID | None = None
    conditions: tuple[Text, ...] = ()
    keeper_notes: tuple[Text, ...] = ()


class CharacterState(Contract):
    baseline: CharacterBaseline
    current: CharacterRuntime


class WorldState(Contract):
    location_ids: tuple[DefinitionID, ...]
    elapsed_minutes: Amount = 0
    variables: dict[DefinitionID, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def unique_locations(self):
        if len(set(self.location_ids)) != len(self.location_ids):
            raise ValueError("world locations must be unique")
        return self


class NPCState(Contract):
    definition_id: DefinitionID | None = None
    name: Text
    location_id: DefinitionID | None = None
    conditions: tuple[Text, ...] = ()
    keeper_notes: tuple[Text, ...] = ()
    variables: dict[DefinitionID, JsonValue] = Field(default_factory=dict)


class ItemHolder(Contract):
    kind: Literal["character", "npc", "location"]
    id: RecordID


class ItemState(Contract):
    definition_id: DefinitionID | None = None
    name: Text
    quantity: Amount
    holder: ItemHolder
    keeper_notes: tuple[Text, ...] = ()


T = TypeVar("T")


class StoredState(Contract, Generic[T]):
    version: Version
    value: T


class CharacterView(Contract):
    session_id: RecordID
    state_version: Version
    character_id: RecordID
    record_version: Version
    sheet: CharacterSheet


class StateNotFound(RuntimeError):
    pass


class StateInvariantError(RuntimeError):
    pass
