"""Official authenticated HTTP/SSE contracts; no model or external service calls."""

from copy import deepcopy
import json
import unittest

from fastapi.testclient import TestClient

from src_test.adapter.api.main import create_app
from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.feed_service import FeedService
from src_test.service.game_service import GameService
from src_test.service.session_service import SessionService
from tests.test_feed_service import prepared


class FeedAPITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.passwords = ScryptPasswords()
        cls.encoded = cls.passwords.hash("feed-test-password")

    def setUp(self):
        self.db, self.owner, self.player, self.other, self.receipt = prepared([
            {"text":text,"character_ids":["actor-a"],"source_event_ids":["current-private-event-id"]}
            for text in ("批准第一段。", "批准第二段。")])
        # Same recipient disclosures form one output; add a shared group for streaming tests.
        self.auth = AuthService(self.db.work, self.passwords)
        for key,account in self.db.data["accounts"].items():
            self.db.data["accounts"][key] = account.model_copy(update={"password_hash":self.encoded})
        self.feed = FeedService(self.db.work)
        self.client = TestClient(create_app(create_runtime_app(self.auth, SessionService(self.db.work),
            turn_service=GameService(self.db.work),feed_service=self.feed)),raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        self.token = self.auth.login(self.player.user_id,"feed-test-password").access_token
        self.headers = {"Authorization":"Bearer "+self.token}
        self.path = "/runtime/sessions/room-a"

    def get(self, suffix="/feed", **options):
        return self.client.get(self.path+suffix,headers=self.headers,**options)

    def ack(self, item, **body):
        return self.client.post(self.path+"/feed/"+item["message_id"]+"/ack",headers=self.headers,
            json={"receipt_token":item["receipt_token"],**body})

    def test_json_page_ack_and_replay_use_public_schema_and_no_store(self):
        response = self.get()
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.headers["cache-control"],"no-store")
        page = response.json()
        self.assertEqual(set(page),{"schema_version","items","cursor","has_more"})
        item = page["items"][0]
        self.assertEqual(item["payload"]["text"],"批准第一段。\n\n批准第二段。")
        self.assertEqual(set(item["payload"]),{"schema_version","turn_id","state_version","text"})
        self.assertEqual(self.ack(item).json(),{"message_id":item["message_id"],"reception":"acknowledged"})
        again = self.get().json()["items"][0]
        self.assertEqual(again["message_id"],item["message_id"])
        self.assertIsNone(again["receipt_token"])
        self.assertEqual(self.ack(item).status_code,200)
        self.assertEqual(self.get(params={"after_id":page["cursor"]}).json()["items"],[])

    def test_sse_has_stable_id_json_text_and_last_event_id_resume(self):
        response = self.get("/events")
        self.assertEqual(response.status_code,200,response.text)
        self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
        self.assertEqual(response.headers["cache-control"],"no-store")
        frames = response.text.strip().split("\n\n")
        self.assertIn("event: narration",frames[0])
        item = json.loads(next(line[6:] for line in frames[0].splitlines() if line.startswith("data: ")))
        self.assertIn("id: "+item["message_id"],frames[0])
        self.assertIn("event: feed.end",frames[-1])
        replay = self.client.get(self.path+"/events",headers={**self.headers,"Last-Event-ID":item["message_id"]})
        self.assertNotIn("event: narration",replay.text)
        self.assertIn("event: feed.end",replay.text)
        self.assertEqual(self.ack(item).status_code,200)

    def test_missing_auth_hidden_cursor_and_missing_room_have_opaque_errors(self):
        self.assertEqual(self.client.get(self.path+"/feed").status_code,401)
        unknown = self.get(params={"after_id":"unavailable-id"})
        self.assertEqual((unknown.status_code,unknown.json()),(403,{"error":"access_denied"}))
        missing = self.client.get("/runtime/sessions/not-a-room/feed",headers=self.headers)
        self.assertEqual((missing.status_code,missing.json()),(403,{"error":"access_denied"}))

    def test_invalid_body_cannot_change_actor_acknowledge_multiple_messages_or_echo_secret(self):
        item = self.get().json()["items"][0]
        for extra in ({"user_id":self.other.user_id},{"acknowledged":True},{"message_ids":[item["message_id"]]}):
            response = self.ack(item,**extra)
            self.assertEqual(response.status_code,422)
            self.assertNotIn(item["receipt_token"],response.text)
        response = self.client.post(self.path+"/feed/"+item["message_id"]+"/ack",headers=self.headers,
            json={"receipt_token":"z"*43})
        self.assertEqual(response.status_code,403)
        self.assertNotIn("z"*43,response.text)

    def test_invalid_limits_and_conflicting_sse_cursors_are_opaque(self):
        for params in ({"limit":0},{"limit":21},{"after_id":""}):
            self.assertEqual(self.get(params=params).status_code,422)
        response = self.client.get(self.path+"/events?after_id=first",headers={**self.headers,"Last-Event-ID":"second"})
        self.assertEqual((response.status_code,response.json()),(422,{"error":"invalid_request"}))

    def test_corrupt_output_returns_unavailable_without_private_text_or_receipt(self):
        key,row = next(iter(self.db.data["outbox"].items()))
        self.db.data["outbox"][key] = row.model_copy(update={"payload":{**row.payload,"secret":"GM_PRIVATE_DEBUG"}})
        before = deepcopy(self.db.data)
        response = self.get()
        self.assertEqual((response.status_code,response.json()),(503,{"error":"service_unavailable"}))
        self.assertNotIn("GM_PRIVATE_DEBUG",response.text)
        self.assertEqual(before,self.db.data)

    def test_sse_reauthenticates_token_before_each_message_and_stops_after_logout(self):
        # Two distinct audience groups can both be visible to the active user.
        self.db, self.owner, self.player, self.other, self.receipt = prepared([
            {"text":"本人文本", "character_ids":["actor-a"],"source_event_ids":["current-private-event-id"]},
            {"text":"后续共同文本", "character_ids":["actor-a","actor-b"],"source_event_ids":["current-private-event-id"]}])
        for key,account in self.db.data["accounts"].items():
            self.db.data["accounts"][key] = account.model_copy(update={"password_hash":self.encoded})
        self.auth = AuthService(self.db.work,self.passwords)
        self.feed.work_factory = self.db.work
        self.token = self.auth.login(self.player.user_id,"feed-test-password").access_token
        self.headers = {"Authorization":"Bearer "+self.token}
        validate = self.feed.revalidate
        calls = []
        def logout_after_first(*args):
            validate(*args)
            calls.append(1)
            if len(calls)==1:
                self.auth.logout(self.token)
        self.feed.revalidate = logout_after_first
        self.client.close()
        self.client = TestClient(create_app(create_runtime_app(self.auth,SessionService(self.db.work),
            feed_service=self.feed)),raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        response = self.get("/events")
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.text.count("event: narration"),1)
        self.assertIn("event: feed.closed",response.text)
        self.assertNotIn("后续共同文本",response.text)
        with self.db.work() as work:
            self.assertEqual(work.jobs.for_turn("room-a",self.receipt.turn_id,"publication").status,"waiting")


if __name__ == "__main__":
    unittest.main()
