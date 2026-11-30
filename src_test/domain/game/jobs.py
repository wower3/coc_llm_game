"""Durable execution state; these stages do not describe scenario progression."""

from typing import Annotated, Literal, Protocol

from pydantic import Field, model_validator

from .contracts import Contract, DefinitionID, RecordID, Version


JobKind = Literal["director", "narration", "publication"]
JobStatus = Literal["queued", "running", "waiting", "succeeded", "failed", "cancelled"]
References = Annotated[dict[DefinitionID, RecordID], Field(max_length=32)]
FailureCode = Literal["worker_failure", "retry_exhausted", "actor_unavailable", "state_conflict"]


class JobRecord(Contract):
    session_id: RecordID
    job_id: RecordID
    turn_id: RecordID
    kind: JobKind
    status: JobStatus = "queued"
    revision: Version = 0
    attempts: Version = 0
    max_attempts: int = Field(default=3, strict=True, ge=1, le=10)
    available_at: Version
    lease_id: RecordID | None = None
    worker_id: RecordID | None = None
    lease_until: Version | None = None
    input_refs: References = Field(default_factory=dict)
    checkpoint_refs: References = Field(default_factory=dict)
    result_refs: References = Field(default_factory=dict)
    error_code: FailureCode | None = None

    @model_validator(mode="after")
    def lease_matches_status(self):
        lease = (self.lease_id, self.worker_id, self.lease_until)
        if (self.status == "running" and any(v is None for v in lease)
                or self.status != "running" and any(v is not None for v in lease)):
            raise ValueError("only running jobs must have a complete lease")
        if self.attempts > self.max_attempts:
            raise ValueError("attempt budget exceeded")
        return self


class JobConflict(RuntimeError):
    pass


class Jobs(Protocol):
    def now(self) -> int: ...
    def add(self, record: JobRecord) -> None: ...
    def get(self, session_id: str, job_id: str) -> JobRecord | None: ...
    def for_turn(self, session_id: str, turn_id: str, kind: JobKind) -> JobRecord | None: ...
    def for_turn_all(self, session_id: str, turn_id: str) -> tuple[JobRecord, ...]: ...
    def save(self, record: JobRecord, *, expected_revision: int) -> None: ...
    def due(self, *, limit: int = 100) -> tuple[JobRecord, ...]: ...
    def untracked(self, *, limit: int = 100) -> tuple[tuple[str, str], ...]: ...
    def has_prior_output(self, session_id: str, turn_id: str) -> bool: ...
