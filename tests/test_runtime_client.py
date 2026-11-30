"""The CLI crosses the same authenticated HTTP boundary; no direct DB/model use."""

from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
import unittest
from unittest.mock import patch

import httpx

from src_test.adapter.cli import runtime_client
from tests import test_game_entry as entry


def bridge(client, requests=None):
    def handler(request):
        if requests is not None:
            requests.append((request.method, request.url.path))
        response = client.request(request.method, str(request.url), headers=dict(request.headers), content=request.content)
        return httpx.Response(response.status_code, headers=dict(response.headers), content=response.content)
    return httpx.MockTransport(handler)


class RuntimeClientTests(unittest.TestCase):
    def setUp(self):
        self.entry = entry.GameEntryTests("test_repeat_http_command_reuses_turn_and_never_invokes_model")
        self.entry.setUp()
        self.addCleanup(self.entry.doCleanups)
        self.requests = []
        self.transport = bridge(self.entry.client, self.requests)

    def run_cli(self, arguments, *, transport=None):
        output = StringIO()
        with patch.object(runtime_client.getpass, "getpass", return_value="entry-test-password"), redirect_stdout(output):
            result = runtime_client.main(["--server","http://testserver","--login",self.entry.player.user_id,*arguments],
                client_factory=lambda **kw:httpx.Client(transport=transport or self.transport, **kw))
        return result, output.getvalue()

    def submit_args(self):
        return ["submit","--session","room-a","--character","actor-a","--command-id","entry-command",
            "--version","2","--message",self.entry.command["message"]]

    def test_cli_and_http_retries_reuse_exact_same_turn(self):
        expected = self.entry.accepted()
        code, output = self.run_cli(self.submit_args())
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output), expected)
        self.assertEqual(len(self.entry.db.data["turns"]), 1)
        self.assertEqual(self.requests[-1], ("POST","/runtime/auth/logout"))
        self.assertNotIn("entry-test-password", output)
        self.assertNotIn(self.entry.token, output)

    def test_cli_status_reports_only_the_safe_turn_view(self):
        turn = self.entry.accepted()["turn_id"]
        code, output = self.run_cli(["status","--session","room-a","--turn",turn])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output), self.entry.status(turn).json())
        self.assertNotIn("execution_id", output)
        self.assertNotIn("result_refs", output)

    def test_cli_cancellation_uses_original_confirmation_binding(self):
        turn = self.entry.accepted()["turn_id"]
        from src_test.service.job_service import JobExecution
        harness, models, _ = entry.scripted_harness(self.entry.db.work, database=self.entry.db)
        models[0].replies = [entry.call("request_check_confirmation",
            {"action_key":"spend","plan":{"kind":"magic_spend","points":2}})]
        harness.executor(worker_id="confirm-cli-test").run_once()
        pending = self.entry.status(turn).json()["pending"]
        code, output = self.run_cli(["cancel","--session","room-a","--turn",turn,
            "--request-id",pending["request_id"],"--version","2"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["status"], "ready")
        self.assertEqual(len(self.entry.db.data["checks"]), 0)

    def test_login_failure_never_echoes_provider_body_or_password(self):
        transport = httpx.MockTransport(lambda request:httpx.Response(401, text="PRIVATE_DIAGNOSTIC"))
        code, output = self.run_cli(self.submit_args(), transport=transport)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output), {"error":"authentication_failed"})
        self.assertNotIn("PRIVATE_DIAGNOSTIC", output)

    def test_request_failure_logs_out_without_printing_raw_response(self):
        captured = []
        def handler(request):
            captured.append(request.url.path)
            if request.url.path.endswith("login"):
                return httpx.Response(200, json={"access_token":"SECRET_TOKEN"})
            if request.url.path.endswith("logout"):
                return httpx.Response(204)
            return httpx.Response(503, text="PRIVATE_SQL_OR_PROMPT")
        code, output = self.run_cli(self.submit_args(), transport=httpx.MockTransport(handler))
        self.assertEqual(code, 1)
        self.assertEqual(captured[-1], "/runtime/auth/logout")
        self.assertNotIn("SECRET_TOKEN", output)
        self.assertNotIn("PRIVATE_SQL_OR_PROMPT", output)

    def test_redirect_cannot_forward_credentials_to_another_host(self):
        urls = []
        def handler(request):
            urls.append(str(request.url))
            return httpx.Response(307, headers={"Location":"https://elsewhere.invalid"})
        code, _ = self.run_cli(self.submit_args(), transport=httpx.MockTransport(handler))
        self.assertEqual(code, 1)
        self.assertEqual(urls, ["http://testserver/runtime/auth/login"])

    def test_negative_version_is_rejected_before_password_or_network(self):
        args = self.submit_args()
        args[args.index("--version")+1] = "-1"
        with patch.object(runtime_client.getpass, "getpass") as password:
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(runtime_client.main(["--login","user",*args]), 1)
            password.assert_not_called()
        self.assertEqual(self.requests, [])

    def test_invalid_feed_policy_is_rejected_before_password_network_or_local_log(self):
        for options in (("--max-retries","-1"),("--max-batches","0"),("--poll-seconds","nan"),("--limit","21")):
            with self.subTest(options=options),patch.object(runtime_client.getpass,"getpass") as password:
                with redirect_stdout(StringIO()):
                    self.assertEqual(runtime_client.main(["--login","user","feed","--session","room-a",*options]),1)
                password.assert_not_called()
        self.assertEqual(self.requests,[])

    def test_missing_command_id_is_not_silently_replaced_on_retries(self):
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            runtime_client.main(["--login","user","submit","--session","room-a","--character","actor-a",
                "--version","2","--message","test"])

    def test_server_address_rejects_embedded_credentials_paths_and_bad_port(self):
        for value in ("http://user:secret@testserver", "http://testserver/runtime", "ftp://testserver", "http://testserver:bad"):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                runtime_client.main(["--server",value,"--login","user","room","--session","room-a"])

    def test_compatibility_chat_import_has_no_old_agent_or_scene_manager(self):
        from src_test.adapter.cli import chat
        self.assertIs(chat.main, runtime_client.main)
        self.assertFalse(hasattr(chat, "agent"))
        self.assertFalse(hasattr(chat, "thread_manager"))

    def test_lost_submit_response_is_recovered_by_same_command_id(self):
        routed = bridge(self.entry.client)
        lost = [False]
        def handler(request):
            response = routed.handle_request(request)
            if request.url.path.endswith("/commands") and not lost[0]:
                lost[0] = True
                raise httpx.ReadTimeout("private transport details", request=request)
            return response
        code, output = self.run_cli(self.submit_args(), transport=httpx.MockTransport(handler))
        self.assertEqual(code, 1)
        self.assertNotIn("private transport details", output)
        self.assertEqual(len(self.entry.db.data["turns"]), 1)
        code, output = self.run_cli(self.submit_args())
        self.assertEqual(code, 0)
        self.assertEqual(len(self.entry.db.data["turns"]), 1)
        self.assertEqual(json.loads(output)["command_id"], "entry-command")
