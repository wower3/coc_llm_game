"""Whole-turn resource policy, independent of plot or semantic decisions."""

from typing import Literal

from pydantic import Field, model_serializer, model_validator

from .contracts import Contract, RecordID, Version


class RuntimeBudgetConflict(RuntimeError):
    pass


class RuntimeBudgetExceeded(RuntimeError):
    pass


class RuntimeLimits(Contract):
    max_model_calls: int = Field(default=24, strict=True, ge=1, le=120)
    max_tool_calls: int = Field(default=48, strict=True, ge=0, le=192)
    max_total_input_chars: int = Field(default=1200000, strict=True, ge=1000, le=4000000)
    max_elapsed_seconds: int = Field(default=1800, strict=True, ge=1, le=7200)


class RuntimeUsage(Contract):
    reserved_calls: Version = 0
    tool_calls: Version = 0
    total_input_chars: Version = 0


class BudgetStart(Contract):
    segment_id: RecordID
    reserved_calls: Version = 0
    tool_calls: Version = 0
    total_input_chars: Version = 0
    revisions: Version = 0
    request_count: Version = 0
    format_revisions: Version = 0
    semantic_revisions: Version = 0


def used(record, field, total=None):
    """Cumulative counters stay intact; only the current segment spends its grant."""
    value = getattr(record, field) if total is None else total
    start = getattr(record, "budget_start", None)
    value -= getattr(start, field, 0) if start is not None else 0
    if value < 0:
        raise ValueError("segment counter cannot precede its saved starting usage")
    return value


class BudgetSegment(Contract):
    segment_id: RecordID
    actor_id: RecordID
    kind: Literal["director", "narration", "publication"]
    expected_revision: Version
    expected_job_revision: Version
    job_attempts: Version
    started_at: Version
    paused_seconds_start: Version = 0
    usage_start: RuntimeUsage
    role_starts: dict[RecordID, BudgetStart]
    profile_hashes: dict[RecordID, RecordID]


class ContinuationLedger(Contract):
    schema_version: Literal["continuation-ledger-1"] = "continuation-ledger-1"
    session_id: RecordID
    turn_id: RecordID
    segments: tuple[BudgetSegment, ...]


class RuntimePolicy(Contract):
    schema_version: Literal["runtime-budget-1"] = "runtime-budget-1"
    session_id: RecordID
    turn_id: RecordID
    started_at: Version
    expires_at: Version
    limits: RuntimeLimits
    paused_at: Version | None = None
    paused_seconds: Version = 0
    segment: BudgetSegment | None = None

    @model_serializer(mode="wrap")
    def legacy_shape(self, handler):
        value = handler(self)
        if self.segment is None:
            value.pop("segment", None)
        return value

    @model_validator(mode="after")
    def fixed_deadline(self):
        start = self.segment.started_at if self.segment is not None else self.started_at
        paused = self.paused_seconds - (self.segment.paused_seconds_start if self.segment is not None else 0)
        if paused < 0 or self.expires_at != start + self.limits.max_elapsed_seconds + paused:
            raise ValueError("runtime deadline must match its saved policy")
        if self.paused_at is not None and self.paused_at < self.started_at:
            raise ValueError("pause cannot precede runtime")
        return self
