"""Durable command/turn coordination, independent of narrative decisions."""

from typing import Literal, Protocol

from pydantic import Field, JsonValue, StrictBool, model_validator

from .access import AccessUnitOfWork
from .contracts import Contract, PlayerCommand, RecordID, Text, Version
from .jobs import Jobs
from .storage import Events


TurnStatus = Literal["accepted", "processing", "waiting_input", "ready", "completed", "cancelled"]
Decision = Literal["confirm", "cancel"]


class ConfirmationReply(Contract):
    request_id: RecordID
    expected_state_version: Version
    decision: Decision


class TurnRecord(Contract):
    session_id: RecordID
    turn_id: RecordID
    user_id: RecordID
    character_id: RecordID
    command: PlayerCommand
    request_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    status: TurnStatus = "accepted"
    revision: Version = 0
    execution_id: RecordID | None = None
    pending_request_id: RecordID | None = None
    result_state_version: Version | None = None

    @model_validator(mode="after")
    def consistent_lifecycle(self):
        if (self.execution_id is not None) != (self.status == "processing"):
            raise ValueError("only processing turns have an execution id")
        if (self.pending_request_id is not None) != (self.status == "waiting_input"):
            raise ValueError("only waiting turns have a pending request")
        if (self.result_state_version is not None) != (self.status == "completed"):
            raise ValueError("only completed turns have a result version")
        if self.result_state_version is not None and self.result_state_version < self.command.expected_state_version:
            raise ValueError("result version cannot precede the input version")
        return self


class ConfirmationRecord(Contract):
    session_id: RecordID
    turn_id: RecordID
    request_id: RecordID
    user_id: RecordID
    character_id: RecordID
    expected_state_version: Version
    public_prompt: Text
    private_payload: dict[str, JsonValue] = Field(default_factory=dict)
    expires_at: Version
    decision: Decision | None = None
    answered_at: Version | None = None

    @property
    def required(self) -> bool:
        # Stored in the existing private JSON so old SQL schemas stay readable.
        return self.private_payload.get("required", False) is True

    @model_validator(mode="after")
    def answer_has_time(self):
        if "required" in self.private_payload and type(self.private_payload["required"]) is not bool:
            raise ValueError("required must be a boolean")
        if self.required and self.decision == "cancel":
            raise ValueError("a required confirmation cannot be cancelled")
        if (self.decision is None) != (self.answered_at is None):
            raise ValueError("answer and answer timestamp must be stored together")
        return self


class PendingConfirmationView(Contract):
    request_id: RecordID
    prompt: Text
    expected_state_version: Version
    expires_at: Version
    required: StrictBool = False


class TurnView(Contract):
    turn_id: RecordID
    command_id: RecordID
    character_id: RecordID
    status: TurnStatus
    revision: Version
    base_state_version: Version
    result_state_version: Version | None
    pending: PendingConfirmationView | None


class TurnConflict(RuntimeError):
    pass


class CaseClosed(TurnConflict):
    pass


class RoomBusy(TurnConflict):
    pass


class ConfirmationExpired(TurnConflict):
    pass


class Turns(Protocol):
    def player_actions(self, session_id: str, user_id: str, *, limit: int, offset: int) -> tuple[dict, ...]: ...
    def has_history(self, session_id: str) -> bool: ...
    def add(self, record: TurnRecord) -> None: ...
    def get(self, session_id: str, turn_id: str) -> TurnRecord | None: ...
    def by_command(self, session_id: str, command_id: str) -> TurnRecord | None: ...
    def active(self, session_id: str) -> TurnRecord | None: ...
    def save(self, record: TurnRecord, *, expected_revision: int) -> None: ...
    def claim_slot(self, session_id: str, turn_id: str) -> None: ...
    def release_slot(self, session_id: str, turn_id: str) -> None: ...


class Confirmations(Protocol):
    def add(self, record: ConfirmationRecord) -> None: ...
    def get(self, session_id: str, request_id: str) -> ConfirmationRecord | None: ...
    def answer(self, record: ConfirmationRecord) -> None: ...
    def for_turn(self, session_id: str, turn_id: str) -> tuple[ConfirmationRecord, ...]: ...


class TurnUnitOfWork(AccessUnitOfWork, Protocol):
    turns: Turns
    confirmations: Confirmations
    jobs: Jobs
    events: Events
