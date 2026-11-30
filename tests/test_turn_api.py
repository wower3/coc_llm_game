import unittest

from fastapi.testclient import TestClient

from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.session_service import SessionService
from src_test.service.room_state_service import RoomStateService
from src_test.service.turn_service import TurnService
from tests.fakes_runtime import MemoryDatabase
from tests.turn_fixtures import seed_turn_rooms


class TurnAPITests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        with self.db.work() as work:
            self.owner, self.player, self.other = seed_turn_rooms(work)
            work.commit()
        passwords = ScryptPasswords()
        encoded = passwords.hash("api-test-password")
        for key, account in self.db.data["accounts"].items():
            self.db.data["accounts"][key] = account.model_copy(update={"password_hash": encoded})
        self.now = 1000000
        self.auth = AuthService(self.db.work, passwords)
        self.turns = TurnService(self.db.work, clock=lambda: self.now)
        self.client = TestClient(create_runtime_app(self.auth, SessionService(self.db.work),
            RoomStateService(self.db.work), self.turns), raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        self.path = "/sessions/room-a/characters/actor-a/commands"
        self.body = {"command_id": "command-1", "expected_state_version": 0, "message": "我观察四周"}
        self.headers = self.auth_headers(self.player)

    def auth_headers(self, actor):
        grant = self.auth.login(actor.user_id, "api-test-password")
        return {"Authorization": "Bearer " + grant.access_token}

    def accepted(self):
        response = self.client.post(self.path, headers=self.headers, json=self.body)
        self.assertEqual(response.status_code, 202)
        return response.json()

    def pending(self):
        view = self.accepted()
        run = self.turns.start("room-a", view["turn_id"], expected_revision=0)
        request = self.turns.request_confirmation("room-a", run.turn_id, execution_id=run.execution_id,
            expected_revision=run.revision, public_prompt="继续吗？", private_payload={"test-private": "hidden"})
        return run, request

    def test_repeat_submit_returns_same_turn_and_busy_is_clear(self):
        first = self.accepted()
        self.assertEqual(self.accepted(), first)
        response = self.client.post(self.path, headers=self.headers, json={**self.body, "command_id": "another"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"error": "room_busy"})
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_actor_fields_and_wrong_character_do_not_authorize_submission(self):
        self.assertEqual(self.client.post(self.path, json=self.body).status_code, 401)
        self.assertEqual(self.client.post(self.path, headers=self.headers,
            json={**self.body, "actor_id": self.other.user_id}).status_code, 422)
        self.assertEqual(self.client.post(self.path, headers=self.auth_headers(self.other), json=self.body).status_code, 403)

    def test_status_is_only_visible_to_own_current_actor(self):
        first = self.accepted()
        path = "/sessions/room-a/turns/" + first["turn_id"]
        self.assertEqual(self.client.get(path, headers=self.headers).json(), first)
        self.assertEqual(self.client.get(path, headers=self.auth_headers(self.other)).status_code, 403)

    def test_pending_confirmation_hides_internal_arguments_and_accepts_only_decision(self):
        run, request = self.pending()
        path = "/sessions/room-a/turns/" + run.turn_id
        response = self.client.get(path, headers=self.headers)
        self.assertEqual(response.json()["pending"]["prompt"], "继续吗？")
        for private in ("test-private", "private_payload", "execution_id", "hidden"):
            self.assertNotIn(private, response.text)
        body = {"request_id": request.request_id, "expected_state_version": 0, "decision": "cancel"}
        self.assertEqual(self.client.post(path + "/confirmations", headers=self.headers,
            json={**body, "dice_value": 1}).status_code, 422)
        self.assertEqual(self.client.post(path + "/confirmations", headers=self.auth_headers(self.other), json=body).status_code, 403)
        result = self.client.post(path + "/confirmations", headers=self.headers, json=body)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["status"], "ready")
        self.assertEqual(self.client.post(path + "/confirmations", headers=self.headers, json=body).json(), result.json())
        self.assertEqual(self.db.data["states"], {})

    def test_expiry_is_explicit_and_has_no_implicit_success(self):
        run, request = self.pending()
        self.now = request.expires_at
        response = self.client.post("/sessions/room-a/turns/" + run.turn_id + "/confirmations", headers=self.headers,
            json={"request_id": request.request_id, "expected_state_version": 0, "decision": "confirm"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"error": "confirmation_expired"})

    def test_internal_worker_and_completion_operations_have_no_http_route(self):
        view = self.accepted()
        for operation in ("start", "complete", "abandon", "request_confirmation"):
            path = "/sessions/room-a/turns/" + view["turn_id"] + "/" + operation
            self.assertEqual(self.client.post(path, headers=self.headers, json={}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
