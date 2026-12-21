"""Current room entry projection, without scenario or Keeper material."""
from typing import Literal
from pydantic import model_validator
from .contracts import Contract
from .access import CharacterControl, Member
from .opening import OpeningStatus
from .storage import SessionRecord
from .gameplay import CaseStatusView


class EntryView(Contract):
    schema_version: Literal["entry-view-2"] = "entry-view-2"
    session: SessionRecord
    controls: tuple[CharacterControl, ...]
    members: tuple[Member, ...]
    opening: OpeningStatus
    case_status: CaseStatusView

    @model_validator(mode="after")
    def one_scope(self):
        if (self.opening.session_id != self.session.session_id
                or self.opening.current_state_version != self.session.state_version
                or any(row.session_id != self.session.session_id for row in (*self.controls,*self.members))):
            raise ValueError("entry snapshot scope disagrees")
        return self
