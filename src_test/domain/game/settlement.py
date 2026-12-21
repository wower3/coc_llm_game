"""Ordered, review-bound settlement contracts, never player write commands."""

from hashlib import sha256
from typing import Annotated, Literal, Protocol

from pydantic import Field, JsonValue, model_serializer, model_validator

from .checks import CheckRecord
from .contracts import Contract, DefinitionID, Evidence, EvidenceReference, ProgressSnapshot, RecordID, Text, Version, SceneSnapshot
from .memory import KnowledgeInput, OccurrenceInput, ProgressRevisionInput
from .room_state import Amount, ItemHolder
from .storage import GameEventRecord, StateRecord
from .capabilities import AdvanceTime, TransferCash, TransferQuantity, SetCondition
from .turns import TurnRecord
from src_test.domain.scenario.preparation import digest
from src_test.domain.scenario.releases import ConfirmedScenario, PDFRoomTrialBundle, PDFTrialBundle, SceneTrialBundle
from src_test.domain.scenario.session_copy import SessionScenarioCopy


class SettlementConflict(RuntimeError):
    pass


class ConstraintViolation(SettlementConflict):
    def __init__(self, code, reference=None):
        self.code, self.reference = code, reference
        super().__init__(code)


class ReviewRequired(SettlementConflict):
    pass


class ReviewRejected(SettlementConflict):
    pass


class RecordOccurrence(Contract):
    kind: Literal["record_occurrence"] = "record_occurrence"
    value: OccurrenceInput


class ReviseProgress(Contract):
    kind: Literal["revise_progress"] = "revise_progress"
    value: ProgressRevisionInput


class GrantKnowledge(Contract):
    kind: Literal["grant_knowledge"] = "grant_knowledge"
    value: KnowledgeInput


class MoveCharacter(Contract):
    kind: Literal["move_character"] = "move_character"
    character_id: RecordID
    from_location_id: DefinitionID | None
    to_location_id: DefinitionID
    evidence: Evidence


class TransferItem(Contract):
    kind: Literal["transfer_item"] = "transfer_item"
    item_id: RecordID
    expected_holder: ItemHolder
    destination: ItemHolder
    evidence: Evidence


class UpdateWorld(Contract):
    kind: Literal["update_world"] = "update_world"
    add_location_ids: tuple[DefinitionID, ...] = ()
    elapsed_minutes: Amount = 0
    variables: dict[DefinitionID, JsonValue] = Field(default_factory=dict)
    evidence: Evidence


class UpdateNPC(Contract):
    kind: Literal["update_npc"] = "update_npc"
    npc_id: RecordID
    location_id: DefinitionID | None
    conditions: tuple[Text, ...]
    variables: dict[DefinitionID, JsonValue] = Field(default_factory=dict)
    evidence: Evidence


Number = Annotated[int, Field(strict=True)] | Annotated[float, Field(strict=True, allow_inf_nan=False)]


class ModifyValue(Contract):
    """An existing gameplay number, resolved and calculated by the server."""
    kind: Literal["modify_value"] = "modify_value"
    target_kind: Literal["character", "npc", "inventory", "world"]
    target_id: RecordID
    field: RecordID
    operation: Literal["add", "set"]
    amount: Number
    before: Number
    after: Number
    reason: Annotated[Text, Field(max_length=300)]
    evidence: Evidence


Step = Annotated[RecordOccurrence | ReviseProgress | GrantKnowledge | MoveCharacter
                 | TransferItem | UpdateWorld | UpdateNPC | ModifyValue | AdvanceTime | TransferCash
                 | TransferQuantity | SetCondition, Field(discriminator="kind")]


class ApprovedDisclosure(Contract):
    text: Text
    character_ids: Annotated[tuple[RecordID, ...], Field(min_length=1)]
    source_event_ids: tuple[RecordID, ...] = ()
    context_basis: Literal["current_turn"] | None = None

    @model_serializer(mode="wrap")
    def stable_legacy_shape(self, handler):
        value = handler(self)
        if self.context_basis is None:
            value.pop("context_basis", None)
        return value

    @model_validator(mode="after")
    def unique_references(self):
        if bool(self.source_event_ids) == (self.context_basis is not None):
            raise ValueError("disclosure needs either actual occurrences or current-turn reply context")
        if len(self.character_ids) != len(set(self.character_ids)) or len(self.source_event_ids) != len(set(self.source_event_ids)):
            raise ValueError("duplicate disclosure audience or source")
        return self


class InvestigatorValueEvidence(Contract):
    """A scoped read result captured by the Harness for this turn's review."""

    character_id: RecordID
    field_kind: Literal["skill", "attribute"]
    key: DefinitionID
    text: Annotated[Text, Field(max_length=300)]

    @property
    def ref(self):
        return "value-read-" + digest(self.model_dump(mode="json"))


