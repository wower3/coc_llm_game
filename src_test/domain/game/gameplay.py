"""Player-safe processing status, separate from scenario progress and private work."""

from typing import Literal

from pydantic import model_serializer

from .contracts import Contract, RecordID, Text
from .turns import TurnView
from .continuation import ContinuationOffer


ProcessingStatus = Literal["not_queued", "queued", "running", "waiting", "succeeded", "failed", "cancelled"]


class CaseStatusView(Contract):
    status: Literal['open', 'closing', 'closed']


class TurnProcessing(Contract):
    director: ProcessingStatus
    narration: ProcessingStatus
    publication: ProcessingStatus
    needs_attention: bool


class PublicRoll(Contract):
    roll_id: RecordID
    label: Text
    value: int
    passed: bool | None = None
    level: Literal["critical", "extreme", "hard", "regular", "failure", "fumble"] | None = None
    loss: int | None = None


class GameTurnView(TurnView):
    processing: TurnProcessing
    public_rolls: tuple[PublicRoll, ...] = ()
    continuation: ContinuationOffer | None = None

    @model_serializer(mode="wrap")
    def preserve_legacy_view(self, handler):
        value = handler(self)
        if not self.public_rolls:
            value.pop("public_rolls", None)
        if self.continuation is None:
            value.pop("continuation", None)
        return value


class ActiveTurnView(Contract):
    busy: bool
    turn: GameTurnView | None
