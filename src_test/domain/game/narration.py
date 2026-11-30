"""Narrator-only projections. A fact here is authorized disclosure, not delivery."""

from typing import Annotated, Literal

from pydantic import Field, JsonValue, model_validator

from .contracts import Contract, RecordID, Text, Version


class NarrationContextError(RuntimeError):
    pass


class NarrationBudgetExceeded(NarrationContextError):
    pass


class NarrationBudget(Contract):
    max_context_chars: int = Field(default=24000, strict=True, ge=4000, le=100000)
    recent_history_items: int = Field(default=6, strict=True, ge=0, le=30)
    max_tool_chars: int = Field(default=16000, strict=True, ge=1000, le=40000)
    max_scan_records: int = Field(default=4000, strict=True, ge=100, le=50000)


class NarrationStyle(Contract):
    language: Literal["zh-CN"] = "zh-CN"
    person: Literal["second", "third"] = "second"
    tone: Literal["restrained", "plain"] = "restrained"
    max_output_chars: int = Field(default=1600, strict=True, ge=100, le=8000)


class NarrationFact(Contract):
    # Opaque authorization reference, not a GM event/definition ID.
    ref: RecordID
    text: Text


class NarrationHistoryQuery(Contract):
    kind: Literal["narration_history"] = "narration_history"
    after_ref: RecordID | None = None
    limit: int = Field(default=10, strict=True, ge=1, le=30)
    max_chars: int = Field(default=8000, strict=True, ge=1000, le=40000)


class NarrationHistoryPage(Contract):
    history_kind: Literal["approved_disclosures_not_delivery_log"] = "approved_disclosures_not_delivery_log"
    items: tuple[NarrationFact, ...]
    next_cursor: RecordID | None = None


class NarrationBinding(Contract):
    session_id: RecordID
    job_id: RecordID
    turn_id: RecordID
    lease_id: RecordID = Field(repr=False)
    receipt_id: RecordID
    state_version: Version
    character_ids: Annotated[tuple[RecordID, ...], Field(min_length=1)]
    input_hash: RecordID

    @model_validator(mode="after")
    def canonical_audience(self):
        if self.character_ids != tuple(sorted(set(self.character_ids))):
            raise ValueError("narration audience must be sorted and unique")
        return self


class NarrationContext(Contract):
    binding: NarrationBinding = Field(exclude=True, repr=False)
    data: dict[str, JsonValue]
    messages: tuple[dict[str, str], ...]
    serialized_chars: Version
