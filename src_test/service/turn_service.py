"""Short transactions for durable turn coordination; no model or plot routing."""

from hashlib import sha256
import json
import time
from typing import Callable
from uuid import uuid4

from src_test.domain.game.access import AccessDenied, Principal
from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.storage import VersionConflict
from src_test.domain.game.jobs import JobConflict
from src_test.domain.game.turns import (
    ConfirmationExpired, ConfirmationRecord, ConfirmationReply, PendingConfirmationView,
    RoomBusy, TurnConflict, TurnRecord, TurnUnitOfWork, TurnView,
)
from .session_service import SessionService
from .job_service import JobService, job_id


def changed(record: TurnRecord, **values) -> TurnRecord:
    return TurnRecord.model_validate({**record.model_dump(), **values, "revision": record.revision + 1})


def command_hash(actor: Principal, character_id: str, command: PlayerCommand) -> str:
    data = {"user_id": actor.user_id, "character_id": character_id, "command": command.model_dump()}
    return sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class SettlementTurn:
    """Internal handle bound to the same short transaction as business writes."""
    def __init__(self, service, work, record):
        self._service = service
        self._work = work
        self.record = record

    def is_bound_to(self, work):
        return self._work is work

    def require_current(self):
        try:
            return self._service._worker_turn(self._work, self.record.session_id, self.record.turn_id,
                self.record.revision, execution_id=self.record.execution_id, check_base=False, require_execution=True)
        except Exception:
            self._work.mark_rollback_only()
            raise

    def complete(self, *, settlement_event_id=None) -> TurnRecord:
        try:
            record, session = self.require_current()
            result = changed(record, status="completed", execution_id=None, result_state_version=session.state_version)
            self._work.turns.save(result, expected_revision=record.revision)
            self._work.turns.release_slot(record.session_id, record.turn_id)
            _release_director_tools(self._work, record)
            JobService.settle_in(self._work, record, result, settlement_event_id=settlement_event_id)
            return result
        except Exception:
            self._work.mark_rollback_only()
            raise


def _release_director_tools(work, turn):
    """Discard uncommitted intents in the same transaction that releases the turn."""
    from src_test.domain.game.director import director_work_id
    key = director_work_id(turn.turn_id)
    row = work.states.get(turn.session_id, "director", key, for_update=True)
    if row is not None and ("tool_state" in row.payload or "tool_history" in row.payload):
        payload = dict(row.payload)
        payload.pop("combat_context", None)
        payload.pop("tool_state", None)
        payload.pop("tool_history", None)
        work.states.put(turn.session_id, "director", key, payload, expected_version=row.version)


