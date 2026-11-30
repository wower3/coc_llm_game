"""Authority, visibility, snapshot paging and non-mutating dossier reads."""
from copy import deepcopy
import unittest

from fastapi.testclient import TestClient

from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.domain.game.access import AccessDenied
from src_test.domain.game.memory import MemoryConflict
from src_test.domain.game.room_state import ItemHolder
from src_test.domain.game.storage import VersionConflict
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.dossier_service import DossierService
from src_test.service.room_state_service import RoomStateService
from src_test.service.session_service import SessionService
from tests.dossier_fixtures import dossier_fixture


class DossierTests(unittest.TestCase):
    def setUp(self):
        self.db, self.owner, self.player, self.other, self.receipt = dossier_fixture()
        self.service = DossierService(self.db.work)

    def read(self, **kwargs):
        return self.service.get(self.player, "room-a", "actor-a", **kwargs)

    def test_current_sheet_owned_items_and_exact_disclosures_without_mutation(self):
        before = deepcopy(self.db.data); result = self.read()
        self.assertEqual(result.sheet.name, "艾琳·默瑟（演示）")
        self.assertEqual(result.sheet.vitals.sanity, 54)
        self.assertEqual({item.quantity for item in result.inventory.items}, {0, 1, 2})
        self.assertEqual(len(result.inventory.items), 4)
        expected = {d.text for d in self.receipt.proposal.disclosures if "actor-a" in d.character_ids}
        self.assertEqual({item.text for item in result.knowledge.items}, expected)
        self.assertEqual(result.state_version, result.knowledge.state_version)
        for secret in ("D004_PRIVATE", "D004_OTHER_ITEM", "D004_NPC_ITEM", "D004_B_ONLY_RECORD", "keeper_notes", "baseline", "proposal_hash", "receipt_id", "holder"):
            self.assertNotIn(secret, result.model_dump_json())
        self.assertEqual(before, self.db.data)

    def test_statement_hypothesis_and_mixed_sources_keep_their_categories(self):
        notes = self.read().knowledge.items
        mixed = next(item for item in notes if item.category == "mixed")
        self.assertEqual({s.category for s in mixed.source_categories}, {"npc_statement", "player_hypothesis"})
        self.assertTrue(any(item.category == "player_hypothesis" for item in notes))
        self.assertTrue(all(item.availability == "approved_not_delivery_log" for item in notes))
        other = self.service.get(self.other, "room-a", "actor-b")
        self.assertIn("D004_B_ONLY_RECORD", {item.text for item in other.knowledge.items})

    def test_current_scene_uses_saved_actor_location_and_no_gm_fields(self):
        scene = self.read().current_scene
        self.assertEqual(scene.location_id, "loc_x")
        self.assertEqual(scene.name, "未命名场景")
        self.assertEqual(set(scene.model_dump()), {"location_id", "name"})

    def test_location_refresh_follows_committed_state_and_rejects_old_version(self):
        old = self.read()
        with self.db.work() as work:
            editor = RoomStateService.for_initialization(work, self.owner, "room-a", expected_state_version=old.state_version)
            actor = editor.character("actor-a")
            editor.update_character("actor-a", actor.value.current.model_copy(update={"location_id": "loc_y"}),
                                    expected_version=actor.version)
            work.commit()
        self.assertEqual(self.read().current_scene.location_id, "loc_y")
        with self.assertRaises(VersionConflict):
            self.read(expected_state_version=old.state_version)

    def test_unconfirmed_location_is_null_instead_of_guessed_scene(self):
        old = self.read()
        with self.db.work() as work:
            editor = RoomStateService.for_initialization(work, self.owner, "room-a", expected_state_version=old.state_version)
            actor = editor.character("actor-a")
            editor.update_character("actor-a", actor.value.current.model_copy(update={"location_id": None}),
                                    expected_version=actor.version)
            work.commit()
        self.assertIsNone(self.read().current_scene)

    def test_visible_only_pagination_and_version_guard(self):
        first = self.read(limit=1); version = first.state_version
        inventory, knowledge, a, b = [], [], "", ""
        while True:
            page = self.read(inventory_after=a, knowledge_after=b, expected_state_version=version, limit=1)
            inventory.extend(item.item_id for item in page.inventory.items)
            knowledge.extend(item.knowledge_id for item in page.knowledge.items)
            if page.inventory.next_cursor is None and page.knowledge.next_cursor is None: break
            # Keep a finished section at its last visible ID; the service returns its tail again.
            a = page.inventory.next_cursor or inventory[-1]
            b = page.knowledge.next_cursor or knowledge[-1]
        self.assertEqual(len(set(inventory)), 4)
        self.assertEqual(len(set(knowledge)), 5)
        self.assertTrue(set(inventory) <= {item.item_id for item in self.read().inventory.items})
        for hidden in ("other-item", "missing"):
            with self.assertRaises(VersionConflict): self.read(inventory_after=hidden, expected_state_version=version)
        with self.assertRaises(ValueError): self.read(inventory_after=first.inventory.next_cursor)
        with self.db.work() as work:
            editor = RoomStateService.for_initialization(work, self.owner, "room-a", expected_state_version=version)
            item = editor.item("held-book")
            editor.transfer_item("held-book", item.value.holder, ItemHolder(kind="character", id="actor-b"), expected_version=item.version)
            work.commit()
        with self.assertRaises(VersionConflict): self.read(expected_state_version=version)
        self.assertNotIn("held-book", {item.item_id for item in self.read().inventory.items})

    def test_other_owner_and_revoked_control_have_no_access(self):
        for actor in (self.owner, self.other):
            with self.assertRaises(AccessDenied): self.service.get(actor, "room-a", "actor-a")
        SessionService(self.db.work).assign_character(self.owner, "room-a", "actor-a", None)
        with self.assertRaises(AccessDenied): self.read()

    def test_room_isolation_and_budget_fail_closed(self):
        empty = self.service.get(self.player, "room-b", "actor-a")
        self.assertEqual(empty.inventory.items, ())
        self.assertEqual(empty.knowledge.items, ())
        before = deepcopy(self.db.data)
        with self.assertRaises(MemoryConflict): DossierService(self.db.work, max_records=1).get(self.player, "room-a", "actor-a")
        self.assertEqual(before, self.db.data)

    def test_http_contract_rejects_unversioned_paging_and_write_operations(self):
        passwords = ScryptPasswords(); auth = AuthService(self.db.work, passwords)
        row = self.db.data["accounts"][self.player.user_id]
        self.db.data["accounts"][self.player.user_id] = row.model_copy(update={"password_hash": passwords.hash("dossier-api-test-only")})
        headers = {"Authorization": "Bearer " + auth.login(self.player.user_id, "dossier-api-test-only").access_token}
        with TestClient(create_runtime_app(auth, SessionService(self.db.work), dossier_service=self.service)) as client:
            path = "/sessions/room-a/characters/actor-a/dossier"
            self.assertEqual(client.get(path).status_code, 401)
            response = client.get(path, headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(client.get(path + "?inventory_after=hidden", headers=headers).status_code, 422)
            self.assertEqual(client.get(path + "?limit=21", headers=headers).status_code, 422)
            for method in ("POST", "PUT", "PATCH", "DELETE"):
                self.assertEqual(client.request(method, path, headers=headers, json={"sanity": 100}).status_code, 405)
