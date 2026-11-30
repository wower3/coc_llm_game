"""Finite authenticated SSE replay. Command submissions are never auto-retried."""

import json
import sqlite3
from urllib.parse import quote

import httpx
from pydantic import ValidationError

from src_test.domain.game.feed import FeedMessage, FeedAcknowledged
from src_test.domain.game.storage import SessionRecord
from src_test.domain.scenario.preparation import digest
from .feed_journal import scope_key
from .sse import ClientFeedError, RetryableFeedError, SSEDecoder


def record_id(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 128 or value.strip() != value
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ClientFeedError("feed_protocol_invalid")
    return value


class FeedClient:
    def __init__(self, client, *, token, session_id, journal, consume, sleeper, cancelled=lambda:False):
        self.client, self.token, self.room = client, token, record_id(session_id)
        self.journal, self.consume, self.sleeper, self.cancelled = journal, consume, sleeper, cancelled
        self.headers = {"Authorization":"Bearer "+token}
        self.path = "sessions/" + quote(self.room, safe="")

    @staticmethod
    def _status(response):
        if response.status_code in (401,403):
            raise ClientFeedError("feed_access_denied")
        if response.status_code in (429,500,502,503,504):
            raise RetryableFeedError("feed_service_unavailable")
        if response.status_code != 200:
            raise ClientFeedError("feed_request_rejected")

    def _cancel(self):
        if self.cancelled():
            raise ClientFeedError("feed_cancelled")

    def _message(self, frame, scope):
        try:
            raw = json.loads(frame.data)
            message = FeedMessage.model_validate(raw)
            if (set(raw) != {"message_id","event","payload","receipt_token","reception"}
                    or message.event != "narration" or not frame.explicit_id or record_id(frame.id) != message.message_id
                    or raw["message_id"] != message.message_id or raw["payload"] != message.payload.model_dump(mode="json")
                    or (message.reception == "awaiting_ack") != (message.receipt_token is not None)):
                raise ClientFeedError("feed_protocol_invalid")
            record_id(message.payload.turn_id)
            if message.payload.state_version > 2**53-1:
                raise ClientFeedError("feed_protocol_invalid")
        except (ValueError, TypeError, KeyError, ValidationError):
            raise ClientFeedError("feed_protocol_invalid") from None
        clean = {"message_id":message.message_id, "event":"narration", "payload":message.payload.model_dump(mode="json")}
        state = self.journal.stage(scope, message.message_id, digest(clean))
        if not state["handled"]:
            self._cancel()
            try:
                if self.consume(clean) is False:
                    raise ClientFeedError("feed_consumer_failed")
            except Exception:
                raise ClientFeedError("feed_consumer_failed") from None
            self.journal.handled(scope, message.message_id)
            self.delivered += 1
        self._cancel()
        if message.reception == "awaiting_ack":
            response = self.client.post(self.path + "/feed/" + quote(message.message_id, safe="") + "/ack",
                json={"receipt_token":message.receipt_token}, headers=self.headers)
            self._status(response)
            try:
                value = response.json()
            except ValueError:
                raise RetryableFeedError("feed_response_incomplete") from None
            try:
                acknowledged = FeedAcknowledged.model_validate(value)
                if acknowledged.message_id != message.message_id:
                    raise ClientFeedError("feed_protocol_invalid")
            except ValidationError:
                raise ClientFeedError("feed_protocol_invalid") from None
        self.journal.confirm(scope, message.message_id)
        return message.message_id

    def _batch(self, scope, *, limit):
        cursor = self.journal.cursor(scope)
        headers = {**self.headers, "Accept":"text/event-stream"}
        if cursor:
            headers["Last-Event-ID"] = record_id(cursor)
        decoder, last_id, end = SSEDecoder(), cursor, None
        def frames(items):
            nonlocal last_id, end
            for frame in items:
                self._cancel()
                if end is not None:
                    raise ClientFeedError("feed_after_end")
                if frame.event == "narration":
                    last_id = self._message(frame, scope)
                elif frame.event == "feed.end":
                    try:
                        value = json.loads(frame.data)
                        if (set(value) != {"cursor","has_more"} or type(value["has_more"]) is not bool
                                or value["cursor"] != last_id or value["has_more"] and last_id == cursor):
                            raise ValueError()
                        end = value
                    except (ValueError, TypeError):
                        raise ClientFeedError("feed_protocol_invalid") from None
                elif frame.event == "feed.closed":
                    raise ClientFeedError("feed_access_denied")
                elif frame.event == "feed.error":
                    raise RetryableFeedError("feed_service_unavailable")
                else:
                    raise ClientFeedError("feed_event_unknown")
        with self.client.stream("GET", self.path + "/events", params={"limit":limit}, headers=headers) as response:
            self._status(response)
            if response.headers.get("content-type", "").split(";",1)[0].strip() != "text/event-stream":
                raise ClientFeedError("feed_content_type_invalid")
            for chunk in response.iter_bytes():
                frames(decoder.push(chunk))
            frames(decoder.push(b"", final=True))
        if end is None:
            raise RetryableFeedError("feed_stream_incomplete")
        return end["has_more"]

    def run(self, *, watch=False, max_batches=50, max_retries=3, poll_seconds=1, limit=6):
        if (type(max_batches) is not int or not 1 <= max_batches <= 1000 or type(max_retries) is not int
                or not 0 <= max_retries <= 10 or type(limit) is not int or not 1 <= limit <= 20
                or type(poll_seconds) not in (int,float) or not 0 <= poll_seconds <= 60):
            raise ValueError("invalid finite feed policy")
        self._cancel()
        self.delivered = 0
        try:
            identity = self.client.get("auth/me", headers=self.headers)
            self._status(identity)
            identity_data = identity.json()
            if set(identity_data) != {"user_id"}:
                raise ClientFeedError("feed_protocol_invalid")
            user = record_id(identity_data["user_id"])
            room = self.client.get(self.path, headers=self.headers)
            self._status(room)
            if SessionRecord.model_validate(room.json()).session_id != self.room:
                raise ClientFeedError("feed_scope_mismatch")
            scope = scope_key(str(self.client.base_url), user, self.room)
            with self.journal.lock(scope):
                batches, retries = 0, 0
                while batches < max_batches:
                    self._cancel()
                    try:
                        more = self._batch(scope, limit=limit)
                        batches += 1
                    except (RetryableFeedError, httpx.HTTPError):
                        if retries >= max_retries:
                            raise ClientFeedError("feed_retries_exhausted") from None
                        self._cancel()
                        self.sleeper(min(0.25 * 2**retries, 4))
                        retries += 1
                        continue
                    if not watch and not more:
                        return {"status":"caught_up", "batches":batches, "retries":retries, "new_messages":self.delivered}
                    if not more:
                        self.sleeper(poll_seconds)
                return {"status":"batch_limit", "batches":batches, "retries":retries, "new_messages":self.delivered}
        except (OSError, sqlite3.Error):
            raise ClientFeedError("feed_journal_unavailable") from None
        except (httpx.HTTPError, ValueError, KeyError, TypeError, ValidationError):
            raise ClientFeedError("feed_request_failed") from None