class TurnService:
    def __init__(self, work_factory: Callable[[], TurnUnitOfWork], *, clock=time.time, require_initialized=False, view_builder=None):
        self.work_factory = work_factory
        self.clock = clock
        self.require_initialized = require_initialized
        # Trusted read-only application projection, built before the same commit.
        self.view_builder = view_builder

    def _present(self, work, record):
        return self.view_builder(work, record) if self.view_builder is not None else self._view(work, record)

    @staticmethod
    def _view(work, record: TurnRecord) -> TurnView:
        pending = None
        if record.pending_request_id is not None:
            request = work.confirmations.get(record.session_id, record.pending_request_id)
            if (request is None or request.turn_id != record.turn_id or request.user_id != record.user_id
                    or request.character_id != record.character_id or request.decision is not None
                    or request.expected_state_version != record.command.expected_state_version):
                raise TurnConflict("pending confirmation is inconsistent")
            pending = PendingConfirmationView(request_id=request.request_id, prompt=request.public_prompt,
                expected_state_version=request.expected_state_version, expires_at=request.expires_at, required=request.required)
        return TurnView(turn_id=record.turn_id, command_id=record.command.command_id, character_id=record.character_id,
            status=record.status, revision=record.revision, base_state_version=record.command.expected_state_version,
            result_state_version=record.result_state_version, pending=pending)

    @staticmethod
    def _owned(work, actor, session_id, turn_id):
        SessionService.require_member(work, actor, session_id)
        record = work.turns.get(session_id, turn_id)
        if record is None or record.user_id != actor.user_id:
            raise AccessDenied("access denied")
        SessionService.require_actor(work, actor, session_id, record.character_id)
        return record

    @staticmethod
    def _base_version(session, record):
        if session.state_version != record.command.expected_state_version:
            raise VersionConflict("room changed since this command was accepted")

    def submit(self, actor: Principal, session_id: str, character_id: str, command: PlayerCommand,
               *, first_only: bool = False) -> TurnView:
        digest = command_hash(actor, character_id, command)
        with self.work_factory() as work:
            SessionService.require_actor(work, actor, session_id, character_id)
            existing = work.turns.by_command(session_id, command.command_id)
            if existing is not None:
                if existing.request_hash != digest or existing.user_id != actor.user_id or existing.character_id != character_id:
                    raise TurnConflict("command id was already used for different input")
                return self._present(work, existing)
            current = work.sessions.lock(session_id)
            from .harness.case_status import case_closed
            from src_test.domain.game.turns import CaseClosed
            if case_closed(work, session_id):
                raise CaseClosed('case is closed')
            from .combat_handoff import current_combat
            battle = current_combat(work, session_id, lock=True)
            if battle:
                if battle.payload["status"] != "returned":
                    raise RoomBusy("room is in combat")
                publication = work.jobs.for_turn(session_id,battle.payload["post_turn"],"publication")
                if not publication or publication.status != "succeeded":
                    raise RoomBusy("waiting for the post-combat narration")
            if first_only and work.turns.has_history(session_id):
                raise TurnConflict("room already has a turn")
            if current.state_version != command.expected_state_version:
                raise VersionConflict("room version changed")
            if work.turns.active(session_id) is not None:
                raise RoomBusy("room has an active turn")
            if self.require_initialized:
                from src_test.domain.game.room_state import CharacterState, StateNotFound, WorldState
                from .memory_service import MemoryReader
                MemoryReader(work, current).progress()
                for namespace, entity_id, model in (("character", character_id, CharacterState),
                                                     ("world", "current", WorldState)):
                    row = work.states.get(session_id, namespace, entity_id)
                    if row is None:
                        raise StateNotFound("formal game state has not been initialized")
                    model.model_validate(row.payload)
            record = TurnRecord(session_id=session_id, turn_id="turn-" + uuid4().hex,
                user_id=actor.user_id, character_id=character_id, command=command, request_hash=digest)
            work.turns.add(record)
            work.turns.claim_slot(session_id, record.turn_id)
            JobService.enqueue_in(work, record, "director")
            view = self._present(work, record)
            work.commit()
            return view

    def get(self, actor: Principal, session_id: str, turn_id: str) -> TurnView:
        with self.work_factory() as work:
            return self._present(work, self._owned(work, actor, session_id, turn_id))

    @classmethod
    def _worker_turn(cls, work, session_id, turn_id, expected_revision, *, execution_id=None,
                     check_base=True, require_execution=False):
        session = work.sessions.lock(session_id)
        record = work.turns.active(session_id)
        if session is None or record is None or record.turn_id != turn_id:
            raise TurnConflict("turn no longer owns the room slot")
        if type(expected_revision) is not int or record.revision != expected_revision:
            raise TurnConflict("turn revision changed")
        SessionService.require_actor(work, Principal(user_id=record.user_id), session_id, record.character_id)
        if require_execution and (execution_id is None or record.status != "processing" or record.execution_id != execution_id):
            raise TurnConflict("execution no longer owns this turn")
        if require_execution:
            try:
                JobService.require_director_in(work, record)
            except JobConflict as error:
                raise TurnConflict(str(error)) from error
        if check_base:
            cls._base_version(session, record)
        return record, session

    def start(self, session_id: str, turn_id: str, *, expected_revision: int) -> TurnRecord:
        """Compatibility entry for internal callers; now obtains a durable lease."""
        try:
            claim = JobService(self.work_factory).claim(session_id, job_id(session_id, turn_id, "director"),
                worker_id="internal-turn-service", expected_turn_revision=expected_revision)
            if claim is None:
                raise TurnConflict("turn is not ready to start")
            with self.work_factory() as work:
                record, _ = self._worker_turn(work, session_id, turn_id, expected_revision + 1,
                    execution_id=claim.lease_id, require_execution=True)
                return record
        except JobConflict as error:
            raise TurnConflict(str(error)) from error

    def request_confirmation(self, session_id: str, turn_id: str, *, execution_id: str, expected_revision: int,
                             public_prompt: str, private_payload=None, ttl_seconds: int = 900,
                             required: bool = False) -> ConfirmationRecord:
        with self.work_factory() as work:
            result = self.request_confirmation_in(work, session_id, turn_id, execution_id=execution_id,
                expected_revision=expected_revision, public_prompt=public_prompt,
                private_payload=private_payload, ttl_seconds=ttl_seconds, required=required)
            work.commit()
            return result

    def request_confirmation_in(self, work, session_id, turn_id, *, execution_id, expected_revision,
                                public_prompt, private_payload=None, ttl_seconds=900, required=False):
        """Compose pause with Harness metadata in the caller's transaction."""
        try:
            if type(required) is not bool:
                raise ValueError("required must be a boolean")
            payload = dict(private_payload or {})
            if "required" in payload and payload["required"] is not required:
                raise ValueError("confirmation policy disagrees with its private payload")
            if required:
                payload["required"] = True
            if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 86400:
                raise ValueError("confirmation lifetime must be between 1 and 86400 seconds")
            record, _ = self._worker_turn(work, session_id, turn_id, expected_revision,
                                           execution_id=execution_id, require_execution=True)
            request = ConfirmationRecord(session_id=session_id, turn_id=turn_id, request_id="request-" + uuid4().hex,
                user_id=record.user_id, character_id=record.character_id,
                expected_state_version=record.command.expected_state_version, public_prompt=public_prompt,
                private_payload=payload,
                expires_at=int(self.clock()) + ttl_seconds)
            work.confirmations.add(request)
            JobService.pause_in(work, record)
            updated = changed(record, status="waiting_input", execution_id=None, pending_request_id=request.request_id)
            work.turns.save(updated, expected_revision=record.revision)
            return request

        except Exception:
            work.mark_rollback_only()
            raise

    def respond(self, actor: Principal, session_id: str, turn_id: str, reply: ConfirmationReply) -> TurnView:
        with self.work_factory() as work:
            record = self._owned(work, actor, session_id, turn_id)
            request = work.confirmations.get(session_id, reply.request_id)
            if (request is None or request.turn_id != turn_id or request.user_id != actor.user_id
                    or request.character_id != record.character_id):
                raise AccessDenied("access denied")
            if reply.expected_state_version != request.expected_state_version:
                raise VersionConflict("confirmation version does not match its request")
            if request.required and reply.decision == "cancel":
                raise TurnConflict("required confirmation cannot be cancelled")
            if request.decision is not None:
                if request.decision != reply.decision:
                    raise TurnConflict("confirmation was already answered differently")
                return self._present(work, record)
            if record.status != "waiting_input" or record.pending_request_id != request.request_id:
                raise TurnConflict("confirmation is no longer pending")
            active = work.turns.active(session_id)
            if active is None or active.turn_id != turn_id:
                raise TurnConflict("turn no longer owns the room slot")
            self._base_version(work.sessions.lock(session_id), record)
            if not request.required and request.expires_at <= int(self.clock()):
                raise ConfirmationExpired("confirmation expired")
            answer = ConfirmationRecord.model_validate({**request.model_dump(), "decision": reply.decision,
                                                        "answered_at": int(self.clock())})
            work.confirmations.answer(answer)
            # Both choices resume the Director; neither asserts a rule result.
            updated = changed(record, status="ready", pending_request_id=None)
            work.turns.save(updated, expected_revision=record.revision)
            JobService.resume_in(work, updated)
            view = self._present(work, updated)
            work.commit()
            return view

    def for_settlement(self, work: TurnUnitOfWork, session_id: str, turn_id: str, *, execution_id: str,
                       expected_revision: int) -> SettlementTurn:
        try:
            record, _ = self._worker_turn(work, session_id, turn_id, expected_revision,
                                           execution_id=execution_id, require_execution=True)
            return SettlementTurn(self, work, record)
        except Exception:
            work.mark_rollback_only()
            raise

    def abandon(self, session_id: str, turn_id: str, *, expected_revision: int) -> None:
        """Internal cancellation, including revoked actors; never reverses facts."""
        with self.work_factory() as work:
            if work.sessions.lock(session_id) is None:
                raise TurnConflict("turn no longer owns the room slot")
            record = work.turns.active(session_id)
            if record is None or record.turn_id != turn_id or type(expected_revision) is not int or record.revision != expected_revision:
                raise TurnConflict("turn revision or active slot changed")
            if any(request.required for request in work.confirmations.for_turn(session_id, turn_id)):
                raise TurnConflict("turn has a required check awaiting resolution or settlement")
            updated = changed(record, status="cancelled", execution_id=None, pending_request_id=None)
            work.turns.save(updated, expected_revision=record.revision)
            work.turns.release_slot(session_id, turn_id)
            _release_director_tools(work, record)
            JobService.cancel_in(work, record)
            work.commit()
