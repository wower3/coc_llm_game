"""Resolve current proposal reading hints for independent review."""
from src_test.domain.game.settlement import RecordOccurrence, ReviseProgress


def proposal_source_refs(context, proposal):
    """Resolve review reading hints from structured operations and authored events."""
    event_sources = {event.id:event.source_refs for event in context.scenario.definition.events}
    refs = [ref.id for ref in proposal.shared_evidence if ref.kind == "source_excerpt"]
    for step in proposal.steps:
        operation = step.value if isinstance(step, (RecordOccurrence, ReviseProgress)) else step
        refs.extend(ref.id for ref in getattr(operation, "evidence", ()) if ref.kind == "source_excerpt")
        if isinstance(step, RecordOccurrence):
            refs.extend(event_sources.get(step.value.definition_id, ()))
    hidden_refs = {check.request.hidden_rule for check in context.checks if check.request.hidden_rule}
    for rule in context.scenario.definition.hidden_checks:
        if rule.id in hidden_refs:
            refs.extend(rule.source_refs)
    return tuple(dict.fromkeys(refs))
