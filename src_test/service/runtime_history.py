"""Shared committed-history reconstruction for settlement and Director reads."""

from src_test.domain.game.constraints import ConstraintLedger
from src_test.domain.game.memory import ProgressRevisionInput, SceneOpeningInput
from src_test.domain.game.settlement import ConstraintViolation, receipt_from_record
from .memory_service import occurrence_from_record


def read_history(work, session_id):
    result, cursor = [], 0
    while True:
        rows = work.events.list(session_id, after_sequence=cursor, limit=1000)
        result.extend(rows)
        if len(rows) < 1000:
            return tuple(result)
        cursor = rows[-1].sequence


def read_states(work, session_id, namespaces=("character", "world", "npc", "inventory", "knowledge", "gameplay")):
    result = []
    for namespace in namespaces:
        cursor = ""
        while True:
            rows = work.states.list(session_id, namespace, after_entity_id=cursor, limit=1000)
            result.extend(rows)
            if len(rows) < 1000:
                break
            cursor = rows[-1].entity_id
    return tuple(result)


def rebuild_history(reader, history, *, state_version):
    ledger, external = ConstraintLedger(reader.definition), {}
    def resolve(reference):
        key = (reference.kind, reference.id)
        if key not in external:
            external[key] = reader.resolve_evidence(reference)
        return external[key]
    for row in history:
        if row.state_version > state_version:
            raise ConstraintViolation("history_ahead_of_room")
        kind = row.payload.get("record_type")
        if kind == "occurrence":
            value = occurrence_from_record(row).value
            ledger.evidence(value.evidence, resolve)
            ledger.occurrence(value)
        elif kind == "progress_revision":
            request = ProgressRevisionInput.model_validate(row.payload["request"])
            if request.revision_id != row.event_id or request.evidence != row.evidence:
                raise ConstraintViolation("progress_audit_identity_disagrees")
            ledger.evidence(request.evidence, resolve)
            ledger.revision(request, initial=row.turn_id is None,
                            previous_phase_id=row.payload["previous_phase_id"])
        elif kind == "scene_opening" and ledger.scene_mode:
            value = SceneOpeningInput.model_validate(row.payload["request"])
            if row.turn_id is not None or row.event_id != value.revision_id or row.evidence != value.evidence or ledger.used_event_ids:
                raise ConstraintViolation("scene_opening_audit_disagrees")
            ledger.evidence(value.evidence, resolve)
            ledger.used_event_ids.add(row.event_id)
        elif kind == "settlement_receipt":
            receipt_from_record(row)
            if row.event_id in ledger.used_event_ids:
                raise ConstraintViolation("duplicate_event_id", row.event_id)
            ledger.used_event_ids.add(row.event_id)
        else:
            raise ConstraintViolation("unsupported_runtime_history")
    ledger.compare_snapshot(reader.progress().value)
    return ledger, resolve
