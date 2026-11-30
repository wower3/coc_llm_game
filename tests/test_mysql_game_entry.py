"""Real HTTP/CLI use cases and composed handlers; all model replies are doubles."""

from contextlib import redirect_stdout
from io import StringIO
import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx

from src_test.adapter.api.main import create_app
from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.adapter.cli import runtime_client
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.game_service import GameService
from src_test.service.runtime_history import read_history, read_states
from src_test.service.session_service import SessionService
from tests import test_mysql_director as storage_fixture
from tests.test_game_entry import scripted_harness
from tests.test_runtime_client import bridge
from tests.settlement_fixtures import seed_settlement_rooms


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS")=="1", "explicit MySQL integration opt-in required")
class MySQLGameEntryTests(unittest.TestCase):
    setUpClass = classmethod(storage_fixture.MySQLDirectorTests.setUpClass.__func__)
    cleanup_namespace = classmethod(storage_fixture.MySQLDirectorTests.cleanup_namespace.__func__)
    work = classmethod(storage_fixture.MySQLDirectorTests.work.__func__)

    def test_formal_http_cli_and_reconstructed_worker_share_one_settlement_and_output(self):
        prefix = uuid4().hex[:12]+"-"
        room = prefix+"room-a"
        passwords = ScryptPasswords()
        encoded = passwords.hash("actual-storage-test-password")
        with self.work() as work:
            add = work.accounts.add
            # Seed explicit test credentials through the real repository writes.
            with patch.object(work.accounts, "add", side_effect=lambda account:add(account.model_copy(update={"password_hash":encoded}))):
                _, player, _ = seed_settlement_rooms(work, prefix=prefix, actual=True)
            work.commit()
        auth = AuthService(self.work, passwords)
        game = GameService(self.work)
        client = TestClient(create_app(create_runtime_app(auth, SessionService(self.work), turn_service=game)),
            raise_server_exceptions=False)
        self.addCleanup(client.close)
        response = client.post("/runtime/auth/login", json={"login":player.user_id,"password":"actual-storage-test-password"})
        self.assertEqual(response.status_code, 200)
        headers = {"Authorization":"Bearer "+response.json()["access_token"]}
        path = "/runtime/sessions/"+room+"/characters/actor-a/commands"
        body = {"command_id":"entry-storage-command","expected_state_version":2,"message":"普通交谈。"}
        first = client.post(path, headers=headers, json=body)
        self.assertEqual(first.status_code, 202)
        turn = first.json()["turn_id"]
        self.assertEqual(client.post(path, headers=headers, json=body).json(), first.json())
        harness, models, rooms = scripted_harness(self.work, source="ex_arrival", phase="phase_cemetery_visit")
        rooms[0] = room
        executor = harness.executor(worker_id="actual-entry-worker", ttl_seconds=900)
        self.assertTrue(executor.run_once())
        # A new executor uses the same saved state and task protocol.
        later = harness.executor(worker_id="actual-entry-recreated", ttl_seconds=900)
        self.assertTrue(later.run_once())
        self.assertFalse(later.run_once())  # publication is not silently acknowledged
        expected = client.get("/runtime/sessions/"+room+"/turns/"+turn, headers=headers).json()
        self.assertEqual(expected["processing"]["director"], "succeeded")
        self.assertEqual(expected["processing"]["narration"], "succeeded")
        self.assertEqual(expected["processing"]["publication"], "queued")
        with self.work() as work:
            before = (work.sessions.get(room), read_history(work, room), read_states(work, room), work.outbox.pending(room))
        output = StringIO()
        with patch.object(runtime_client.getpass, "getpass", return_value="actual-storage-test-password"), redirect_stdout(output):
            code = runtime_client.main(["--server","http://testserver","--login",player.user_id,"submit",
                "--session",room,"--character","actor-a","--command-id",body["command_id"],"--version","2",
                "--message",body["message"]], client_factory=lambda **kw:httpx.Client(transport=bridge(client), **kw))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue()), expected)
        with self.work() as work:
            after = (work.sessions.get(room), read_history(work, room), read_states(work, room), work.outbox.pending(room))
            self.assertEqual(before, after)
            self.assertEqual(len(work.outbox.pending(room)), 1)
        self.assertEqual([m.calls for m in models], [2,1,1,1])
        self.assertEqual(client.post("/chat/reset-all", headers=headers).status_code, 410)
        self.assertEqual(client.post("/runtime/auth/logout", headers=headers).status_code, 204)
        print({"entry":"real_storage_http_and_cli_with_explicit_model_doubles",
            "settlements":1,"prepared_messages":1,"publication":"queued_no_transport",
            "duplicate_http_cli_effects":0}, flush=True)
