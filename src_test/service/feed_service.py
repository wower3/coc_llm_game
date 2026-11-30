"""Audience-safe replay with explicit client acknowledgements and atomic publication."""

import hmac
import secrets

from src_test.domain.game.access import AccessDenied
from src_test.domain.game.feed import (
    DeliveryState, FeedAcknowledged, FeedAcknowledgement, FeedConflict, FeedMessage, FeedPage,
)
from src_test.domain.game.history_view import HistoryMessage, HistoryPage
from src_test.domain.scenario.preparation import digest
from .feed_source import FeedSources
from .job_service import without_lease
from .session_service import SessionService


def delivery_id(message_id, user_id):
    return "delivery-" + digest([message_id, user_id])


def message_hash(message):
    return digest({"session_id":message.session_id, "message_id":message.message_id,
        "topic":message.topic, "payload":message.payload, "audience":message.audience})


class FeedService:
    def __init__(self, work_factory, *, max_scan_records=4000, read_work_factory=None):
        self.work_factory = work_factory
        self._read_factory = read_work_factory
        if type(max_scan_records) is not int or not 1 <= max_scan_records <= 20000:
            raise ValueError("invalid feed scan budget")
        self.max_scan_records = max_scan_records

    @property
    def read_factory(self):
        return self._read_factory or self.work_factory

    @staticmethod
    def _delivery(work, message, user_id):
        key = delivery_id(message.message_id, user_id)
        row = work.states.get(message.session_id, "feed", key, for_update=True)
        value = DeliveryState.model_validate(row.payload) if row else DeliveryState(session_id=message.session_id,
            message_id=message.message_id, user_id=user_id, turn_id=message.payload["turn_id"], message_hash=message_hash(message))
        if (value.session_id, value.message_id, value.user_id, value.turn_id, value.message_hash) != (
                message.session_id, message.message_id, user_id, message.payload["turn_id"], message_hash(message)):
            raise FeedConflict("delivery identity or content changed")
        return key, row, value

    @staticmethod
    def _save(work, key, row, value):
        return work.states.put(value.session_id, "feed", key, value.model_dump(mode="json"),
            expected_version=row.version if row else None)

    def _receipt(self, work, publication):
        digests = []
        for key,value in publication.input_refs.items():
            if not key.startswith("message_"):
                continue
            message = work.outbox.get(publication.session_id, value)
            if message is None or not message.audience:
                raise FeedConflict("publication message is missing")
            for user in message.audience:
                _, _, delivery = self._delivery(work, message, user)
                if delivery.acknowledged_digest is None:
                    return None
                digests.append([message.message_id, user, delivery.acknowledged_digest])
        if not digests:
            raise FeedConflict("publication has no recipients")
        return "feed-receipt-" + digest(sorted(digests))

    def _check_completion(self, work, source):
        if source.publication.status == "succeeded":
            receipt = self._receipt(work, source.publication)
            if receipt is None or source.publication.result_refs != {"delivery_receipt_id":receipt}:
                raise FeedConflict("publication has no matching client receipts")

    @staticmethod
    def _validate_page(after_id, limit):
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("feed limit must be between 1 and 20")
        if after_id is not None and (not isinstance(after_id, str) or not 1 <= len(after_id) <= 128):
            raise ValueError("invalid feed cursor")

    def _select_in(self, work, actor, session_id, after_id, limit):
        SessionService.require_member(work, actor, session_id)
        sources = None
        def resolve(message):
            nonlocal sources
            if sources is None:
                sources = FeedSources(work, session_id)
            source = sources.resolve(message, actor.user_id)
            self._check_completion(work, source)
            return source
        cursor, selected, scanned = 0, [], 0
        if after_id is not None:
            message = work.outbox.get(session_id, after_id)
            if message is None or actor.user_id not in message.audience or message.topic != "narration.ready":
                raise AccessDenied("access denied")
            resolve(message)
            cursor = message.sequence
        while len(selected) <= limit:
            rows = work.outbox.list(session_id, after_sequence=cursor, limit=100)
            for message in rows:
                scanned += 1
                if scanned > self.max_scan_records:
                    raise FeedConflict("feed scan budget exceeded")
                cursor = message.sequence
                if message.topic != "narration.ready" or actor.user_id not in message.audience:
                    continue
                try:
                    source = resolve(message)
                except AccessDenied:
                    # Old messages lose visibility when their character control is revoked.
                    continue
                selected.append(source)
                if len(selected) > limit:
                    break
            if len(selected) > limit or len(rows) < 100:
                break
        return selected

    def _offer_in(self, work, actor, session_id, source):
        key, row, delivery = self._delivery(work, source.message, actor.user_id)
        token = None
        if delivery.acknowledged_digest is None:
            token = secrets.token_urlsafe(32)
            delivery = delivery.model_copy(update={"offered_digests":(*delivery.offered_digests, digest(token))[-8:]})
            self._save(work, key, row, delivery)
            job = work.jobs.get(session_id, source.publication.job_id)
            if job.status == "queued":
                work.jobs.save(without_lease(job, "waiting", checkpoint_refs={"feed_protocol":"feed-1"}),
                    expected_revision=job.revision)
        return FeedMessage(message_id=source.message.message_id, payload=source.payload,
            receipt_token=token, reception="acknowledged" if delivery.acknowledged_digest else "awaiting_ack")

    def page(self, actor, session_id, *, after_id=None, limit=6):
        self._validate_page(after_id, limit)
        with self.work_factory() as work:
            selected=self._select_in(work, actor, session_id, after_id, limit)
            result=tuple(self._offer_in(work, actor, session_id, source) for source in selected[:limit])
            work.commit()
            return FeedPage(items=result,cursor=result[-1].message_id if result else after_id,has_more=len(selected)>limit)

    def history(self, actor, session_id, *, after_id=None, limit=20):
        self._validate_page(after_id, limit)
        with self.read_factory() as work:
            selected=self._select_in(work, actor, session_id, after_id, limit)
            session=work.sessions.get(session_id)
            items=tuple(HistoryMessage(message_id=source.message.message_id,payload=source.payload) for source in selected[:limit])
            return HistoryPage(session_id=session_id,state_version=session.state_version,items=items,
                cursor=items[-1].message_id if items else after_id,has_more=len(selected)>limit)

    def offer(self, actor, session_id, message_id):
        # Snapshot reads confer no mutation authority. Revalidate everything here.
        with self.work_factory() as work:
            SessionService.require_member(work,actor,session_id)
            message=work.outbox.get(session_id,message_id)
            if message is None or actor.user_id not in message.audience:
                raise AccessDenied("access denied")
            source=FeedSources(work,session_id).resolve(message,actor.user_id)
            self._check_completion(work,source)
            result=self._offer_in(work,actor,session_id,source)
            work.commit()
            return result

    def revalidate(self, actor, session_id, message_id):
        """Recheck every emitted SSE item without holding a transaction over a yield."""
        with self.read_factory() as work:
            SessionService.require_member(work, actor, session_id)
            message = work.outbox.get(session_id, message_id)
            if message is None or actor.user_id not in message.audience:
                raise AccessDenied("access denied")
            source = FeedSources(work, session_id).resolve(message, actor.user_id)
            self._check_completion(work, source)

    def acknowledge(self, actor, session_id, message_id, request):
        request = FeedAcknowledgement.model_validate(request.model_dump())
        supplied = digest(request.receipt_token.get_secret_value())
        with self.work_factory() as work:
            try:
                SessionService.require_member(work, actor, session_id)
                message = work.outbox.get(session_id, message_id)
                if message is None or actor.user_id not in message.audience:
                    raise AccessDenied("access denied")
                source = FeedSources(work, session_id).resolve(message, actor.user_id)
                self._check_completion(work, source)
                key, row, delivery = self._delivery(work, message, actor.user_id)
                accepted = (*delivery.offered_digests, *((delivery.acknowledged_digest,) if delivery.acknowledged_digest else ()))
                if row is None or not any(hmac.compare_digest(supplied, offered) for offered in accepted):
                    raise AccessDenied("access denied")
                if delivery.acknowledged_digest is None:
                    delivery = delivery.model_copy(update={"acknowledged_digest":supplied, "acknowledged_at":work.jobs.now()})
                    self._save(work, key, row, delivery)
                publication = work.jobs.get(session_id, source.publication.job_id)
                receipt = self._receipt(work, publication)
                if receipt is not None and publication.status != "succeeded":
                    if publication.status != "waiting":
                        raise FeedConflict("publication is not waiting for client receipts")
                    for key,value in publication.input_refs.items():
                        if key.startswith("message_"):
                            work.outbox.mark_published(session_id, value)
                    work.jobs.save(without_lease(publication, "succeeded", result_refs={"delivery_receipt_id":receipt}),
                        expected_revision=publication.revision)
                work.commit()
                return FeedAcknowledged(message_id=message_id)
            except Exception:
                work.mark_rollback_only()
                raise
