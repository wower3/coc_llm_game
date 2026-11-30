"""Opening-bound combat and SAN inputs and private settlement results."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from .contracts import Contract, DefinitionID, RecordID
from .room_state import Amount


Sources = Annotated[tuple[DefinitionID, ...], Field(min_length=1, max_length=16)]
Expression = Annotated[str, Field(min_length=1, max_length=128)]
Positive = Annotated[int, Field(strict=True, ge=1)]
SkillValue = Annotated[int, Field(strict=True, ge=1, le=100)]


class InvestigatorRules(Contract):
    character_id: RecordID
    max_hp: Positive
    brawl: DefinitionID
    dodge: DefinitionID
    constitution: DefinitionID
    intelligence: DefinitionID


class FirearmRules(Contract):
    item_id: RecordID
    skill: DefinitionID
    damage: Expression


class DuelRules(Contract):
    id: DefinitionID
    character_id: RecordID
    npc_id: RecordID
    npc_hp: Positive
    npc_dodge: SkillValue
    npc_claw: SkillValue
    fist_damage: Expression
    claw_damage: Expression
    firearm: FirearmRules | None = None
    fist_knockout_at: Positive | None = None
    npc_zero_hp: Literal["dead", "unconscious"]
    investigator_first: bool = Field(strict=True)
    cover_forfeits_attack: bool = Field(strict=True)
    fight_back_deals_damage: bool = Field(strict=True)
    source_refs: Sources

    @model_validator(mode="after")
    def knockout_before_zero(self):
        if self.fist_knockout_at is not None and self.fist_knockout_at >= self.npc_hp:
            raise ValueError("fist knockout must precede zero HP")
        return self


class CheckedSanLoss(Contract):
    kind: Literal["checked"] = "checked"
    success: Expression
    failure: Expression


class FixedSanLoss(Contract):
    kind: Literal["fixed"] = "fixed"
    expression: Expression


class SanCause(Contract):
    id: DefinitionID
    exposure_groups: Annotated[tuple[DefinitionID, ...], Field(min_length=1, max_length=8)]
    loss: Annotated[CheckedSanLoss | FixedSanLoss, Field(discriminator="kind")]
    bout: Literal["scream", "keeper_choice"]
    source_refs: Sources

    @model_validator(mode="after")
    def distinct_exposures(self):
        if len(self.exposure_groups) != len(set(self.exposure_groups)):
            raise ValueError("duplicate SAN exposure group")
        return self


class EncounterOpening(Contract):
    investigators: Annotated[tuple[InvestigatorRules, ...], Field(min_length=1, max_length=8)]
    duels: Annotated[tuple[DuelRules, ...], Field(max_length=50)] = ()
    sanity_causes: Annotated[tuple[SanCause, ...], Field(max_length=50)] = ()

    @model_validator(mode="after")
    def unique_bindings(self):
        characters = {actor.character_id for actor in self.investigators}
        if len(characters) != len(self.investigators):
            raise ValueError("duplicate investigator")
        for ids in ([duel.id for duel in self.duels], [duel.npc_id for duel in self.duels],
                    [cause.id for cause in self.sanity_causes]):
            if len(ids) != len(set(ids)):
                raise ValueError("duplicate encounter binding")
        if any(duel.character_id not in characters for duel in self.duels):
            raise ValueError("duel requires a configured investigator")
        return self


class InsanityEpisode(Contract):
    cause_id: DefinitionID
    until_elapsed: Amount
    bout: Literal["scream", "keeper_choice"]
    bout_until_round: Amount


class InvestigatorEncounter(Contract):
    round: Positive = 1
    last_attack_round: Amount = 0
    injury: Literal["active", "unconscious", "dying", "dead"] = "active"
    major_wound: bool = Field(default=False, strict=True)
    dying_check_round: Positive | None = None
    exposures: tuple[DefinitionID, ...] = ()
    insanity: InsanityEpisode | None = None


class DuelState(Contract):
    npc_hp: Amount
    npc_status: Literal["active", "unconscious", "dead"] = "active"
    fists_only: bool = Field(default=True, strict=True)
    opened: bool = Field(default=False, strict=True)
    last_npc_attack_round: Amount = 0
    npc_cover_debt: bool = Field(default=False, strict=True)


class EncounterState(Contract):
    record_type: Literal["encounter_state"] = "encounter_state"
    investigators: dict[RecordID, InvestigatorEncounter]
    duels: dict[DefinitionID, DuelState]

    @classmethod
    def initial(cls, opening):
        return cls(
            investigators={actor.character_id: InvestigatorEncounter() for actor in opening.investigators},
            duels={duel.id: DuelState(npc_hp=duel.npc_hp) for duel in opening.duels},
        )


class CombatPlan(Contract):
    kind: Literal["combat_exchange"] = "combat_exchange"
    duel_id: DefinitionID
    initiator: Literal["investigator", "npc"]
    attack: Literal["fist", "claw", "firearm"]
    response: Literal["dodge", "fight_back", "cover", "none"]


class CauseSanityPlan(Contract):
    kind: Literal["cause_sanity"] = "cause_sanity"
    cause_id: DefinitionID


class AdvanceRoundPlan(Contract):
    kind: Literal["advance_combat_round"] = "advance_combat_round"


ENCOUNTER_PLANS = (CombatPlan, CauseSanityPlan, AdvanceRoundPlan)


class EncounterEffect(Contract):
    before_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    investigator: InvestigatorEncounter
    duel_id: DefinitionID | None = None
    duel: DuelState | None = None
    damage_by: Literal["attacker", "defender", "none"] | None = None
    attack_forfeited: bool = Field(default=False, strict=True)
