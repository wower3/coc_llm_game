"""Source-bound rewards, distinct from narrative ending selection."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from .contracts import Contract, DefinitionID, RecordID
from .room_state import Amount


EventIDs = Annotated[tuple[DefinitionID, ...], Field(max_length=8)]
Points = Annotated[int, Field(strict=True, ge=1, le=99)]


class MythosGain(Contract):
    kind: Literal["mythos"] = "mythos"
    points: Points


class SanityRecovery(Contract):
    kind: Literal["sanity"] = "sanity"
    expression: str = Field(min_length=1, max_length=128)


class FeeDeduction(Contract):
    event_id: DefinitionID
    cents: Annotated[int, Field(strict=True, gt=0)]


class CashFee(Contract):
    kind: Literal["cash"] = "cash"
    from_account: DefinitionID
    cents: Annotated[int, Field(strict=True, gt=0)]
    deduction: FeeDeduction | None = None

    @model_validator(mode="after")
    def positive_payment(self):
        if self.deduction is not None and self.deduction.cents >= self.cents:
            raise ValueError("fee deduction must leave a positive payment")
        return self


class RewardPolicy(Contract):
    id: DefinitionID
    source_refs: Annotated[tuple[DefinitionID, ...], Field(min_length=1, max_length=16)]
    required_events: Annotated[EventIDs, Field(min_length=1)]
    disqualifying_events: EventIDs = ()
    requires_insanity: bool = Field(default=False, strict=True)
    required_exposure_group: DefinitionID | None = None
    effect: Annotated[MythosGain | SanityRecovery | CashFee, Field(discriminator="kind")]


class RewardInvestigator(Contract):
    character_id: RecordID
    mythos_skill: DefinitionID
    wallet: DefinitionID | None = None


class RewardOpening(Contract):
    investigators: Annotated[tuple[RewardInvestigator, ...], Field(min_length=1, max_length=8)]
    policies: Annotated[tuple[RewardPolicy, ...], Field(min_length=1, max_length=32)]
    unavailable_conditions: EventIDs = ()

    @model_validator(mode="after")
    def unique_bindings(self):
        if (len({a.character_id for a in self.investigators}) != len(self.investigators)
                or len({p.id for p in self.policies}) != len(self.policies)):
            raise ValueError("duplicate investigator or reward policy")
        return self


class RewardPlan(Contract):
    kind: Literal["claim_reward"] = "claim_reward"
    policy_id: DefinitionID


class ScoreChange(Contract):
    before: Amount
    after: Amount


class FeePayment(Contract):
    from_account: DefinitionID
    to_account: DefinitionID
    cents: Annotated[int, Field(strict=True, gt=0)]
    expected_from_cents: Amount
    expected_to_cents: Amount


class RewardEffect(Contract):
    policy_id: DefinitionID
    occurrence_ids: Annotated[tuple[RecordID, ...], Field(min_length=1, max_length=9)]
    mythos_skill: DefinitionID
    mythos: ScoreChange | None = None
    sanity: ScoreChange | None = None
    payment: FeePayment | None = None


class RewardReceipt(Contract):
    record_type: Literal["reward_receipt"] = "reward_receipt"
    character_id: RecordID
    check_id: RecordID
    effect: RewardEffect
