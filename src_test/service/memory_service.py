"""Run memory capabilities for trusted initialization and reviewed settlement.

No method commits, invokes a model, chooses a phase or publishes narration.
B-008 composes these writes with rules, semantic approval and turn completion.
"""

from typing import Callable

from src_test.domain.game.access import Principal
from src_test.domain.game.contracts import EvidenceReference, ProgressSnapshot, RecordedEvent, SceneSnapshot
from src_test.domain.game.memory import (
    KnowledgeGrant, KnowledgeInput, KnowledgePage, MemoryConflict,
    MemoryUnitOfWork, Occurrence, OccurrenceInput, ProgressRevisionInput, ProgressState, SceneMemoryState, SceneOpeningInput,
)
from src_test.domain.game.room_state import StateNotFound, StoredState
from src_test.domain.game.storage import GameEventRecord
from .room_state_service import atomic_operation
from .scenario_service import ScenarioService
from .session_service import SessionService


def occurrence_from_record(record):
    if record is None or record.payload.get("record_type") != "occurrence":
        raise MemoryConflict("reference is not an actual occurrence")
    if set(record.payload) != {"record_type", "value"}:
        raise MemoryConflict("invalid occurrence payload")
    value = OccurrenceInput.model_validate(record.payload["value"])
    if (value.event_id, value.category, value.definition_id, value.evidence) != (
            record.event_id, record.category, record.definition_id, record.evidence):
        raise MemoryConflict("occurrence columns and payload disagree")
    return Occurrence(session_id=record.session_id, turn_id=record.turn_id,
                      state_version=record.state_version, sequence=record.sequence, value=value)


class MemoryReader:
    """GM-only reader. Caller must already hold room authority in this UoW."""
    def __init__(self, work, session, *, turn_id=None):
        self._work, self.session_id, self.turn_id = work, session.session_id, turn_id
        self.release = ScenarioService.bound_release(work, session)
        self.definition = self.release.bundle.definition
        from src_test.domain.scenario.models import SceneScenarioPackage
        from .scenario_copy_service import ScenarioCopyService
        self.scene_mode = isinstance(self.definition, SceneScenarioPackage)
        copied = ScenarioCopyService.read(work, self.session_id, self.release, required=False) if self.scene_mode else None
        self.scene_copy = copied[1] if copied else None
        if self.scene_copy is not None:
            self.definition = self.scene_copy.decomposition

    @property
    def scenario_bundle(self):
        if self.scene_mode:
            from src_test.domain.scenario.session_copy import SceneBundleView
            return SceneBundleView(self.release.bundle, self.definition)
        return self.release.bundle

    def progress(self):
        if self.scene_mode:
            row = self._work.states.get(self.session_id, "director", "scene-memory", for_update=True)
            if row is None or self.scene_copy is None:
                raise StateNotFound("scene-mode game has not been initialized")
            value = SceneMemoryState.model_validate(row.payload)
            if not set(value.confirmed_event_definition_ids) <= {e.id for e in self.definition.events}:
                raise MemoryConflict("scene memory does not belong to the bound scenario")
            return StoredState[SceneMemoryState](version=row.version, value=value)
        row = self._work.states.get(self.session_id, "progress", "current", for_update=True)
        if row is None:
            raise StateNotFound("run progress has not been initialized")
        value = ProgressState.model_validate(row.payload)
        if (value.confirmed_phase_id not in {p.id for p in self.definition.phases}
                or not set(value.entered_phase_ids) <= {p.id for p in self.definition.phases}
                or value.confirmed_phase_id not in value.entered_phase_ids
                or not set(value.confirmed_event_definition_ids) <= {e.id for e in self.definition.events}):
            raise MemoryConflict("progress does not belong to bound scenario")
        return StoredState[ProgressState](version=row.version, value=value)

    def occurrence(self, event_id):
        return occurrence_from_record(self._work.events.get(self.session_id, event_id))

    def resolve_evidence(self, reference: EvidenceReference):
        """Resolve IDs in this room/version, without promoting their truth status."""
        reference = EvidenceReference.model_validate(reference.model_dump())
        if reference.kind == "source_excerpt":
            result = next((e for e in self.definition.excerpts if e.id == reference.id), None)
        elif reference.kind == "game_event":
            result = self.occurrence(reference.id)
        else:
            result = self._work.checks.get(self.session_id, reference.id)
            if result is not None and result.turn_id != self.turn_id and result.applied_state_version is None:
                raise MemoryConflict("another turn's unapplied calculation is not settled evidence")
        if result is None:
            raise MemoryConflict("evidence is absent from this room or bound scenario")
        return result

    def events(self, *, after_sequence=0, limit=100):
        # Includes typed progress audits; callers must not present them as encounters.
        return self._work.events.list(self.session_id, after_sequence=after_sequence, limit=limit)

    def snapshot(self, *, recent_limit=30):
        progress = self.progress().value
        session = self._work.sessions.lock(self.session_id)
        events = self._work.events.recent(self.session_id, limit=recent_limit)
        recent = tuple(occurrence_from_record(row) for row in events if row.payload.get("record_type") == "occurrence")
        base = dict(session_id=self.session_id, scenario_id=session.scenario_id,
            scenario_version=session.scenario_version, state_version=session.state_version,
            confirmed_event_definition_ids=progress.confirmed_event_definition_ids,
            open_questions=progress.open_questions,
            recent_events=tuple(RecordedEvent(event_id=row.value.event_id, category=row.value.category,
                description=row.value.description) for row in recent))
        return SceneSnapshot(**base) if self.scene_mode else ProgressSnapshot(**base, confirmed_phase_id=progress.confirmed_phase_id)


