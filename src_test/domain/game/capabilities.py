"""Explicit opening capabilities and reviewed mechanical operations, not plots."""
from typing import Annotated, Literal
from pydantic import Field, model_serializer, model_validator
from .contracts import Contract, DefinitionID, Evidence, RecordID
from .checks import FieldReference
from .encounter_rules import EncounterOpening, EncounterState
from .rewards import RewardOpening, RewardReceipt
from .room_state import Amount, ItemHolder

Minute = Annotated[int, Field(strict=True, ge=0, le=1439)]
Positive = Annotated[int, Field(strict=True, ge=1, le=2147483647)]

class Clock(Contract):
    start_minute: Minute
    night_start: Minute
    night_end: Minute

    @model_validator(mode='after')
    def distinct_boundaries(self):
        if self.night_start == self.night_end:raise ValueError('night boundaries must differ')
        return self

    def period(self, elapsed, cadence):
        absolute = self.start_minute + elapsed
        day, minute = divmod(absolute,1440)
        if cadence == 'once':return 'once'
        if cadence == 'day':return f'day:{day}'
        if self.night_start > self.night_end:
            night = day if minute >= self.night_start else day-1 if minute < self.night_end else None
        else:
            night = day if self.night_start <= minute < self.night_end else None
        if night is None:raise GameplayError('opportunity_requires_night')
        return f'night:{night}'

class CashAccount(Contract):
    id: DefinitionID
    holder: ItemHolder
    currency: Literal['USD'] = 'USD'
    cents: Amount

class OpportunityPolicy(Contract):
    id: DefinitionID
    cadence: Literal['once','day','night']
    scope: Literal['character','party'] = 'character'
    limit: Annotated[int, Field(strict=True,ge=1,le=20)] = 1
    fields: Annotated[tuple[FieldReference,...],Field(min_length=1,max_length=10)]
    source_refs: Annotated[tuple[DefinitionID,...],Field(min_length=1,max_length=16)]

class GameplayOpening(Contract):
    clock: Clock
    accounts: Annotated[tuple[CashAccount,...],Field(max_length=50)] = ()
    opportunities: Annotated[tuple[OpportunityPolicy,...],Field(max_length=50)] = ()
    encounter: EncounterOpening | None = None
    rewards: RewardOpening | None = None

    @model_serializer(mode="wrap")
    def stable_legacy_shape(self, handler):
        value = handler(self)
        if self.encounter is None:
            value.pop("encounter", None)
        if self.rewards is None:
            value.pop("rewards", None)
        return value

    @model_validator(mode='after')
    def unique_ids(self):
        for values in (self.accounts,self.opportunities):
            if len({v.id for v in values}) != len(values):raise ValueError('duplicate capability identity')
        return self

class TimedCondition(Contract):
    subject: ItemHolder
    condition: DefinitionID
    until_elapsed: Amount

class GameplayState(GameplayOpening):
    record_type: Literal['gameplay_state'] = 'gameplay_state'
    timers: Annotated[tuple[TimedCondition,...],Field(max_length=100)] = ()

    @model_validator(mode='after')
    def unique_timers(self):
        keys=[(t.subject.kind,t.subject.id,t.condition) for t in self.timers]
        if len(keys)!=len(set(keys)):raise ValueError('duplicate timed condition')
        return self

class OpportunityUsage(Contract):
    record_type: Literal['opportunity_usage'] = 'opportunity_usage'
    policy_id: DefinitionID
    period: str = Field(min_length=1,max_length=100)
    actor_scope: RecordID
    check_ids: Annotated[tuple[RecordID,...],Field(min_length=1,max_length=20)]

class AdvanceTime(Contract):
    kind: Literal['advance_time'] = 'advance_time'
    expected_elapsed: Amount
    minutes: Positive
    evidence: Evidence

class TransferCash(Contract):
    kind: Literal['transfer_cash'] = 'transfer_cash'
    from_account: DefinitionID
    to_account: DefinitionID
    expected_from_cents: Amount
    expected_to_cents: Amount
    cents: Positive
    evidence: Evidence

class TransferQuantity(Contract):
    kind: Literal['transfer_quantity'] = 'transfer_quantity'
    item_id: RecordID
    expected_holder: ItemHolder
    expected_quantity: Amount
    quantity: Positive
    destination: ItemHolder
    new_item_id: RecordID
    evidence: Evidence

class SetCondition(Contract):
    kind: Literal['set_condition'] = 'set_condition'
    subject: ItemHolder
    condition: DefinitionID
    expected_present: bool = Field(strict=True)
    present: bool = Field(strict=True)
    until_elapsed: Amount | None = None
    evidence: Evidence

    @model_validator(mode='after')
    def valid_subject_and_expiry(self):
        if self.subject.kind == 'location':raise ValueError('conditions require a character or NPC')
        if not self.present and self.until_elapsed is not None:raise ValueError('removed condition cannot expire')
        return self

GAMEPLAY_STEPS = (AdvanceTime,TransferCash,TransferQuantity,SetCondition)

class GameplayError(ValueError):
    def __init__(self,code):
        self.code=code
        super().__init__(code)

def gameplay_record(payload):
    models = {"gameplay_state": GameplayState, "encounter_state": EncounterState, "reward_receipt": RewardReceipt,
              "opportunity_usage": OpportunityUsage}
    model = models.get(payload.get("record_type"), OpportunityUsage)
    return model.model_validate(payload)
