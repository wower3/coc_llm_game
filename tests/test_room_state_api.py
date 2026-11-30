import unittest

from fastapi.testclient import TestClient

from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.room_state_service import RoomStateService
from src_test.service.session_service import SessionService
from tests.fakes_runtime import MemoryDatabase
from tests.room_state_fixtures import seed_rooms


class RoomStateAPITests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        with self.db.work() as work:
            self.owner, self.player, self.other = seed_rooms(work)
            work.commit()
        self.auth = AuthService(self.db.work, ScryptPasswords())
        self.rooms = SessionService(self.db.work)
        self.states = RoomStateService(self.db.work)
        # Provisioning is separate; this fixture only assigns a password to test users.
        password_hash = ScryptPasswords().hash("api-test-password")
        for key, account in self.db.data["accounts"].items():
            self.db.data["accounts"][key] = account.model_copy(update={"password_hash": password_hash})
        self.client = TestClient(create_runtime_app(self.auth, self.rooms, self.states), raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        self.path = "/sessions/room-a/characters/character-shared/state"

    def headers(self, user):
        grant = self.auth.login(user.user_id, "api-test-password")
        return {"Authorization": "Bearer " + grant.access_token}

    def test_authenticated_own_character_projection(self):
        response = self.client.get(self.path, headers=self.headers(self.player))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["sheet"]["vitals"]["sanity"], 50)
        self.assertEqual(response.headers["cache-control"], "no-store")
        for secret in ("baseline", "keeper_notes", "source_revision", "test-only-private-note"):
            self.assertNotIn(secret, response.text)

    def test_missing_auth_owner_and_other_member_have_no_implicit_control(self):
        self.assertEqual(self.client.get(self.path).status_code, 401)
        for user in (self.owner, self.other):
            self.assertEqual(self.client.get(self.path, headers=self.headers(user)).status_code, 403)

    def test_revocation_applies_with_existing_token(self):
        headers = self.headers(self.player)
        self.rooms.remove_member(self.owner, "room-a", self.player.user_id)
        self.assertEqual(self.client.get(self.path, headers=headers).status_code, 403)

    def test_read_route_has_no_raw_write_or_world_and_npc_secret_routes(self):
        headers = self.headers(self.player)
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            self.assertEqual(self.client.request(method, self.path, headers=headers,
                json={"sanity": 99, "actor_id": self.owner.user_id}).status_code, 405)
        for suffix in ("world", "npc", "inventory"):
            self.assertEqual(self.client.get("/sessions/room-a/" + suffix, headers=headers).status_code, 404)


if __name__ == "__main__":
    unittest.main()
