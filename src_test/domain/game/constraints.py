"""Validate declared partial orders. Never select or synthesize a plot beat."""

from .memory import OccurrenceInput, ProgressRevisionInput, ProgressState
from .settlement import ConstraintViolation
from src_test.domain.scenario.models import SceneScenarioPackage


def predecessors(node, graph):
    pending, result = list(graph.get(node, ())), set()
    while pending:
        value = pending.pop()
        if value not in result:
            result.add(value)
            pending.extend(graph.get(value, ()))
    return result


class ConstraintLedger:
    def __init__(self, package):
        self.package = package
        self.scene_mode = isinstance(package, SceneScenarioPackage)
        self.phases = {p.id for p in package.phases}
        self.definitions = {e.id: e for e in package.events}
        self.excerpts = {e.id for e in package.excerpts}
        self.entities = {e.id for e in package.entities}
        self.graphs = {"phase": {}, "event": {}}
        for item in package.constraints:
            self.graphs[item.kind].setdefault(item.after_id, set()).add(item.before_id)
        self.phase_id = None
        self.entered = []
        self.definitions_seen = []
        self.occurrences = {}
        self.used_event_ids = set()
        self.last_revision_id = None
        self.questions = ()

    def evidence(self, references, resolve_external):
        for reference in references:
            if reference.kind == "game_event":
                if reference.id not in self.occurrences:
                    raise ConstraintViolation("missing_or_forward_occurrence", reference.id)
            elif reference.kind == "source_excerpt":
                if reference.id not in self.excerpts:
                    raise ConstraintViolation("unknown_bound_excerpt", reference.id)
            else:
                resolve_external(reference)

    def revision(self, request: ProgressRevisionInput, *, initial=False, previous_phase_id=None):
        if self.scene_mode:
            raise ConstraintViolation("scene_mode_has_no_phase_revisions")
        if request.revision_id in self.used_event_ids:
            raise ConstraintViolation("duplicate_event_id", request.revision_id)
        if request.phase_id not in self.phases:
            raise ConstraintViolation("unknown_phase", request.phase_id)
        if initial != (self.phase_id is None):
            raise ConstraintViolation("invalid_initial_progress")
        if previous_phase_id != self.phase_id:
            raise ConstraintViolation("progress_audit_disagrees")
        required = predecessors(request.phase_id, self.graphs["phase"])
        if not required <= set(self.entered):
            raise ConstraintViolation("missing_phase_predecessor", request.phase_id)
        if self.phase_id is not None and request.phase_id in predecessors(self.phase_id, self.graphs["phase"]):
            raise ConstraintViolation("ordered_phase_regression", request.phase_id)
        if not initial and not any(r.kind == "game_event" for r in request.evidence):
            raise ConstraintViolation("progress_needs_occurrence")
        if initial and any(r.kind != "source_excerpt" for r in request.evidence):
            raise ConstraintViolation("initial_progress_needs_source")
        self.phase_id = request.phase_id
        if request.phase_id not in self.entered:
            self.entered.append(request.phase_id)
        self.questions = request.open_questions
        self.last_revision_id = request.revision_id
        self.used_event_ids.add(request.revision_id)

    def occurrence(self, request: OccurrenceInput):
        if self.phase_id is None and not self.scene_mode:
            raise ConstraintViolation("progress_not_initialized")
        if request.event_id in self.used_event_ids:
            raise ConstraintViolation("duplicate_event_id", request.event_id)
        if not set(request.entity_ids) <= self.entities:
            raise ConstraintViolation("unknown_entity")
        if request.category == "rule_result" and not any(r.kind == "check_result" for r in request.evidence):
            raise ConstraintViolation("rule_result_needs_calculation")
        if request.definition_id is not None:
            definition = self.definitions.get(request.definition_id)
            if definition is None:
                raise ConstraintViolation("unknown_event_definition", request.definition_id)
            if request.category == "player_hypothesis":
                raise ConstraintViolation("hypothesis_is_not_scenario_occurrence", definition.id)
            if not self.scene_mode and definition.phase_id not in self.entered:
                raise ConstraintViolation("event_in_unentered_phase", definition.id)
            if definition.occurrence == "once" and definition.id in self.definitions_seen:
                raise ConstraintViolation("once_event_already_occurred", definition.id)
            if not predecessors(definition.id, self.graphs["event"]) <= set(self.definitions_seen):
                raise ConstraintViolation("missing_event_predecessor", definition.id)
            if definition.id not in self.definitions_seen:
                self.definitions_seen.append(definition.id)
        self.occurrences[request.event_id] = request
        self.used_event_ids.add(request.event_id)

    def compare_snapshot(self, value: ProgressState):
        if self.scene_mode:
            if (value.confirmed_event_definition_ids, value.open_questions) != (tuple(self.definitions_seen), self.questions):
                raise ConstraintViolation("scene_memory_disagrees_with_history")
            return
        if (value.confirmed_phase_id, value.entered_phase_ids, value.confirmed_event_definition_ids,
                value.last_revision_event_id, value.open_questions) != (
                self.phase_id, tuple(self.entered), tuple(self.definitions_seen), self.last_revision_id, self.questions):
            raise ConstraintViolation("progress_snapshot_disagrees_with_history")
