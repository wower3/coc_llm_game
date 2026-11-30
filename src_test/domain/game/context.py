"""Read-only Director context and tool contracts. Scope is server-issued."""

from typing import Annotated, Literal

from pydantic import Field, JsonValue, StringConstraints

from .contracts import Contract, DefinitionID, RecordID, Text, Version


FieldPart = Annotated[str, StringConstraints(pattern=r"^(?:[a-z][a-z0-9_.-]{0,95}|0|[1-9][0-9]{0,8})$")]


class ContextError(RuntimeError):
    pass


class ContextRecordUnavailable(ContextError):
    """Opaque absent/wrong-kind read; no distinction across private scopes."""
    pass


class RoomMaterialUnavailable(ContextRecordUnavailable):
    """A PDF trial material is outside the current reading scope."""


class ContextBudgetExceeded(ContextError):
    pass


class ContextBudget(Contract):
    max_context_chars: int = Field(default=32000, strict=True, ge=6000, le=128000)
    max_source_chars: int = Field(default=10000, strict=True, ge=256, le=64000)
    recent_records: int = Field(default=20, strict=True, ge=1, le=100)
    index_items: int = Field(default=20, strict=True, ge=1, le=100)
    max_tool_chars: int = Field(default=12000, strict=True, ge=1000, le=32000)


class ContextBinding(Contract):
    session_id: RecordID
    turn_id: RecordID
    execution_id: RecordID = Field(repr=False)
    turn_revision: Version
    state_version: Version
    release_id: RecordID
    bundle_hash: RecordID


class DirectorContext(Contract):
    # This object is internal. Only messages are sent to the Director.
    binding: ContextBinding = Field(exclude=True, repr=False)
    data: dict[str, JsonValue]
    messages: tuple[dict[str, str], ...]
    serialized_chars: Version
    event_reference_aliases: dict[str, RecordID] = Field(default_factory=dict, exclude=True, repr=False)


class ScenarioIndexQuery(Contract):
    kind: Literal["scenario_index"] = "scenario_index"
    collection: Literal["sources", "phases", "events", "entities", "excerpts", "constraints"]
    after_id: str = Field(default="", max_length=96)
    limit: int = Field(default=20, strict=True, ge=1, le=50)


class DefinitionQuery(Contract):
    kind: Literal["scenario_definition"] = "scenario_definition"
    definition_id: DefinitionID
    field_path: Annotated[tuple[FieldPart, ...], Field(max_length=6)] = ()
    start: Version = 0
    max_chars: int = Field(default=3000, strict=True, ge=1, le=6000)


class ScenarioOverviewQuery(Contract):
    kind: Literal["scenario_overview"] = "scenario_overview"
    section: Literal["background", "keeper_notes"]
    note_index: Version = 0
    start: Version = 0
    max_chars: int = Field(default=2000, strict=True, ge=1, le=6000)


class ExcerptQuery(Contract):
    kind: Literal["scenario_excerpt"] = "scenario_excerpt"
    excerpt_id: DefinitionID
    start: Version = 0
    max_chars: int = Field(default=2000, strict=True, ge=1, le=6000)
    after_match: int = Field(default=-1, strict=True, ge=-1)


class SourceRangeQuery(Contract):
    kind: Literal["source_range"] = "source_range"
    document_id: DefinitionID
    start: Version = 0
    max_chars: int = Field(default=3000, strict=True, ge=1, le=6000)


class SourceSearchQuery(Contract):
    kind: Literal["source_search"] = "source_search"
    document_id: DefinitionID
    text: Annotated[str, Field(min_length=1, max_length=200)]
    start: Version = 0
    limit: int = Field(default=5, strict=True, ge=1, le=10)


class RuntimeHistoryQuery(Contract):
    kind: Literal["runtime_history"] = "runtime_history"
    after_sequence: Version = 0
    definition_id: DefinitionID | None = None
    category: Literal["observation", "npc_statement", "player_hypothesis", "rule_result", "world_change"] | None = None
    limit: int = Field(default=10, strict=True, ge=1, le=50)


class RuntimeRecordQuery(Contract):
    kind: Literal["runtime_record"] = "runtime_record"
    collection: Literal["occurrence", "check", "character", "world", "npc", "inventory", "knowledge", "confirmation", "gameplay", "opportunity"]
    record_id: RecordID
    field_path: Annotated[tuple[FieldPart, ...], Field(max_length=6)] = ()
    start: Version = 0
    max_chars: int = Field(default=3000, strict=True, ge=1, le=6000)


class ModelRuntimeRecordQuery(RuntimeRecordQuery):
    collection: Literal["occurrence", "check", "world", "npc", "inventory", "knowledge", "confirmation", "gameplay", "opportunity"]


class InvestigatorValueQuery(Contract):
    kind: Literal["runtime_record"] = "runtime_record"
    collection: Literal["investigator_value"]
    field_kind: Literal["skill", "attribute"]
    key: DefinitionID
    minimum: Annotated[int, Field(strict=True, ge=0, description="核对最低门槛时填写，只返回是否达标。")] | None = None


class RuntimeKnowledgeQuery(Contract):
    kind: Literal["runtime_knowledge"] = "runtime_knowledge"
    # GM-only read; None binds to the active character, never another room.
    character_id: RecordID | None = None
    after_id: str = Field(default="", max_length=128)
    limit: int = Field(default=6, strict=True, ge=1, le=20)


QUERY_TYPES = (ScenarioIndexQuery, DefinitionQuery, ScenarioOverviewQuery, ExcerptQuery, SourceRangeQuery,
               SourceSearchQuery, RuntimeHistoryQuery, RuntimeRecordQuery, RuntimeKnowledgeQuery)


class ContextQueryResult(Contract):
    kind: Text
    scope: dict[str, JsonValue]
    data: dict[str, JsonValue]
    serialized_chars: Version
