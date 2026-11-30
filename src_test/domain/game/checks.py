"""Trusted calculation requests/results, never player-supplied outcomes."""

from typing import Annotated, Literal, Protocol

from pydantic import Field, StrictBool, model_validator, model_serializer

from .contracts import Contract, DefinitionID, RecordID, Version
from .encounter_rules import AdvanceRoundPlan, CauseSanityPlan, CombatPlan, EncounterEffect
from .rewards import RewardEffect, RewardPlan
from .room_state import Amount
from .turns import TurnUnitOfWork


RULES_VERSION = "coc7-basic-1"


class FieldReference(Contract):
    kind: Literal["attribute", "skill", "luck"]
    key: DefinitionID


class DicePlan(Contract):
    kind: Literal["dice"]
    expression: Annotated[str, Field(min_length=1, max_length=128)]


class PercentilePlan(Contract):
    kind: Literal["percentile"]
    field: FieldReference
    difficulty: Literal["regular", "hard", "extreme"] = "regular"
    bonus: Annotated[int, Field(strict=True, ge=0, le=2)] = 0
    penalty: Annotated[int, Field(strict=True, ge=0, le=2)] = 0


class SanityPlan(Contract):
    kind: Literal["sanity"]
    success_loss: Annotated[str, Field(min_length=1, max_length=128)]
    failure_loss: Annotated[str, Field(min_length=1, max_length=128)]


class MagicSpendPlan(Contract):
    kind: Literal["magic_spend"]
    points: Amount


Plan = Annotated[
    DicePlan | PercentilePlan | SanityPlan | MagicSpendPlan | CombatPlan | CauseSanityPlan | AdvanceRoundPlan | RewardPlan,
    Field(discriminator="kind"),
]


class CheckRequest(Contract):
    # Issued by the server/Harness for one logical action; not model-selected.
    action_id: RecordID
    plan: Plan
    hidden: StrictBool = False
    confirmation_request_id: RecordID | None = None
    opportunity_id: DefinitionID | None = None
    hidden_rule: DefinitionID | None = None

    @model_serializer(mode='wrap')
    def stable_legacy_shape(self, handler):
        value=handler(self)
        if self.opportunity_id is None:value.pop('opportunity_id',None)
        if self.hidden_rule is None:value.pop('hidden_rule',None)
        return value


class ResourceEffect(Contract):
    resource: Literal["sanity", "magic_points", "hit_points"]
    before: Amount
    after: Amount

    @model_validator(mode="after")
    def debit_only(self):
        if self.after > self.before:
            raise ValueError("this rules profile only debits resources")
        return self


class DieGroup(Contract):
    sign: Literal[-1, 1]
    faces: Annotated[int, Field(strict=True, ge=1, le=1000)]
    values: tuple[Amount, ...]


class SavedRoll(Contract):
    value: int = Field(strict=True)
    dice: tuple[DieGroup, ...] = ()
    units: Annotated[int, Field(strict=True, ge=0, le=9)] | None = None
    tens: tuple[Amount, ...] = ()
    candidates: tuple[Amount, ...] = ()
    target: Amount | None = None
    threshold: Amount | None = None
    level: Literal["critical", "extreme", "hard", "regular", "failure", "fumble"] | None = None
    passed: StrictBool | None = None


class CheckOutcome(SavedRoll):
    effect: ResourceEffect | None = None
    loss: Amount | None = None
    loss_maximized: StrictBool = False
    followups: tuple[Literal["intelligence_check_needed", "sanity_zero_review"], ...] = ()
    encounter: EncounterEffect | None = None
    related_rolls: dict[DefinitionID, SavedRoll] | None = None
    reward: RewardEffect | None = None

    @model_serializer(mode="wrap")
    def stable_legacy_shape(self, handler):
        value = handler(self)
        if self.encounter is None:
            value.pop("encounter", None)
        if self.related_rolls is None:
            value.pop("related_rolls", None)
        if self.reward is None:
            value.pop("reward", None)
        return value


class CheckRecord(Contract):
    session_id: RecordID
    turn_id: RecordID
    check_id: RecordID
    user_id: RecordID
    character_id: RecordID
    rules_version: Literal["coc7-basic-1"] = RULES_VERSION
    base_state_version: Version
    character_version: Version
    request: CheckRequest
    request_hash: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    outcome: CheckOutcome
    sequence: Version | None = None
    applied_state_version: Version | None = None


class CheckConflict(RuntimeError):
    pass


class UnsupportedRule(ValueError):
    pass


class PercentileTargetUnavailable(UnsupportedRule):
    def __init__(self, field, suggested_key=None):
        self.field = field
        self.suggested_key = suggested_key
        super().__init__("attribute or skill is missing or zero-valued")


class Checks(Protocol):
    def add(self, record: CheckRecord) -> CheckRecord: ...
    def get(self, session_id: str, check_id: str) -> CheckRecord | None: ...
    def by_action(self, session_id: str, turn_id: str, action_id: str) -> CheckRecord | None: ...
    def for_turn(self, session_id: str, turn_id: str) -> tuple[CheckRecord, ...]: ...
    def mark_applied(self, session_id: str, check_id: str, state_version: int) -> None: ...


class CheckUnitOfWork(TurnUnitOfWork, Protocol):
    checks: Checks