class SettlementProposal(Contract):
    proposal_id: RecordID
    expected_state_version: Version
    # Exact persisted order. An earlier result cannot silently be dropped.
    check_ids: Annotated[tuple[RecordID, ...], Field(max_length=64)] = ()
    steps: Annotated[tuple[Step, ...], Field(max_length=64)] = ()
    disclosures: Annotated[tuple[ApprovedDisclosure, ...], Field(max_length=32)] = ()
    action_label: Annotated[Text, Field(max_length=300)] | None = None
    fact_summary: Annotated[Text, Field(max_length=700)] | None = None
    # Director's own declaration that this turn ends the case. Zero is dropped from
    # serialisation so receipts written before the flag existed keep the same hash.
    combat: bool = Field(default=False, strict=True, exclude_if=lambda value: not value)
    ending_flag: int = Field(default=0, ge=0, le=1, exclude_if=lambda value: not value)
    scene_path: tuple[DefinitionID, ...] = Field(default=(), max_length=64, exclude_if=lambda value: not value)
    shared_evidence: Annotated[tuple[EvidenceReference, ...], Field(max_length=32)] = ()
    investigator_value_evidence: tuple[InvestigatorValueEvidence, ...] = ()

    @model_serializer(mode="wrap")
    def stable_proposal_shape(self, handler):
        value = handler(self)
        if self.action_label is None:
            value.pop("action_label", None)
        if self.fact_summary is None:
            value.pop("fact_summary", None)
        if not self.shared_evidence:
            value.pop("shared_evidence", None)
        if not self.investigator_value_evidence:
            value.pop("investigator_value_evidence", None)
        return value

    @model_validator(mode="after")
    def unique_ids(self):
        if self.combat and self.ending_flag:
            raise ValueError("不能同时申请战斗和结案")
        event_ids, knowledge_ids = [], []
        for step in self.steps:
            if isinstance(step, RecordOccurrence):
                event_ids.append(step.value.event_id)
            elif isinstance(step, ReviseProgress):
                event_ids.append(step.value.revision_id)
            elif isinstance(step, GrantKnowledge):
                knowledge_ids.append(step.value.knowledge_id)
        if len(event_ids) != len(set(event_ids)) or len(knowledge_ids) != len(set(knowledge_ids)):
            raise ValueError("duplicate operation ID")
        if len(self.check_ids) != len(set(self.check_ids)):
            raise ValueError("duplicate calculation ID")
        return self

    @property
    def content_hash(self):
        return digest(self.model_dump(mode="json"))


class SettlementReviewContext(Contract):
    session_id: RecordID
    release_id: RecordID
    bundle_hash: RecordID
    proposal_hash: RecordID
    turn: TurnRecord
    scenario: ConfirmedScenario | PDFRoomTrialBundle | PDFTrialBundle | SceneTrialBundle
    progress: ProgressSnapshot | SceneSnapshot
    scene_copy: SessionScenarioCopy | None = Field(default=None, exclude_if=lambda value: value is None)
    history: tuple[GameEventRecord, ...]
    checks: tuple[CheckRecord, ...]
    states: tuple[StateRecord, ...]

    @property
    def request_hash(self):
        return digest(self.model_dump(mode="json"))


class SettlementReviewDecision(Contract):
    # Returned by a trusted server adapter, never read from proposal JSON.
    review_id: RecordID
    request_hash: RecordID
    verdict: Literal["approve", "revise", "reject"]
    reason: Text


class SettlementReviewer(Protocol):
    def review(self, context: SettlementReviewContext, proposal: SettlementProposal) -> SettlementReviewDecision: ...


class SettlementReceipt(Contract):
    record_type: Literal["settlement_receipt"] = "settlement_receipt"
    schema_version: Literal["settlement-1"] = "settlement-1"
    receipt_id: RecordID
    session_id: RecordID
    turn_id: RecordID
    user_id: RecordID
    character_id: RecordID
    release_id: RecordID
    bundle_hash: RecordID
    state_version: Version
    proposal_hash: RecordID
    review: SettlementReviewDecision
    proposal: SettlementProposal

    @model_validator(mode="after")
    def approved_content(self):
        if self.proposal_hash != self.proposal.content_hash or self.review.verdict != "approve":
            raise ValueError("receipt must bind approved proposal")
        if self.state_version != self.proposal.expected_state_version + 1:
            raise ValueError("settlement advances the room exactly once")
        return self


class NarrationInput(Contract):
    receipt_id: RecordID
    session_id: RecordID
    turn_id: RecordID
    state_version: Version
    disclosures: tuple[ApprovedDisclosure, ...]


def receipt_id(session_id, turn_id):
    return "settlement-" + sha256((session_id + "\0" + turn_id).encode()).hexdigest()


def receipt_from_record(row):
    if row is None:
        return None
    receipt = SettlementReceipt.model_validate(row.payload)
    if (row.session_id, row.turn_id, row.event_id, row.state_version, row.category, row.definition_id) != (
            receipt.session_id, receipt.turn_id, receipt.receipt_id, receipt.state_version, "world_change", None):
        raise SettlementConflict("settlement receipt columns disagree")
    return receipt
