"""Wire contracts separating untrusted commands, proposals and visible output.

These validate shape only. Evidence existence, authority, order and semantic
correctness must be checked by the application, repositories and review.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


RecordID = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
DefinitionID = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,95}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Version = Annotated[int, Field(strict=True, ge=0)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PlayerCommand(Contract):
    # Session and actor are resolved from the route and authenticated membership.
    command_id: RecordID
    expected_state_version: Version
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]


class EvidenceReference(Contract):
    kind: Literal["source_excerpt", "game_event", "check_result"]
    id: RecordID


Evidence = Annotated[tuple[EvidenceReference, ...], Field(min_length=1)]


class ActionProposal(Contract):
    kind: Literal["move", "observe", "search", "talk", "offer", "use", "wait", "attack", "custom"]
    target_entity_ids: tuple[DefinitionID, ...] = ()
    approach: Text


class FactProposal(Contract):
    category: Literal["observation", "npc_statement", "player_hypothesis", "world_change"]
    subject_entity_id: DefinitionID
    description: Text
    evidence: Evidence


class ProgressProposal(Contract):
    phase_id: DefinitionID
    event_definition_ids: tuple[DefinitionID, ...] = ()
    rationale: Text
    evidence: Evidence


class DirectorProposal(Contract):
    action: ActionProposal
    facts: tuple[FactProposal, ...] = ()
    progress: ProgressProposal | None = None
    proposed_disclosure: Text


class RecordedEvent(Contract):
    event_id: RecordID
    category: Literal["observation", "npc_statement", "player_hypothesis", "rule_result", "world_change"]
    description: Text


class ProgressSnapshot(Contract):
    """Internal repository projection, never accepted as a player's command."""
    session_id: RecordID
    scenario_id: DefinitionID
    scenario_version: Text
    state_version: Version
    confirmed_phase_id: DefinitionID
    confirmed_event_definition_ids: tuple[DefinitionID, ...] = ()
    recent_events: tuple[RecordedEvent, ...] = ()
    open_questions: tuple[Text, ...] = ()


class SceneSnapshot(Contract):
    """Actual event projection for scene mode, without a global phase."""
    session_id: RecordID
    scenario_id: DefinitionID
    scenario_version: Text
    state_version: Version
    confirmed_event_definition_ids: tuple[DefinitionID, ...] = ()
    recent_events: tuple[RecordedEvent, ...] = ()
    open_questions: tuple[Text, ...] = ()


class ProgressAssessment(Contract):
    confirmed_phase_id: DefinitionID
    current_step_summary: Text
    assessment: Literal["continue_current", "propose_transition", "correct_drift", "need_more_evidence"]
    suggested_phase_id: DefinitionID | None = None
    supporting_event_ids: tuple[RecordID, ...] = ()
    source_excerpt_ids: tuple[DefinitionID, ...] = ()
    missing_information: tuple[Text, ...] = ()
    explanation: Text

    @model_validator(mode="after")
    def transition_has_target(self) -> "ProgressAssessment":
        if self.assessment in {"propose_transition", "correct_drift"} and self.suggested_phase_id is None:
            raise ValueError("transition or correction proposal needs a target phase")
        return self


class NarrationReady(Contract):
    type: Literal["narration.ready"]
    text: Text


class ClueRevealed(Contract):
    type: Literal["clue.revealed"]
    knowledge_id: RecordID
    category: Literal["observation", "npc_statement", "player_hypothesis"]
    text: Text
    source_event_ids: Annotated[tuple[RecordID, ...], Field(min_length=1)]


class CheckRequested(Contract):
    type: Literal["check.requested"]
    request_id: RecordID
    public_description: Text


class CheckResolved(Contract):
    # Only for a publicly visible percentile result. Hidden checks use another projection.
    type: Literal["check.resolved"]
    request_id: RecordID
    dice_value: Annotated[int, Field(strict=True, ge=1, le=100)]
    result_label: Text


class TurnStatus(Contract):
    type: Literal["turn.status"]
    status: Literal["accepted", "processing", "waiting_input", "completed", "failed"]
    message: Text


class TurnAccepted(Contract):
    type: Literal["turn.accepted"]


class TurnFailed(Contract):
    type: Literal["turn.failed"]
    code: Literal["conflict", "invalid_input", "temporary_error", "requires_input"]
    public_message: Text


class StateUpdated(Contract):
    # A notification to fetch the authenticated view, not an internal DB row.
    type: Literal["state.updated"]
    changed_entity_ids: Annotated[tuple[RecordID, ...], Field(min_length=1)]
    sections: Annotated[
        tuple[Literal["character", "inventory", "knowledge", "world"], ...],
        Field(min_length=1),
    ]


class SceneChanged(Contract):
    type: Literal["scene.changed"]
    location_id: DefinitionID
    scene_asset_id: DefinitionID | None = None
    public_description: Text


class VisibleEvent(Contract):
    event_id: RecordID
    turn_id: RecordID
    state_version: Version
    payload: Annotated[
        NarrationReady | ClueRevealed | CheckRequested | CheckResolved | TurnStatus
        | TurnAccepted | TurnFailed | StateUpdated | SceneChanged,
        Field(discriminator="type"),
    ]
