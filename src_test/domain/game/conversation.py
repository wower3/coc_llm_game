"""Player-owned input history, separate from Keeper work and other players' commands."""
from typing import Annotated, Literal

from pydantic import Field

from .contracts import Contract, RecordID, Text, Version


class PlayerActionView(Contract):
    turn_id: RecordID
    command_id: RecordID
    character_id: RecordID
    name: Text
    text: Text
    base_state_version: Version
    submitted_at: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}$")]


class PlayerActionHistory(Contract):
    schema_version: Literal["player-actions-1"] = "player-actions-1"
    session_id: RecordID
    items: tuple[PlayerActionView, ...]
    next_offset: Version
    has_more: bool
