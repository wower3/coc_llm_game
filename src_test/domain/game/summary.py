"""Derived memory recipes; no contract here grants narrative authority."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from .context import ContextError
from .contracts import Contract, RecordID, Version
from .memory import KnowledgeCategory


Hash = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class SummaryConflict(ContextError):
    pass


class SummaryLimits(Contract):
    max_saved: int = Field(default=200, strict=True, ge=1, le=1000)
    max_scan_records: int = Field(default=4000, strict=True, ge=1, le=20000)
    max_summary_chars: int = Field(default=6000, strict=True, ge=256, le=12000)
    max_tool_chars: int = Field(default=12000, strict=True, ge=1000, le=32000)
    initial_summaries: int = Field(default=2, strict=True, ge=0, le=6)


class SummaryReference(Contract):
    kind: Literal["occurrence", "knowledge"]
    id: RecordID
    content_hash: Hash


class SummarySource(Contract):
    reference: SummaryReference
    source_event_id: RecordID | None = None
    source_event_ids: tuple[RecordID, ...] = ()
    sequence: Version
    category: KnowledgeCategory
    text: str
    # None means GM-only. Never infer audience from event participants.
    character_ids: tuple[RecordID, ...] | None = None


class SummaryItem(Contract):
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1200)]
    sources: Annotated[tuple[SummaryReference, ...], Field(min_length=1, max_length=6)]

    @model_validator(mode="after")
    def unique_sources(self):
        if len(self.sources) != len({(s.kind, s.id) for s in self.sources}):
            raise ValueError("duplicate summary source")
        return self


class SummarySave(Contract):
    items: Annotated[tuple[SummaryItem, ...], Field(min_length=1, max_length=8)]


class SummarySourcesQuery(Contract):
    after_ref: RecordID | None = None
    limit: int = Field(default=6, strict=True, ge=1, le=20)


class SummaryReadQuery(Contract):
    summary_id: RecordID | None = None
    after_id: str = Field(default="", max_length=128)
    limit: int = Field(default=10, strict=True, ge=1, le=30)

    @model_validator(mode="after")
    def cursor_scope(self):
        if self.summary_id is not None and self.after_id:
            raise ValueError("summary lookup cannot use a catalog cursor")
        return self


class SummaryRecipe(Contract):
    schema_version: Literal["summary-recipe-1"] = "summary-recipe-1"
    summary_id: RecordID
    session_id: RecordID
    release_id: RecordID
    bundle_hash: RecordID
    created_turn_id: RecordID
    base_state_version: Version
    history_through_sequence: Version
    items: Annotated[tuple[SummaryItem, ...], Field(min_length=1, max_length=8)]
