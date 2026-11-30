"""Read-only, audience-safe character dossier. No editable or GM state."""
from typing import Literal

from .contracts import Contract, RecordID, Text, Version
from .memory import KnowledgePage
from .room_state import Amount, CharacterSheet


class HeldItem(Contract):
    item_id: RecordID
    record_version: Version
    name: Text
    quantity: Amount


class InventoryPage(Contract):
    items: tuple[HeldItem, ...]
    next_cursor: RecordID | None = None


class CurrentScene(Contract):
    location_id: RecordID
    name: Text


class DossierView(Contract):
    schema_version: Literal["character-dossier-1"] = "character-dossier-1"
    session_id: RecordID
    character_id: RecordID
    state_version: Version
    record_version: Version
    sheet: CharacterSheet
    current_scene: CurrentScene | None = None
    inventory: InventoryPage
    knowledge: KnowledgePage
