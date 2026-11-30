"""Authorized delivery is confirmed by the client, never by preparing output."""

from contextlib import contextmanager
from copy import deepcopy
import json
import unittest

from src_test.domain.game.access import AccessDenied
from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.feed import DeliveryState, FeedAcknowledgement, FeedConflict
from src_test.domain.game.storage import OutboxRecord
from src_test.service.feed_service import FeedService, delivery_id
from src_test.service.game_service import GameService
from src_test.service.harness.narration_runner import NarrationRunner, work_id
from src_test.service.job_service import JobService, job_id
from src_test.service.session_service import SessionService
from tests.director_fixtures import ScriptedDirectorModel
from tests.narration_fixtures import memory_context


def prepared(disclosures=None):
    db, owner, player, other, execution, receipt = memory_context(disclosures=disclosures)
    models = (ScriptedDirectorModel([]), ScriptedDirectorModel([]))
    result = NarrationRunner(db.work, *models).run(execution)
    assert result.status == "completed"
    assert [model.calls for model in models] == [0, 0]
    return db, owner, player, other, receipt


class FeedServiceTests(unittest.TestCase):
    def setUp(self):
        self.db, self.owner, self.player, self.other, self.receipt = prepared()
        self.feed = FeedService(self.db.work)

    def publication(self):
        with self.db.work() as work:
            return work.jobs.for_turn("room-a", self.receipt.turn_id, "publication")

    def page(self, actor=None, **options):
        return self.feed.page(actor or self.player, "room-a", **options)

    def ack(self, item, actor=None, token=None):
        return self.feed.acknowledge(actor or self.player, "room-a", item.message_id,
            FeedAcknowledgement(receipt_token=token or item.receipt_token))

    def test_page_contains_exact_approved_payload_and_no_gm_or_global_sequence(self):
        before = deepcopy(self.db.data)
        page = self.page()
        self.assertEqual(len(page.items), 1)
        item = page.items[0]
        self.assertEqual(item.payload.text, self.receipt.proposal.disclosures[0].text)
        self.assertEqual(item.reception, "awaiting_ack")
        self.assertEqual(page.cursor, item.message_id)
        self.assertFalse(page.has_more)
        raw = page.model_dump_json()
        for private in ("sequence", "audience", "character_ids", "receipt_id", "proposal_hash", "test-private", "evidence", "evaluations"):
            self.assertNotIn(private, raw)
        self.assertEqual(before["events"], self.db.data["events"])
        self.assertEqual(before["sessions"], self.db.data["sessions"])
        self.assertEqual(before["checks"], self.db.data["checks"])
        self.assertFalse(self.db.data["published"])
        self.assertEqual(self.publication().status, "waiting")
        self.assertNotIn(item.receipt_token, json.dumps([state.payload for state in self.db.data["states"].values()], ensure_ascii=False))

    def test_replay_uses_same_message_and_client_ack_is_idempotent(self):
        first, second = self.page().items[0], self.page().items[0]
        self.assertEqual(first.message_id, second.message_id)
        self.assertEqual(first.payload, second.payload)
        self.assertNotEqual(first.receipt_token, second.receipt_token)
        self.ack(first)
        done = deepcopy(self.db.data)
        self.ack(first)
        self.ack(second)
        self.assertEqual(self.db.data, done)
        self.assertEqual(self.publication().status, "succeeded")
        self.assertEqual(self.page().items[0].reception, "acknowledged")
        self.assertIsNone(self.page().items[0].receipt_token)
        with self.db.work() as work:
            self.assertEqual(work.outbox.pending("room-a"), ())

    def test_unoffered_or_wrong_receipt_is_rejected_without_side_effects(self):
        key = next(iter(self.db.data["outbox"].values())).message_id
        before = deepcopy(self.db.data)
        with self.assertRaises(AccessDenied):
            self.feed.acknowledge(self.player, "room-a", key, FeedAcknowledgement(receipt_token="x"*43))
        self.assertEqual(self.db.data, before)
        item = self.page().items[0]
        before = deepcopy(self.db.data)
        with self.assertRaises(AccessDenied):
            self.ack(item, token="wrong"*9)
        with self.assertRaises(AccessDenied):
            self.ack(item, actor=self.other)
        self.assertEqual(self.db.data, before)

    def test_next_director_waits_until_real_client_ack_not_page_generation(self):
        view = GameService(self.db.work).submit(self.player, "room-a", "actor-a", PlayerCommand(
            command_id="after-output", expected_state_version=self.receipt.state_version, message="继续问话。"))
        jobs = JobService(self.db.work)
        key = job_id("room-a", view.turn_id, "director")
        self.assertIsNone(jobs.claim("room-a", key, worker_id="before-read"))
        item = self.page().items[0]
        self.assertIsNone(jobs.claim("room-a", key, worker_id="before-ack"))
        self.assertIsNone(jobs.claim("room-a", self.publication().job_id, worker_id="not-a-receipt"))
        self.ack(item)
        self.assertIsNotNone(jobs.claim("room-a", key, worker_id="after-ack"))

    def test_private_shared_audiences_pagination_and_all_required_receipts(self):
        disclosures = [{"text":text,"character_ids":audience,"source_event_ids":["current-private-event-id"]}
            for text,audience in (("A 私密", ["actor-a"]), ("B 私密", ["actor-b"]), ("共同文本", ["actor-a","actor-b"]))]
        self.db, self.owner, self.player, self.other, self.receipt = prepared(disclosures)
        self.feed = FeedService(self.db.work)
        first = self.page(limit=1)
        self.assertTrue(first.has_more)
        second = self.page(after_id=first.cursor, limit=1)
        self.assertFalse(second.has_more)
        self.assertEqual({first.items[0].payload.text, second.items[0].payload.text}, {"A 私密", "共同文本"})
        for item in (*first.items, *second.items):
            self.ack(item)
        self.assertEqual(self.publication().status, "waiting")
        others = self.page(self.other).items
        self.assertEqual({item.payload.text for item in others}, {"B 私密", "共同文本"})
        for item in others:
            self.ack(item, actor=self.other)
        self.assertEqual(self.publication().status, "succeeded")
        with self.db.work() as work:
            self.assertEqual(work.outbox.pending("room-a"), ())

    def test_owner_other_room_and_hidden_cursor_cannot_acquire_private_message(self):
        item = self.page().items[0]
        self.assertEqual(self.page(self.owner).items, ())
        self.assertEqual(self.page(self.other).items, ())
        self.assertEqual(self.feed.page(self.player, "room-b").items, ())
        for actor in (self.owner, self.other):
            with self.assertRaises(AccessDenied):
                self.page(actor, after_id=item.message_id)
        with self.assertRaises(AccessDenied):
            self.feed.acknowledge(self.player, "room-b", item.message_id,
                FeedAcknowledgement(receipt_token=item.receipt_token))

    def test_control_transfer_does_not_transfer_old_private_history(self):
        item = self.page().items[0]
        SessionService(self.db.work).assign_character(self.owner, "room-a", "actor-a", self.other.user_id)
        self.assertEqual(self.page().items, ())
        self.assertEqual(self.page(self.other).items, ())
        for actor in (self.player, self.other):
            with self.assertRaises(AccessDenied):
                self.ack(item, actor=actor)
        self.assertEqual(self.publication().status, "waiting")

    def test_membership_revocation_blocks_replay_and_ack_with_existing_token(self):
        item = self.page().items[0]
        SessionService(self.db.work).remove_member(self.owner, "room-a", self.player.user_id)
        with self.assertRaises(AccessDenied):
            self.page()
        with self.assertRaises(AccessDenied):
            self.ack(item)
        self.assertEqual(self.publication().status, "waiting")

    def test_generic_outbox_debug_content_is_never_projected(self):
        with self.db.work() as work:
            work.outbox.append(OutboxRecord(session_id="room-a", message_id="debug-record", topic="private.debug",
                payload={"text":"GM-only secret", "hidden_roll":1}, audience=(self.player.user_id,)))
            work.commit()
        self.assertEqual(len(self.page().items), 1)
        self.assertNotIn("GM-only", self.page().model_dump_json())
        with self.assertRaises(AccessDenied):
            self.page(after_id="debug-record")

    def test_unbound_narration_ready_payload_is_rejected(self):
        with self.db.work() as work:
            work.outbox.append(OutboxRecord(session_id="room-a", message_id="unbound", topic="narration.ready",
                payload={"schema_version":"narration-message-1", "turn_id":"no-approved-turn", "state_version":3,"text":"伪造文本。"},
                audience=(self.player.user_id,)))
            work.commit()
        with self.assertRaises(FeedConflict):
            self.page()

    def test_changed_text_audience_or_narration_completion_is_rejected(self):
        original = deepcopy(self.db.data)
        key, row = next(iter(self.db.data["outbox"].items()))
        for tamper in ("text", "audience", "work"):
            self.db.data = deepcopy(original)
            if tamper == "text":
                self.db.data["outbox"][key] = row.model_copy(update={"payload":{**row.payload,"text":"增写秘密。"}})
            elif tamper == "audience":
                self.db.data["outbox"][key] = row.model_copy(update={"audience":(self.player.user_id,self.other.user_id)})
            else:
                state_key = ("room-a", "director", work_id(self.receipt.turn_id))
                state = self.db.data["states"][state_key]
                self.db.data["states"][state_key] = state.model_copy(update={"payload":{**state.payload,"status":"blocked"}})
            with self.subTest(tamper=tamper), self.assertRaises(FeedConflict):
                self.page()

    def test_last_eight_unconfirmed_offers_are_bounded_and_reread_recovers(self):
        items = [self.page().items[0] for _ in range(9)]
        row = self.db.data["states"][("room-a", "feed", delivery_id(items[-1].message_id,self.player.user_id))]
        self.assertEqual(len(DeliveryState.model_validate(row.payload).offered_digests), 8)
        with self.assertRaises(AccessDenied):
            self.ack(items[0])
        self.ack(items[-1])
        self.assertEqual(self.publication().status, "succeeded")

    def test_late_publication_failure_rolls_back_client_receipt_and_job_completion(self):
        item = self.page().items[0]
        before = deepcopy(self.db.data)
        @contextmanager
        def factory():
            with self.db.work() as work:
                def fail(*args):
                    raise RuntimeError("controlled publish failure")
                work.outbox.mark_published = fail
                yield work
        with self.assertRaisesRegex(RuntimeError, "controlled publish failure"):
            FeedService(factory).acknowledge(self.player, "room-a", item.message_id,
                FeedAcknowledgement(receipt_token=item.receipt_token))
        self.assertEqual(self.db.data, before)
        self.ack(item)
        self.assertEqual(self.publication().status, "succeeded")

    def test_lost_ack_response_recovers_without_duplicate_receipts_or_messages(self):
        item = self.page().items[0]
        @contextmanager
        def factory():
            with self.db.work() as work:
                commit = work.commit
                def lost():
                    commit()
                    raise RuntimeError("controlled lost ack response")
                work.commit = lost
                yield work
        with self.assertRaisesRegex(RuntimeError, "controlled lost ack response"):
            FeedService(factory).acknowledge(self.player, "room-a", item.message_id,
                FeedAcknowledgement(receipt_token=item.receipt_token))
        committed = deepcopy(self.db.data)
        self.ack(item)
        self.assertEqual(self.db.data, committed)
        self.assertEqual(len(self.db.data["outbox"]), 1)

    def test_fake_internal_job_completion_is_not_a_client_receipt(self):
        jobs = JobService(self.db.work)
        claim = jobs.claim("room-a", self.publication().job_id, worker_id="test-only-fake-receipt")
        with self.db.work() as work:
            jobs.finish_in(work, claim, result_refs={"receipt_id":"not-a-client-receipt"})
            work.commit()
        with self.assertRaises(FeedConflict):
            self.page()

    def test_scan_budget_and_empty_approved_output(self):
        with self.db.work() as work:
            work.outbox.append(OutboxRecord(session_id="room-a",message_id="private-2",topic="private.debug",
                payload={"secret":True},audience=(self.other.user_id,)))
            work.commit()
        before = deepcopy(self.db.data)
        with self.assertRaises(FeedConflict):
            FeedService(self.db.work,max_scan_records=1).page(self.player,"room-a")
        self.assertEqual(self.db.data, before)
        self.db, self.owner, self.player, self.other, self.receipt = prepared([])
        self.feed = FeedService(self.db.work)
        self.assertEqual(self.page().items, ())
        self.assertIsNone(self.publication())

    def test_explicit_rewrite_serves_only_the_saved_output_approval(self):
        from src_test.service.harness.narration_context import fact
        from tests.test_narration_runner import verdict
        self.db, self.owner, self.player, self.other, execution, self.receipt = memory_context()
        text = self.receipt.proposal.disclosures[0].text
        models = (ScriptedDirectorModel([{"content":text}]), ScriptedDirectorModel([
            verdict(fact(self.receipt,0,self.receipt.proposal.disclosures[0]).ref)]))
        NarrationRunner(self.db.work,*models,render_mode="model_rewrite").run(execution)
        self.feed = FeedService(self.db.work)
        item = self.page().items[0]
        self.assertEqual(item.payload.text,text)
        self.ack(item)
        self.assertEqual(self.publication().status,"succeeded")
        self.assertEqual([model.calls for model in models],[1,1])

    def test_feed_private_digests_do_not_enter_next_director_context(self):
        from src_test.service.harness.context_manager import ContextManager
        from tests.context_fixtures import begin_director
        item = self.page().items[0]
        self.ack(item)
        claim = begin_director(self.db.work,self.player,"room-a")
        frame = ContextManager(self.db.work).build(claim)
        raw = json.dumps(frame.messages,ensure_ascii=False)
        for private in ("feed-delivery-1", "offered_digests", "acknowledged_digest", item.receipt_token):
            self.assertNotIn(private,raw)


if __name__ == "__main__":
    unittest.main()
