"""Pure CoC rule primitives, separate from narrative and runtime authority.

Callers must later bind these inputs to saved, trusted rolls and room snapshots.
This module neither rolls dice nor reads/writes state or chooses a plot event.
Source and intentionally excluded rules: docs/E005_模组规则施工说明.md.
"""

from typing import Annotated, Literal

from pydantic import Field

from src_test.domain.game.contracts import Contract
from .trusted import success_level


PRIMITIVES_VERSION = "coc7-primitives-1"
Level = Literal["critical", "extreme", "hard", "regular", "failure", "fumble"]
# Failure and fumble cannot win a damaging attack against another failed roll.
_SUCCESS_RANK = {"critical": 4, "extreme": 3, "hard": 2, "regular": 1,
                 "failure": 0, "fumble": 0}


class PercentileRoll(Contract):
    """A narrow 0..100 target range; no client-supplied success classification."""
    value: Annotated[int, Field(strict=True, ge=1, le=100)]
    target: Annotated[int, Field(strict=True, ge=0, le=100)]

    @property
    def level(self) -> Level:
        return success_level(self.value, self.target)

    @property
    def succeeds(self) -> bool:
        return _SUCCESS_RANK[self.level] > 0


class MeleeInput(Contract):
    attacker: PercentileRoll
    defender: PercentileRoll
    response: Literal["dodge", "fight_back"]


class MeleeOutcome(Contract):
    primitive_version: Literal["coc7-primitives-1"] = PRIMITIVES_VERSION
    attacker_level: Level
    defender_level: Level
    damage_by: Literal["attacker", "defender", "none"]
    reason: Literal["attacker_beats_dodge", "dodge_prevents_hit",
                    "attacker_wins_fight_back", "defender_wins_fight_back",
                    "neither_attack_succeeds"]
    fumble_sides: tuple[Literal["attacker", "defender"], ...] = ()


def resolve_melee(request: MeleeInput) -> MeleeOutcome:
    request = MeleeInput.model_validate(request.model_dump(mode="json"))
    attack_level, defend_level = request.attacker.level, request.defender.level
    attack_rank, defend_rank = _SUCCESS_RANK[attack_level], _SUCCESS_RANK[defend_level]
    if request.response == "dodge":
        if attack_rank and attack_rank > defend_rank:
            damage_by, reason = "attacker", "attacker_beats_dodge"
        elif attack_rank:
            damage_by, reason = "none", "dodge_prevents_hit"
        else:
            damage_by, reason = "none", "neither_attack_succeeds"
    elif attack_rank and attack_rank >= defend_rank:
        damage_by, reason = "attacker", "attacker_wins_fight_back"
    elif defend_rank and defend_rank > attack_rank:
        damage_by, reason = "defender", "defender_wins_fight_back"
    else:
        damage_by, reason = "none", "neither_attack_succeeds"
    return MeleeOutcome(attacker_level=attack_level, defender_level=defend_level,
        damage_by=damage_by, reason=reason,
        fumble_sides=tuple(side for side, level in (("attacker", attack_level),
            ("defender", defend_level)) if level == "fumble"))


class CoverInput(Contract):
    # None means no attempt; even a failed attempt forfeits the next attack.
    dodge: PercentileRoll | None = None


class CoverOutcome(Contract):
    primitive_version: Literal["coc7-primitives-1"] = PRIMITIVES_VERSION
    shot_penalty_dice: Annotated[int, Field(strict=True, ge=0, le=1)]
    forfeits_next_attack: bool = Field(strict=True)


def resolve_cover(request: CoverInput) -> CoverOutcome:
    request = CoverInput.model_validate(request.model_dump(mode="json"))
    attempted = request.dodge is not None
    return CoverOutcome(shot_penalty_dice=int(attempted and request.dodge.succeeds),
                        forfeits_next_attack=attempted)


class SanityFollowupInput(Contract):
    """One loss, not a sum of separate causes or an unverified SAN expression."""
    before: Annotated[int, Field(strict=True, ge=0, le=99)]
    loss: Annotated[int, Field(strict=True, ge=0)]
    intelligence: PercentileRoll | None = None


class SanityFollowupOutcome(Contract):
    primitive_version: Literal["coc7-primitives-1"] = PRIMITIVES_VERSION
    after: Annotated[int, Field(strict=True, ge=0, le=99)]
    actual_loss: Annotated[int, Field(strict=True, ge=0, le=99)]
    intelligence_required: bool = Field(strict=True)
    temporary_insanity: Literal["not_triggered", "intelligence_pending", "triggered", "avoided"]
    sanity_zero_review: bool = Field(strict=True)


def resolve_sanity_followup(request: SanityFollowupInput) -> SanityFollowupOutcome:
    request = SanityFollowupInput.model_validate(request.model_dump(mode="json"))
    after = max(0, request.before-request.loss)
    actual_loss = request.before-after
    required = actual_loss >= 5
    if not required and request.intelligence is not None:
        raise ValueError("this loss does not authorize an intelligence follow-up")
    if not required:
        status = "not_triggered"
    elif request.intelligence is None:
        status = "intelligence_pending"
    elif request.intelligence.succeeds:
        status = "triggered"
    else:
        status = "avoided"
    return SanityFollowupOutcome(after=after, actual_loss=actual_loss,
        intelligence_required=required, temporary_insanity=status, sanity_zero_review=after == 0)
