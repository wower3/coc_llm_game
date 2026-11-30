"""Read-only page recovery uses current ownership; never command replay or GM data."""
from copy import deepcopy
import unittest

from fastapi.testclient import TestClient

from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.domain.game.contracts import PlayerCommand
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.game_service import GameService
from src_test.service.session_service import SessionService
from tests.fakes_runtime import MemoryDatabase
from tests.settlement_fixtures import seed_settlement_rooms


class PageRecoveryAPITests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        with self.db.work() as work:
            self.owner, self.player, self.other = seed_settlement_rooms(work)
            work.commit()
        passwords = ScryptPasswords()
        encoded = passwords.hash("page-test-password")
        for key, account in self.db.data["accounts"].items():
            self.db.data["accounts"][key] = account.model_copy(update={"password_hash": encoded})
        self.auth = AuthService(self.db.work, passwords)
        self.game = GameService(self.db.work)
        self.rooms = SessionService(self.db.work)
        self.client = TestClient(create_runtime_app(self.auth, self.rooms, turn_service=self.game))
        self.addCleanup(self.client.close)
        self.headers = self.headers_for(self.player)
        self.base = "/sessions/room-a/characters/actor-a"

    def headers_for(self, actor):
        token = self.auth.login(actor.user_id, "page-test-password").access_token
        return {"Authorization": "Bearer " + token}

    def accept(self):
        return self.game.submit(self.player, "room-a", "actor-a", PlayerCommand(
            command_id="page-command", expected_state_version=2, message="PRIVATE_COMMAND_TEXT"))

    def test_empty_current_and_missing_command_are_read_only(self):
        before = deepcopy(self.db.data)
        for suffix, expected in (("/turn", {"busy": False, "turn": None}), ("/commands/missing", None)):
            result = self.client.get(self.base + suffix, headers=self.headers)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json(), expected)
            self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(before, self.db.data)

    def test_lost_response_recovered_without_requeue_or_private_command(self):
        turn = self.accept()
        before = deepcopy(self.db.data)
        for _ in range(2):
            result = self.client.get(self.base + "/commands/page-command", headers=self.headers)
            self.assertEqual(result.json(), turn.model_dump(mode="json"))
            self.assertNotIn("PRIVATE_COMMAND_TEXT", result.text)
        current = self.client.get(self.base + "/turn", headers=self.headers).json()
        self.assertEqual(current, {"busy": True, "turn": turn.model_dump(mode="json")})
        self.assertEqual(before, self.db.data)

    def test_waiting_card_recovers_public_prompt_only(self):
        turn = self.accept()
        running = self.game.turns.start("room-a", turn.turn_id, expected_revision=0)
        request = self.game.turns.request_confirmation("room-a", turn.turn_id,
            execution_id=running.execution_id, expected_revision=running.revision,
            public_prompt="是否进行聆听？", private_payload={"private": "GM_ONLY"})
        result = self.client.get(self.base + "/turn", headers=self.headers)
        self.assertEqual(result.json()["turn"]["pending"]["request_id"], request.request_id)
        self.assertEqual(result.json()["turn"]["pending"]["prompt"], "是否进行聆听？")
        self.assertNotIn("GM_ONLY", result.text)
        self.assertNotIn("execution_id", result.text)

    def test_other_actor_gets_occupancy_without_turn_or_collision_details(self):
        self.accept()
        headers = self.headers_for(self.other)
        base = "/sessions/room-a/characters/actor-b"
        before = deepcopy(self.db.data)
        self.assertEqual(self.client.get(base + "/turn", headers=headers).json(), {"busy": True, "turn": None})
        self.assertIsNone(self.client.get(base + "/commands/page-command", headers=headers).json())
        self.assertEqual(before, self.db.data)

    def test_membership_and_control_are_rechecked_for_every_read(self):
        self.accept()
        for suffix in ("/turn", "/commands/page-command"):
            self.assertEqual(self.client.get(self.base + suffix).status_code, 401)
            self.assertEqual(self.client.get(self.base + suffix, headers=self.headers_for(self.owner)).status_code, 403)
        self.rooms.assign_character(self.owner, "room-a", "actor-a", None)
        for suffix in ("/turn", "/commands/page-command"):
            self.assertEqual(self.client.get(self.base + suffix, headers=self.headers).status_code, 403)
