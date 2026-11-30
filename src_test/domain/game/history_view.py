"""Visible immutable history; reading it neither offers nor acknowledges delivery."""
from typing import Literal
from .contracts import Contract,RecordID,Version
from .feed import FeedPayload


class HistoryMessage(Contract):
    message_id: RecordID
    event: Literal['narration']='narration'
    payload: FeedPayload


class HistoryPage(Contract):
    schema_version: Literal['history-page-1']='history-page-1'
    session_id: RecordID
    state_version: Version
    items: tuple[HistoryMessage,...]
    cursor: RecordID|None
    has_more: bool
