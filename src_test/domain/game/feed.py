"""Public feed contracts and private receipt digests; never GM event payloads."""

from typing import Annotated, Literal

from pydantic import Field, SecretStr, model_validator

from .contracts import Contract, RecordID, Version


class FeedConflict(RuntimeError):
    pass


class FeedPayload(Contract):
    schema_version: Literal["narration-message-1"]
    turn_id: RecordID
    state_version: Version
    text: Annotated[str, Field(min_length=1, max_length=20000)]


class FeedMessage(Contract):
    message_id: RecordID
    event: Literal["narration"] = "narration"
    payload: FeedPayload
    receipt_token: Annotated[str, Field(min_length=32, max_length=128)] | None = Field(default=None, repr=False)
    reception: Literal["awaiting_ack", "acknowledged"]


class FeedPage(Contract):
    schema_version: Literal["feed-page-1"] = "feed-page-1"
    items: tuple[FeedMessage, ...]
    cursor: RecordID | None
    has_more: bool


class FeedAcknowledgement(Contract):
    receipt_token: Annotated[SecretStr, Field(min_length=32, max_length=128)]


class FeedAcknowledged(Contract):
    message_id: RecordID
    reception: Literal["acknowledged"] = "acknowledged"


class DeliveryState(Contract):
    """Private, persisted hashes only. Tokens are never saved in plaintext."""
    schema_version: Literal["feed-delivery-1"] = "feed-delivery-1"
    session_id: RecordID
    message_id: RecordID
    user_id: RecordID
    turn_id: RecordID
    message_hash: RecordID
    offered_digests: Annotated[tuple[RecordID, ...], Field(max_length=8)] = ()
    acknowledged_digest: RecordID | None = None
    acknowledged_at: Version | None = None

    @model_validator(mode="after")
    def reception_matches(self):
        if (self.acknowledged_digest is None) != (self.acknowledged_at is None):
            raise ValueError("acknowledgement needs a digest and timestamp")
        return self
