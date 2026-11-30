from copy import deepcopy
import unittest
from fastapi.testclient import TestClient
from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.domain.game.access import AccessDenied
from src_test.domain.game.feed import FeedConflict
from src_test.domain.game.memory import MemoryConflict
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.presentation_service import PresentationService
from src_test.service.session_service import SessionService
from tests.presentation_fixtures import presentation_fixture, scene_bindings


class PresentationTests(unittest.TestCase):
    def test_public_applied_dice_and_knowledge_and_bound_scene_are_read_only(self):
        db, owner, player, other, receipt, check, messages = presentation_fixture()
        service = PresentationService(db.work, scene_bindings=scene_bindings(receipt))
        before = deepcopy(db.data)
        view = service.get(player, "room-a", "actor-a", messages[0].message_id)
        self.assertEqual([e.kind for e in view.effects], ["knowledge", "dice", "scene"])
        self.assertEqual((view.effects[1].value, view.effects[1].loss), (100, 2))
        self.assertEqual(view.effects[2].resource_id, "archive-interior")
        self.assertEqual(view, service.get(player, "room-a", "actor-a", messages[0].message_id))
        self.assertEqual(before, db.data)
        self.assertNotIn("keeper_notes", view.model_dump_json())
        self.assertNotIn("test-private", view.model_dump_json())

    def test_hidden_dice_is_omitted_even_with_disclosed_rule_record(self):
        db, _, player, _, receipt, _, messages = presentation_fixture(hidden=True)
        view = PresentationService(db.work).get(player, "room-a", "actor-a", messages[0].message_id)
        self.assertEqual([e.kind for e in view.effects], ["knowledge"])
        self.assertNotIn('"value"', view.model_dump_json())

    def test_missing_or_wrong_release_resource_binding_never_selects_a_scene(self):
        db, _, player, _, receipt, _, messages = presentation_fixture()
        for bindings in ({}, {(receipt.release_id, "wrong-hash", "loc_y"): "archive-interior"}):
            view = PresentationService(db.work, scene_bindings=bindings).get(player, "room-a", "actor-a", messages[0].message_id)
            self.assertNotIn("scene", [e.kind for e in view.effects])
        with self.assertRaises(ValueError): PresentationService(db.work, scene_bindings={('r','h','l'): 'https://bad'})

    def test_message_scope_and_current_control_are_required(self):
        db, owner, player, other, _, _, messages = presentation_fixture()
        service = PresentationService(db.work)
        for actor, room, char, mid in ((owner,"room-a","actor-a",messages[0].message_id),
                (other,"room-a","actor-b",messages[0].message_id),
                (player,"room-b","actor-a",messages[0].message_id)):
            with self.assertRaises(AccessDenied): service.get(actor, room, char, mid)
        SessionService(db.work).assign_character(owner,"room-a","actor-a",None)
        with self.assertRaises(AccessDenied): service.get(player,"room-a","actor-a",messages[0].message_id)

    def test_unapplied_or_wrong_turn_calculation_stops(self):
        db, _, player, _, _, check, messages = presentation_fixture()
        key=("room-a",check.check_id)
        original=db.data["checks"][key]
        for update in ({"applied_state_version":None},{"turn_id":"another-turn"}):
            db.data["checks"][key]=original.model_copy(update=update)
            with self.assertRaises((FeedConflict, MemoryConflict)): PresentationService(db.work).get(player,"room-a","actor-a",messages[0].message_id)

    def test_http_authorized_no_store_and_no_write(self):
        db, _, player, _, _, _, messages = presentation_fixture()
        passwords=ScryptPasswords(); auth=AuthService(db.work,passwords)
        account=db.data["accounts"][player.user_id]
        db.data["accounts"][player.user_id]=account.model_copy(update={"password_hash":passwords.hash("presentation-test-only")})
        headers={"Authorization":"Bearer "+auth.login(player.user_id,"presentation-test-only").access_token}
        with TestClient(create_runtime_app(auth,SessionService(db.work),presentation_service=PresentationService(db.work))) as client:
            path="/sessions/room-a/characters/actor-a/presentation/"+messages[0].message_id
            self.assertEqual(client.get(path).status_code,401)
            response=client.get(path,headers=headers)
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers['cache-control'],'no-store')
            self.assertEqual(client.post(path,headers=headers,json={}).status_code,405)
