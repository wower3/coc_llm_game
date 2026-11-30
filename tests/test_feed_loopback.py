"""Actual loopback HTTP bytes with owned fixtures; no supplier or production DB."""

from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import threading
import time
import unittest

import httpx
import uvicorn

from src_test.adapter.api.main import create_app
from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.feed_service import FeedService
from src_test.service.game_service import GameService
from src_test.service.job_service import JobService, job_id
from src_test.service.session_service import SessionService
from tests.test_feed_service import prepared


class FeedLoopbackTests(unittest.TestCase):
    def test_authenticated_network_replay_and_client_receipt_release_next_turn(self):
        db, _, player, _, receipt = prepared()
        passwords = ScryptPasswords()
        encoded = passwords.hash("owned-loopback-password")
        for key,account in db.data["accounts"].items():
            db.data["accounts"][key] = account.model_copy(update={"password_hash":encoded})
        feed, jobs = FeedService(db.work), JobService(db.work)
        auth = AuthService(db.work,passwords)
        app = create_app(create_runtime_app(auth,SessionService(db.work),turn_service=GameService(db.work),feed_service=feed))
        listener = socket.socket(socket.AF_INET,socket.SOCK_STREAM)
        listener.bind(("127.0.0.1",0))
        listener.listen(32)
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app,log_level="critical",access_log=False,lifespan="off"))
        thread = threading.Thread(target=lambda:server.run(sockets=[listener]),daemon=True)
        thread.start()
        statuses = []
        try:
            deadline = time.monotonic()+5
            while not server.started and thread.is_alive() and time.monotonic()<deadline:
                time.sleep(0.01)
            self.assertTrue(server.started,"owned loopback server failed to start")
            with httpx.Client(base_url=f"http://127.0.0.1:{port}",trust_env=False,timeout=10,
                    event_hooks={"response":[lambda response:statuses.append(response.status_code)]}) as client:
                login = client.post("/runtime/auth/login",json={"login":player.user_id,"password":"owned-loopback-password"})
                self.assertEqual(login.status_code,200)
                client.headers["Authorization"] = "Bearer "+login.json()["access_token"]
                path = "/runtime/sessions/room-a"
                before = jobs.get("room-a",job_id("room-a",receipt.turn_id,"publication")).status
                page_response = client.get(path+"/feed")
                self.assertEqual(page_response.status_code,200)
                self.assertEqual(page_response.headers["cache-control"],"no-store")
                item = page_response.json()["items"][0]
                self.assertEqual(item["payload"]["text"],receipt.proposal.disclosures[0].text)
                stream = client.get(path+"/events")
                self.assertEqual(stream.status_code,200)
                self.assertIn("event: narration",stream.text)
                frame = stream.text.split("\n\n")[0]
                streamed = json.loads(next(line[6:] for line in frame.splitlines() if line.startswith("data: ")))
                self.assertEqual(streamed["message_id"],item["message_id"])
                self.assertEqual(streamed["payload"],item["payload"])
                resumed = client.get(path+"/events",headers={"Last-Event-ID":item["message_id"]})
                self.assertNotIn("event: narration",resumed.text)
                self.assertIn("event: feed.end",resumed.text)
                ack_path = path+"/feed/"+item["message_id"]+"/ack"
                self.assertEqual(client.post(ack_path,json={"receipt_token":"invalid"*7}).status_code,403)
                command = client.post(path+"/characters/actor-a/commands",json={"command_id":"loopback-next-command",
                    "expected_state_version":receipt.state_version,"message":"后续输入。"})
                self.assertEqual(command.status_code,202)
                next_id = command.json()["turn_id"]
                self.assertIsNone(jobs.claim("room-a",job_id("room-a",next_id,"director"),worker_id="before-network-ack"))
                waiting = jobs.get("room-a",job_id("room-a",receipt.turn_id,"publication")).status
                self.assertEqual(waiting,"waiting")
                self.assertEqual(client.post(ack_path,json={"receipt_token":item["receipt_token"]}).status_code,200)
                self.assertEqual(client.post(ack_path,json={"receipt_token":item["receipt_token"]}).status_code,200)
                replay = client.get(path+"/feed").json()["items"][0]
                self.assertEqual((replay["message_id"],replay["reception"],replay["receipt_token"]),
                    (item["message_id"],"acknowledged",None))
                self.assertIsNotNone(jobs.claim("room-a",job_id("room-a",next_id,"director"),worker_id="after-network-ack"))
                after = jobs.get("room-a",job_id("room-a",receipt.turn_id,"publication")).status
                self.assertEqual(after,"succeeded")
                self.assertEqual(len(db.data["outbox"]),1)
                sources = ("tests/test_feed_loopback.py","src_test/service/feed_source.py","src_test/service/feed_service.py",
                    "src_test/domain/game/feed.py","src_test/adapter/api/runtime_app.py")
                result = {"verification":"D001_owned_loopback_HTTP_SSE_and_client_ack", "storage":"transactional_memory_fixture",
                    "network":"actual_127.0.0.1_ephemeral_server_and_httpx_client", "provider_calls":0,"production_database_calls":0,
                    "human_read_confirmed":False,"production_deployment_verified":False,
                    "http_response_statuses":statuses,"publication_before":before,"publication_after_read":waiting,
                    "publication_after_client_ack":after,"stable_message_id":True,"exact_approved_text":True,
                    "sse_resume_did_not_repeat_message":True,"duplicate_ack_idempotent":True,"outbox_messages":1,
                    "director_blocked_before_ack":True,"director_claimable_after_ack":True,
                    "approved_text_sha256":sha256(item["payload"]["text"].encode()).hexdigest(),
                    "source_sha256":{name:sha256(Path(name).read_bytes()).hexdigest() for name in sources}}
                report_path = os.getenv("COC_FEED_REPORT_PATH")
                if report_path:
                    target = Path(report_path).resolve()
                    private_root = (Path.cwd()/".local/agent_evaluations").resolve()
                    if not target.is_relative_to(private_root):
                        raise ValueError("loopback report must stay in private evaluation workspace")
                    target.parent.mkdir(parents=True,exist_ok=True)
                    with target.open("x",encoding="utf-8") as file:
                        file.write(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
        finally:
            server.should_exit = True
            thread.join(5)
            if thread.is_alive():
                server.force_exit = True
                thread.join(5)
            listener.close()
            self.assertFalse(thread.is_alive(),"owned loopback server did not stop")


if __name__ == "__main__":
    unittest.main()