class MemoryEditor(MemoryReader):
    def __init__(self, work, session, editor, *, guard=None, initialization=False):
        super().__init__(work, session, turn_id=guard.record.turn_id if guard else None)
        self._editor, self._guard, self._initialization = editor, guard, initialization

    def _current(self):
        if self._guard is not None:
            _, session = self._guard.require_current()
        else:
            session = self._work.sessions.lock(self.session_id)
        if self._editor.state_version != session.state_version:
            raise MemoryConflict("memory and room editor versions disagree")

    def _save_progress(self, value, expected_version):
        self._editor.touch()
        if self.scene_mode:
            value = SceneMemoryState.model_validate(value.model_dump())
            self._work.states.put(self.session_id, "director", "scene-memory", value.model_dump(mode="json"), expected_version=expected_version)
            return
        value = ProgressState.model_validate(value.model_dump())
        self._work.states.put(self.session_id, "progress", "current", value.model_dump(mode="json"),
                              expected_version=expected_version)

    @atomic_operation
    def revise_progress(self, request: ProgressRevisionInput):
        """Explicit trusted decision; generic critical-order review follows in B-008."""
        self._current()
        if self.scene_mode:
            raise MemoryConflict("scene mode has no phase revisions")
        request = ProgressRevisionInput.model_validate(request.model_dump())
        if request.phase_id not in {p.id for p in self.definition.phases}:
            raise MemoryConflict("unknown phase in bound version")
        existing = self._work.events.get(self.session_id, request.revision_id)
        if existing is not None:
            if (existing.payload.get("record_type") != "progress_revision"
                    or existing.payload.get("request") != request.model_dump(mode="json")
                    or existing.turn_id != self.turn_id):
                raise MemoryConflict("revision ID was used for a different operation")
            return existing
        for reference in request.evidence:
            self.resolve_evidence(reference)
        row = self._work.states.get(self.session_id, "progress", "current", for_update=True)
        if self._initialization:
            if row is not None or any(r.kind != "source_excerpt" for r in request.evidence):
                raise MemoryConflict("initial progress needs explicit source evidence and cannot reset a run")
            old = None
        else:
            old = self.progress().value
            if not any(r.kind == "game_event" for r in request.evidence):
                raise MemoryConflict("progress revision needs actual occurrence evidence")
        value = ProgressState(confirmed_phase_id=request.phase_id,
            entered_phase_ids=tuple(dict.fromkeys((*old.entered_phase_ids, request.phase_id))) if old else (request.phase_id,),
            confirmed_event_definition_ids=old.confirmed_event_definition_ids if old else (),
            open_questions=request.open_questions, last_revision_event_id=request.revision_id)
        self._save_progress(value, row.version if row else None)
        result = self._work.events.append(GameEventRecord(session_id=self.session_id, event_id=request.revision_id,
            turn_id=self.turn_id, state_version=self._editor.state_version, category="world_change",
            payload={"record_type": "progress_revision", "request": request.model_dump(mode="json"),
                     "previous_phase_id": old.confirmed_phase_id if old else None}, evidence=request.evidence))
        self._current()
        return result

    @atomic_operation
    def initialize_scene(self, request: SceneOpeningInput):
        self._current()
        if not self.scene_mode or not self._initialization or self.scene_copy is None:
            raise MemoryConflict("scene initialization requires a trusted opening and full game copy")
        request = SceneOpeningInput.model_validate(request.model_dump())
        if self._work.states.get(self.session_id, "director", "scene-memory") is not None:
            raise MemoryConflict("scene memory is already initialized")
        for reference in request.evidence:
            if reference.kind != "source_excerpt":
                raise MemoryConflict("scene opening requires bound source evidence")
            self.resolve_evidence(reference)
        self._editor.touch()
        self._work.states.put(self.session_id, "director", "scene-memory", SceneMemoryState().model_dump(mode="json"))
        return self._work.events.append(GameEventRecord(session_id=self.session_id, event_id=request.revision_id,
            state_version=self._editor.state_version, category="world_change", evidence=request.evidence,
            payload={"record_type": "scene_opening", "request": request.model_dump(mode="json")}))

    @atomic_operation
    def record_occurrence(self, request: OccurrenceInput):
        self._current()
        if self._guard is None:
            raise MemoryConflict("runtime occurrences require an active settlement turn")
        request = OccurrenceInput.model_validate(request.model_dump())
        existing = self._work.events.get(self.session_id, request.event_id)
        if existing is not None:
            occurrence = occurrence_from_record(existing)
            if occurrence.turn_id != self.turn_id or occurrence.value != request:
                raise MemoryConflict("occurrence ID was used for different input")
            return occurrence
        if not set(request.entity_ids) <= {e.id for e in self.definition.entities}:
            raise MemoryConflict("unknown scenario entity")
        if request.definition_id is not None and request.definition_id not in {e.id for e in self.definition.events}:
            raise MemoryConflict("unknown event definition")
        for reference in request.evidence:
            self.resolve_evidence(reference)
        if request.category == "rule_result" and not any(r.kind == "check_result" for r in request.evidence):
            raise MemoryConflict("rule result needs a stored calculation")
        progress = self.progress()
        self._editor.touch()
        result = occurrence_from_record(self._work.events.append(GameEventRecord(
            session_id=self.session_id, event_id=request.event_id, turn_id=self.turn_id,
            state_version=self._editor.state_version, category=request.category, definition_id=request.definition_id,
            evidence=request.evidence, payload={"record_type": "occurrence", "value": request.model_dump(mode="json")})))
        if request.definition_id is not None and request.definition_id not in progress.value.confirmed_event_definition_ids:
            value = progress.value.model_copy(update={"confirmed_event_definition_ids": (
                *progress.value.confirmed_event_definition_ids, request.definition_id)})
            self._save_progress(value, progress.version)
        self._current()
        return result

    @atomic_operation
    def grant_knowledge(self, request: KnowledgeInput):
        self._current()
        if self._guard is None:
            raise MemoryConflict("knowledge grant requires an active settlement turn")
        request = KnowledgeInput.model_validate(request.model_dump())
        existing = self._work.states.get(self.session_id, "knowledge", request.knowledge_id, for_update=True)
        if existing is not None:
            result = KnowledgeGrant.model_validate(existing.payload)
            if result.value != request or result.turn_id != self.turn_id:
                raise MemoryConflict("knowledge ID was used for different input")
            return result
        source = self.occurrence(request.source_event_id)
        for character_id in request.character_ids:
            if self._work.controls.get(self.session_id, character_id) is None:
                raise MemoryConflict("knowledge audience is not a room character")
            self._editor.character(character_id)
        self._editor.touch()
        result = KnowledgeGrant(session_id=self.session_id, turn_id=self.turn_id,
            state_version=self._editor.state_version, category=source.value.category, value=request)
        self._work.states.put(self.session_id, "knowledge", request.knowledge_id, result.model_dump(mode="json"))
        self._current()
        return result


