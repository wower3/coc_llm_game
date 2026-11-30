import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.domain.game.storage import SessionRecord
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.session_service import SessionService
from tests.fakes_runtime import MemoryDatabase


class RuntimeAPITests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        self.auth = AuthService(self.db.work, ScryptPasswords())
        self.rooms = SessionService(self.db.work)
        self.password = "api-test-password"
        self.owner = self.auth.provision("owner-login", self.password)
        self.player = self.auth.provision("player-login", self.password)
        self.outsider = self.auth.provision("outsider-login", self.password)
        with self.db.work() as work:
            self.rooms.initialize_room(work, SessionRecord(session_id="room-api", scenario_id="test_only",
                scenario_version="test-only", rules_version="test-only"), self.owner)
            work.commit()
        self.rooms.add_member(self.owner, "room-api", self.player.user_id)
        self.client = TestClient(create_runtime_app(self.auth, self.rooms), raise_server_exceptions=False)
        self.addCleanup(self.client.close)

    def headers(self, login):
        response = self.client.post("/auth/login", json={"login": login, "password": self.password})
        self.assertEqual(response.status_code, 200)
        return {"Authorization": "Bearer " + response.json()["access_token"]}

    def test_missing_and_legacy_authentication_fail(self):
        for headers in ({}, {"Authorization": "Bearer eyJ.legacy.token"}, {"Authorization": "Basic test"}):
            response = self.client.get("/sessions/room-api", headers=headers)
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.headers["www-authenticate"], "Bearer")

    def test_login_me_logout_and_private_response(self):
        headers = self.headers("player-login")
        response = self.client.get("/auth/me", headers=headers)
        self.assertEqual(response.json(), {"user_id": self.player.user_id})
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(self.client.post("/auth/logout", headers=headers).status_code, 204)
        self.assertEqual(self.client.get("/auth/me", headers=headers).status_code, 401)

    def test_room_access_does_not_reveal_missing_vs_private(self):
        headers = self.headers("outsider-login")
        actual = self.client.get("/sessions/room-api", headers=headers)
        missing = self.client.get("/sessions/not-a-room", headers=headers)
        self.assertEqual((actual.status_code, actual.json()), (missing.status_code, missing.json()))
        self.assertEqual(actual.status_code, 403)

    def test_body_cannot_replace_actor_or_grant_owner_role(self):
        headers = self.headers("player-login")
        for extra in ({"actor_id": self.owner.user_id}, {"role": "owner"}, {"player_id": self.owner.user_id}):
            response = self.client.post("/sessions/room-api/members", headers=headers,
                                        json={"user_id": self.outsider.user_id, **extra})
            self.assertEqual(response.status_code, 422)
        response = self.client.post("/sessions/room-api/members", headers=headers,
                                    json={"user_id": self.outsider.user_id})
        self.assertEqual(response.status_code, 403)

    def test_member_and_control_routes_use_authenticated_authority(self):
        owner = self.headers("owner-login")
        player = self.headers("player-login")
        created = self.client.post("/sessions/room-api/characters", headers=owner,
                                   json={"user_id": self.player.user_id})
        self.assertEqual(created.status_code, 201)
        character = created.json()
        self.assertEqual(self.client.get("/sessions/room-api/characters", headers=player).json(), [character])
        path = "/sessions/room-api/characters/" + character["character_id"] + "/controller"
        self.assertEqual(self.client.put(path, headers=player,
            json={"controller_user_id": self.player.user_id}).status_code, 403)
        self.assertEqual(self.client.put(path, headers=owner,
            json={"controller_user_id": None}).status_code, 200)
        self.assertEqual(self.client.get("/sessions/room-api/characters", headers=player).json(), [])

    def test_member_removal_revokes_access_with_same_login_token(self):
        owner = self.headers("owner-login")
        player = self.headers("player-login")
        self.assertEqual(self.client.delete("/sessions/room-api/members/" + self.player.user_id,
                                           headers=owner).status_code, 204)
        self.assertEqual(self.client.get("/sessions/room-api", headers=player).status_code, 403)
        self.assertEqual(self.client.get("/auth/me", headers=player).status_code, 200)

    def test_passwords_and_infrastructure_errors_are_not_echoed(self):
        secret = "do-not-echo-this-password"
        response = self.client.post("/auth/login", json={"login": "owner-login", "password": secret, "extra": secret})
        self.assertEqual(response.status_code, 422)
        self.assertNotIn(secret, response.text)
        with patch.object(self.auth, "login", side_effect=RuntimeError(secret)):
            response = self.client.post("/auth/login", json={"login": "owner-login", "password": secret})
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(secret, response.text)

    def test_public_registration_is_absent_and_arbitrary_opening_body_is_rejected(self):
        self.assertIn(self.client.post("/auth/register", json={}).status_code, (404, 405))
        self.assertEqual(self.client.post("/sessions", headers=self.headers("owner-login"),
            json={"scenario_id": "unconfirmed_draft"}).status_code, 422)


if __name__ == "__main__":
    unittest.main()
