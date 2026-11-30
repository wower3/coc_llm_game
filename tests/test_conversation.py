from copy import deepcopy
import unittest

from fastapi.testclient import TestClient

from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.domain.game.access import AccessDenied
from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.turns import TurnRecord
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.game_service import GameService
from src_test.service.session_service import SessionService
from tests.dossier_fixtures import dossier_fixture


class ConversationHistoryTests(unittest.TestCase):
    def setUp(self):
        self.db, self.owner, self.player, self.other, _ = dossier_fixture()
        self.service = GameService(self.db.work, command_labels={"opening": "开始调查"})
        for key, user, char, room, text in (
            ("opening", self.player, "actor-a", "room-a", "INTERNAL_OPENING_PROMPT"),
            ("mine", self.player, "actor-a", "room-a", "我先在门外观察。"),
            ("theirs", self.other, "actor-b", "room-a", "OTHER_PRIVATE_ACTION"),
            ("elsewhere", self.player, "actor-a", "room-b", "OTHER_ROOM_ACTION"),
        ):
            with self.db.work() as work:
                work.turns.add(TurnRecord(session_id=room, turn_id="turn-" + key, user_id=user.user_id,
                    character_id=char, command=PlayerCommand(command_id=key, expected_state_version=1, message=text),
                    request_hash="0" * 64))
                work.commit()

    def test_history_only_returns_own_room_inputs_and_public_fields_without_mutation(self):
        before = deepcopy(self.db.data)
        page = self.service.action_history(self.player, "room-a")
        self.assertEqual([row.command_id for row in page.items[:2]], ["mine", "opening"])
        self.assertEqual(page.items[1].text, "开始调查")
        encoded = str(page.model_dump())
        for secret in ("OTHER_PRIVATE_ACTION", "OTHER_ROOM_ACTION", "INTERNAL_OPENING_PROMPT", "request_hash", "execution_id", "private_payload"):
            self.assertNotIn(secret, encoded)
        self.assertEqual(before, self.db.data)
        self.assertFalse(page.has_more)

    def test_page_range_and_owner_do_not_grant_access_to_other_inputs(self):
        first = self.service.action_history(self.player, "room-a", limit=1)
        second = self.service.action_history(self.player, "room-a", offset=first.next_offset, limit=1)
        self.assertTrue(first.has_more)
        third = self.service.action_history(self.player, "room-a", offset=second.next_offset, limit=1)
        self.assertTrue(second.has_more)
        self.assertFalse(third.has_more)
        self.assertNotEqual(first.items[0].turn_id, second.items[0].turn_id)
        self.assertEqual(self.service.action_history(self.owner, "room-a").items, ())
        for values in ({"offset": -1}, {"limit": 21}, {"limit": True}):
            with self.assertRaises(ValueError):
                self.service.action_history(self.player, "room-a", **values)

    def test_reassigned_character_uses_neutral_name_and_membership_revocation_denies(self):
        SessionService(self.db.work).assign_character(self.owner, "room-a", "actor-a", None)
        self.assertTrue(all(row.name == "调查员" for row in self.service.action_history(self.player, "room-a").items))
        key = ("room-a", self.player.user_id)
        self.db.data["members"][key] = self.db.data["members"][key].model_copy(update={"active": False})
        with self.assertRaises(AccessDenied):
            self.service.action_history(self.player, "room-a")

    def test_http_read_requires_auth_is_no_store_and_bounds_pages(self):
        passwords = ScryptPasswords()
        account = self.db.data["accounts"][self.player.user_id]
        self.db.data["accounts"][self.player.user_id] = account.model_copy(update={"password_hash": passwords.hash("conversation-test-only")})
        auth = AuthService(self.db.work, passwords)
        headers = {"Authorization": "Bearer " + auth.login(self.player.user_id, "conversation-test-only").access_token}
        with TestClient(create_runtime_app(auth, SessionService(self.db.work), turn_service=self.service)) as client:
            self.assertEqual(client.get("/sessions/room-a/actions").status_code, 401)
            response = client.get("/sessions/room-a/actions", headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(len(response.json()["items"]), 3)
            self.assertEqual(client.get("/sessions/room-a/actions?limit=21", headers=headers).status_code, 422)


if __name__ == "__main__":
    unittest.main()