class MemoryService:
    def __init__(self, work_factory: Callable[[], MemoryUnitOfWork]):
        self.work_factory = work_factory

    @classmethod
    def for_initialization(cls, work, owner: Principal, session_id, editor):
        try:
            SessionService.require_member(work, owner, session_id, owner_only=True)
            session = work.sessions.lock(session_id)
            if (not editor.is_bound_to(work, session_id) or editor.state_version != session.state_version
                    or work.turns.active(session_id) is not None):
                raise MemoryConflict("initialization requires a matching editor and no active turn")
            return MemoryEditor(work, session, editor, initialization=True)
        except Exception:
            work.mark_rollback_only()
            raise

    @classmethod
    def for_settlement(cls, work, guard, editor):
        try:
            if not guard.is_bound_to(work) or not editor.is_bound_to(work, guard.record.session_id):
                raise MemoryConflict("settlement handles do not share transaction and room")
            _, session = guard.require_current()
            if editor.state_version != session.state_version:
                raise MemoryConflict("settlement editor has stale version")
            return MemoryEditor(work, session, editor, guard=guard)
        except Exception:
            work.mark_rollback_only()
            raise

    @classmethod
    def for_director(cls, work, guard):
        try:
            if not guard.is_bound_to(work):
                raise MemoryConflict("director reader must share the turn transaction")
            turn, session = guard.require_current()
            return MemoryReader(work, session, turn_id=turn.turn_id)
        except Exception:
            work.mark_rollback_only()
            raise

    def knowledge_for_character(self, actor, session_id, character_id, *, after_cursor="", limit=100):
        from .knowledge_projection import projection_for, public_information
        from .runtime_history import read_history, read_states, rebuild_history
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("knowledge page limit must be between 1 and 100")
        if not isinstance(after_cursor, str) or len(after_cursor) > 128:
            raise ValueError("invalid knowledge cursor")
        with self.work_factory() as work:
            SessionService.require_actor(work, actor, session_id, character_id)
            session = work.sessions.lock(session_id)
            reader = MemoryReader(work, session)
            history = read_history(work, session_id)
            rebuild_history(reader, history, state_version=session.state_version)
            knowledge = projection_for(reader, history, read_states(work, session_id),
                state_version=session.state_version)
            result = [public_information(grant) for grant in knowledge
                if character_id in grant.value.character_ids and grant.value.knowledge_id > after_cursor][:limit+1]
            return KnowledgePage(session_id=session_id, character_id=character_id, state_version=session.state_version,
                items=tuple(result[:limit]), next_cursor=result[limit-1].knowledge_id if len(result) > limit else None)
