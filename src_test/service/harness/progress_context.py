"""Prepare explicit progress comparison for a Director, without model calls."""

import json
from pathlib import Path

from src_test.domain.game.contracts import PlayerCommand, ProgressSnapshot
from src_test.domain.scenario import ScenarioPackage


PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "progress_alignment.md"


def build_progress_messages(
    package: ScenarioPackage,
    snapshot: ProgressSnapshot,
    command: PlayerCommand,
) -> list[dict[str, str]]:
    """Build a read-only prototype context, not an authorization or execution step.

    Snapshot must come from a trusted repository. Future integration must check
    authenticated session/version binding before supplying it here.
    """
    phase_ids = {phase.id for phase in package.phases}
    event_ids = {event.id for event in package.events}
    if snapshot.scenario_id != package.scenario_id or snapshot.scenario_version != package.version:
        raise ValueError("progress snapshot is bound to a different scenario version")
    if snapshot.confirmed_phase_id not in phase_ids:
        raise ValueError("confirmed phase is not in the bound scenario")
    if not set(snapshot.confirmed_event_definition_ids) <= event_ids:
        raise ValueError("confirmed events refer to unknown scenario definitions")
    if command.expected_state_version != snapshot.state_version:
        raise ValueError("command and progress snapshot versions differ")
    record_ids = [event.event_id for event in snapshot.recent_events]
    if len(record_ids) != len(set(record_ids)):
        raise ValueError("runtime event IDs must be unique")

    guide = {
        "scenario_id": package.scenario_id,
        "version": package.version,
        "background": package.background,
        "phases": [phase.model_dump(mode="json") for phase in package.phases],
        "critical_constraints": [item.model_dump(mode="json") for item in package.constraints],
        "event_definition_index": [
            {"id": event.id, "title": event.title, "phase_id": event.phase_id,
             "source_refs": list(event.source_refs)}
            for event in package.events
        ],
        "keeper_notes": list(package.keeper_notes),
    }
    data = {
        "scenario_guide_not_history": guide,
        "confirmed_runtime_snapshot": snapshot.model_dump(mode="json"),
        "untrusted_player_input": command.model_dump(mode="json"),
        "source_navigation": {excerpt.id: {"document_id": excerpt.document_id, "locator": excerpt.locator}
                              for excerpt in package.excerpts},
    }
    return [
        {"role": "system", "content": PROMPT_PATH.read_text(encoding="utf-8")},
        {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
    ]
