"""Audience-safe presentation facts, independent of immutable narration messages."""
from typing import Annotated, Literal
from pydantic import Field
from .contracts import Contract, RecordID, Version


class DiceReveal(Contract):
    kind: Literal["dice"] = "dice"
    effect_id: RecordID
    check_id: RecordID
    check_kind: Literal["dice", "percentile", "sanity", "magic_spend"]
    value: int = Field(strict=True)
    level: Literal["critical", "extreme", "hard", "regular", "failure", "fumble"] | None = None
    loss: Version | None = None


class KnowledgeReveal(Contract):
    kind: Literal["knowledge"] = "knowledge"
    effect_id: RecordID
    knowledge_id: RecordID
    category: Literal["observation", "npc_statement", "player_hypothesis", "rule_result", "world_change", "mixed"]


class SceneReveal(Contract):
    kind: Literal["scene"] = "scene"
    effect_id: RecordID
    resource_id: Literal["archive-night", "archive-interior"]


Effect = Annotated[DiceReveal | KnowledgeReveal | SceneReveal, Field(discriminator="kind")]


class PresentationView(Contract):
    schema_version: Literal["presentation-1"] = "presentation-1"
    session_id: RecordID
    character_id: RecordID
    message_id: RecordID
    turn_id: RecordID
    state_version: Version
    effects: Annotated[tuple[Effect, ...], Field(max_length=97)]
