"""Typed run memory. Statements and hypotheses retain their epistemic category.

These contracts do not establish whether a narrative consequence is justified.
Only trusted, reviewed settlement may use the internal writer.
"""

from typing import Annotated, Literal, Protocol

from pydantic import Field, model_validator

from .checks import CheckUnitOfWork
from .contracts import Contract, DefinitionID, Evidence, EvidenceReference, RecordID, Text, Version
from src_test.domain.scenario.releases import Releases, SessionBindings


Category = Literal["observation", "npc_statement", "player_hypothesis", "rule_result", "world_change"]
KnowledgeCategory = Category | Literal["mixed", "context_reply"]


class MemoryConflict(RuntimeError):
    pass


class OccurrenceInput(Contract):
    event_id: RecordID
    category: Category
    description: Text
    entity_ids: tuple[DefinitionID, ...] = ()
    definition_id: DefinitionID | None = None
    evidence: tuple[EvidenceReference, ...]

    @model_validator(mode="after")
    def unique_references(self):
        if not self.evidence and self.category != "observation":
            raise ValueError("only a turn observation may stand alone")
        if len(self.entity_ids) != len(set(self.entity_ids)):
            raise ValueError("duplicate entity reference")
        if len(self.evidence) != len({(r.kind, r.id) for r in self.evidence}):
            raise ValueError("duplicate evidence reference")
        return self


class Occurrence(Contract):
    session_id: RecordID
    turn_id: RecordID
    state_version: Version
    sequence: Version
    value: OccurrenceInput


class ProgressRevisionInput(Contract):
    revision_id: RecordID
    phase_id: DefinitionID
    rationale: Text
    evidence: Evidence
    open_questions: tuple[Text, ...] = ()


class ProgressState(Contract):
    schema_version: Literal["run-memory-1"] = "run-memory-1"
    confirmed_phase_id: DefinitionID
    entered_phase_ids: Annotated[tuple[DefinitionID, ...], Field(min_length=1)]
    confirmed_event_definition_ids: tuple[DefinitionID, ...] = ()
    open_questions: tuple[Text, ...] = ()
    last_revision_event_id: RecordID


class SceneMemoryState(Contract):
    schema_version: Literal["scene-memory-1"] = "scene-memory-1"
    confirmed_event_definition_ids: tuple[DefinitionID, ...] = ()
    open_questions: tuple[Text, ...] = ()


class SceneOpeningInput(Contract):
    revision_id: RecordID
    rationale: Text
    evidence: Evidence


class KnowledgeInput(Contract):
    knowledge_id: RecordID
    source_event_id: RecordID
    # Explicit reviewed disclosure, never a default copy of GM event text.
    disclosed_text: Text
    character_ids: Annotated[tuple[RecordID, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def unique_audience(self):
        if len(self.character_ids) != len(set(self.character_ids)):
            raise ValueError("duplicate knowledge audience")
        return self


class KnowledgeGrant(Contract):
    schema_version: Literal["run-memory-1"] = "run-memory-1"
    session_id: RecordID
    turn_id: RecordID
    state_version: Version
    category: Category
    value: KnowledgeInput


class KnownInformation(Contract):
    knowledge_id: RecordID
    category: Category
    text: Text
    source_event_id: RecordID


class KnowledgeSource(Contract):
    source_event_id: RecordID
    category: Category


class DisclosureKnowledgeInput(Contract):
    knowledge_id: RecordID
    disclosed_text: Text
    character_ids: tuple[RecordID, ...]
    sources: tuple[KnowledgeSource, ...]
    context_basis: Literal["current_turn"] | None = None


class DisclosureKnowledge(Contract):
    """Rebuilt from an approved receipt, never another writable fact record."""
    schema_version: Literal["disclosure-knowledge-1"] = "disclosure-knowledge-1"
    session_id: RecordID
    turn_id: RecordID
    state_version: Version
    receipt_id: RecordID
    proposal_hash: RecordID
    disclosure_index: Version
    sequence: Version
    category: KnowledgeCategory
    value: DisclosureKnowledgeInput
    availability: Literal["approved_not_delivery_log"] = "approved_not_delivery_log"


class DisclosedInformation(Contract):
    knowledge_id: RecordID
    category: KnowledgeCategory
    text: Text
    source_event_ids: tuple[RecordID, ...]
    source_categories: tuple[KnowledgeSource, ...]
    context_basis: Literal["current_turn"] | None = None
    basis: Literal["approved_disclosure"] = "approved_disclosure"
    availability: Literal["approved_not_delivery_log"] = "approved_not_delivery_log"


class KnowledgePage(Contract):
    session_id: RecordID
    character_id: RecordID
    state_version: Version
    items: tuple[KnownInformation | DisclosedInformation, ...]
    # Cursor is derived from the last VISIBLE grant, never another PC's grant.
    next_cursor: RecordID | None = None


class MemoryUnitOfWork(CheckUnitOfWork, Protocol):
    releases: Releases
    session_bindings: SessionBindings
