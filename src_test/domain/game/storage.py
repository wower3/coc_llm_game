"""Persistence records and ports, independent of MySQL and Agent decisions."""

from typing import Any, Literal, Protocol

from .contracts import Contract, DefinitionID, EvidenceReference, RecordID, Version


StateNamespace = Literal["character", "world", "npc", "inventory", "progress", "knowledge", "director", "feed", "gameplay"]


class SessionRecord(Contract):
    session_id: RecordID
    scenario_id: DefinitionID
    scenario_version: RecordID
    rules_version: RecordID
    state_version: Version = 0


class StateRecord(Contract):
    session_id: RecordID
    namespace: StateNamespace
    entity_id: RecordID
    version: Version
    payload: dict[str, Any]


class GameEventRecord(Contract):
    session_id: RecordID
    event_id: RecordID
    state_version: Version
    category: Literal["observation", "npc_statement", "player_hypothesis", "rule_result", "world_change"]
    payload: dict[str, Any]
    definition_id: DefinitionID | None = None
    turn_id: RecordID | None = None
    evidence: tuple[EvidenceReference, ...] = ()
    sequence: int | None = None


class OutboxRecord(Contract):
    session_id: RecordID
    message_id: RecordID
    topic: RecordID
    payload: dict[str, Any]
    audience: tuple[RecordID, ...]
    sequence: int | None = None


class VersionConflict(RuntimeError):
    """The supplied version no longer identifies the current record."""


class TransactionStateError(RuntimeError):
    """A transaction is closed, already used, or not entered."""


class RollbackOnlyError(TransactionStateError):
    """An operation failed; this transaction must not be committed."""


class Sessions(Protocol):
    def add(self, record: SessionRecord) -> None: ...
    def get(self, session_id: str) -> SessionRecord | None: ...
    def lock(self, session_id: str) -> SessionRecord | None: ...
    def advance_version(self, session_id: str, expected_version: int) -> int: ...


class States(Protocol):
    def get(self, session_id: str, namespace: StateNamespace, entity_id: str,
            *, for_update: bool = False) -> StateRecord | None: ...
    def put(self, session_id: str, namespace: StateNamespace, entity_id: str,
            payload: dict[str, Any], *, expected_version: int | None = None) -> StateRecord: ...
    def list(self, session_id: str, namespace: StateNamespace, *, after_entity_id: str = "",
             limit: int = 100) -> tuple[StateRecord, ...]: ...


class Events(Protocol):
    def append(self, record: GameEventRecord) -> GameEventRecord: ...
    def get(self, session_id: str, event_id: str) -> GameEventRecord | None: ...
    def list(self, session_id: str, *, after_sequence: int = 0, limit: int = 100) -> tuple[GameEventRecord, ...]: ...
    def recent(self, session_id: str, *, limit: int = 100) -> tuple[GameEventRecord, ...]: ...


class Outbox(Protocol):
    def append(self, record: OutboxRecord) -> OutboxRecord: ...
    def get(self, session_id: str, message_id: str) -> OutboxRecord | None: ...
    def pending(self, session_id: str, *, limit: int = 100) -> tuple[OutboxRecord, ...]: ...
    def list(self, session_id: str, *, after_sequence: int = 0, limit: int = 100) -> tuple[OutboxRecord, ...]: ...
    def mark_published(self, session_id: str, message_id: str) -> None: ...


class UnitOfWork(Protocol):
    sessions: Sessions
    states: States
    events: Events
    outbox: Outbox

    def __enter__(self) -> "UnitOfWork": ...
    def __exit__(self, exc_type, exc, traceback) -> None: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...
    def mark_rollback_only(self) -> None: ...
